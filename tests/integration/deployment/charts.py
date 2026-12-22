"""Render immutable chart inputs once per test run and isolate each caller's result."""
from functools import lru_cache
from pathlib import Path
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


@lru_cache(maxsize=32)
def _render(chart, args, values):
    return subprocess.run(
        ["helm", "template", "check", str(ROOT / "deploy/helm" / chart), "-n", "sandbox", *args],
        input=values, capture_output=True, text=True, timeout=30, check=True,
    ).stdout


def render(chart, *args, values=None):
    return [doc for doc in yaml.safe_load_all(_render(chart, args, values)) if doc]


def assert_rejected(renderer, override, reason, *args):
    renderer(*args)
    with pytest.raises(subprocess.CalledProcessError) as error:
        renderer(*args, "--set", override)
    assert reason in error.value.stderr, error.value.stderr
