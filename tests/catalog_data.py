"""Minimal platform fixture, independent of any maintained model release."""
from unittest.mock import Mock

from mic3_api.application.models.catalog import RegisterRelease, ReleaseDefinition

MODE = "baseline"
CONFIG = {
    "model_id": "sample",
    "display_name": "Sample model",
    "image_digest": "example.test/model@sha256:" + "a" * 64,
    "execution_definition": {"modes": {MODE: {
        "arguments": ["python", "run.py"],
        "working_directory": "/model",
        "output_directory": "/outputs",
    }}},
}
PARAMETERS = {"mode": MODE}


def release_definition(config: dict = CONFIG) -> ReleaseDefinition:
    """Validate a release config the way registration does, without a database."""
    catalog = Mock()
    RegisterRelease(catalog).execute(config)
    return catalog.register.call_args.args[0]
