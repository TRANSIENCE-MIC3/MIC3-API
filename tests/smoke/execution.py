"""Shared safeguards and synthetic workloads for explicit local execution checks."""
import json
from pathlib import Path
import subprocess
from urllib.parse import urlparse
from uuid import uuid4


def local_cluster(kubeconfig, context):
    assert context.startswith("kind-"), "Only explicitly selected kind contexts are allowed"
    base = ["kubectl", "--kubeconfig", str(kubeconfig), "--context", context]

    def read(*args):
        return json.loads(subprocess.check_output([*base, *args, "-o", "json"], timeout=60))

    config = read("config", "view", "--minify")
    assert urlparse(config["clusters"][0]["cluster"]["server"]).hostname in {"127.0.0.1", "localhost", "::1"}
    nodes = read("get", "nodes")["items"]
    assert nodes and all(n["spec"].get("providerID", "").startswith("kind://") for n in nodes)
    return base, config, nodes


def mode(code, *required):
    return {"arguments": ["python", "-c", code], "working_directory": "/tmp",
            "output_directory": "/outputs", "required_outputs": list(required)}


def diagnostic_release(label, delay):
    image = Path(__file__).resolve().parents[2] / "integrations/eu_mfa/release.json"
    code = (f"import pathlib,time; time.sleep({delay}); "
            f"pathlib.Path('/outputs/result.txt').write_text('{label} verification')")
    return {"model_id": f"{label}-check-{uuid4().hex[:8]}", "display_name": f"{label} verification",
            "image_digest": json.loads(image.read_text())["image_digest"],
            "execution_definition": {"modes": {"slow": mode(code, "result.txt")}}}
