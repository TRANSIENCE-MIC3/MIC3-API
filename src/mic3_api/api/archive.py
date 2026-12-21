"""Stream stored ZIP64 entries without staging result files on disk."""
from collections.abc import Iterator
from uuid import UUID
from zipfile import ZipFile, ZipInfo

from mic3_api.application.runs.downloads import ArtifactReader
from mic3_api.application.runs.queries import RunFile


class _Buffer:
    """Unseekable ZIP output drained after each input chunk."""
    def __init__(self):
        self.parts = []

    def write(self, data):
        if data:
            self.parts.append(data)
        return len(data)

    def flush(self):
        pass

    def drain(self):
        parts, self.parts = self.parts, []
        return parts


def member_name(file: RunFile, source_id: UUID) -> str:
    # Preserve paths under the executor UUID across both storage layouts.
    _, marker, path = ("/" + file.object_key).partition(f"/{source_id}/")
    if marker:
        path = path.removeprefix("outputs/")
    else:
        path = file.name
    if (any(part in ("", ".", "..") for part in path.split("/"))
            or any(c in path for c in "\\:\x00") or any(ord(c) < 32 for c in path)):
        return str(file.id)
    return path


def stream_zip(files: tuple[RunFile, ...], source_id: UUID, reader: ArtifactReader) -> Iterator[bytes]:
    buffer = _Buffer()
    used = set()
    with ZipFile(buffer, "w") as archive:
        for file in files:
            name = member_name(file, source_id)
            while name.casefold() in used:
                name = f"{file.id}/{name}"
            used.add(name.casefold())
            info = ZipInfo(name)
            info.file_size = file.size_bytes
            with archive.open(info, "w") as entry:
                for chunk in reader.open(file):
                    entry.write(chunk)
                    yield from buffer.drain()
            yield from buffer.drain()
    yield from buffer.drain()
