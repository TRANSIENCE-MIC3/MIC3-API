from dataclasses import replace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from mic3_api.application.models.catalog import ModelError, ModelRelease, ReleaseDefinition, RegisterRelease
from mic3_api.application.models.execution import ExecutionDefinition, Invocation
from mic3_api.application.runs.fingerprint import (
    fingerprint, fingerprint_of, matches_payload, resolve_payload,
)
from mic3_api.application.runs.submission import SubmitRun
from mic3_api.cli_runs import read_json
from tests.catalog_data import CONFIG, release_definition


@pytest.fixture
def release():
    return ReleaseDefinition("example", "Example", "example/model@sha256:" + "a" * 64,
        ExecutionDefinition({
            "baseline": Invocation(("python", "baseline.py"), "/model", "/output"),
            "alternative": Invocation(("gams", "scenario.gms"), "/model", "/output"),
        }))


@pytest.mark.parametrize("parameters", [{}, [], None, {"mode": "missing"},
    {"mode": "baseline", "other": 1}, {"mode": ["baseline"]}])
def test_invalid_parameters(release, parameters):
    with pytest.raises(ModelError):
        release.execution_definition.prepare(parameters)


def test_modes_resolve_distinct_invocations_and_match_metadata(release):
    execution = release.execution_definition
    assert execution.parameter_metadata()["properties"]["mode"]["enum"] == ["alternative", "baseline"]
    assert execution.resolve({"mode": "baseline"}).arguments == ("python", "baseline.py")
    assert execution.resolve({"mode": "alternative"}).arguments == ("gams", "scenario.gms")


@pytest.mark.parametrize("mode", list(CONFIG["execution_definition"]["modes"]))
def test_registered_catalog_modes_are_usable(mode):
    definition = release_definition()
    effective = definition.execution_definition.prepare({"mode": mode})
    assert effective == {"mode": mode}
    assert definition.execution_definition.resolve(effective).to_dict() == CONFIG["execution_definition"]["modes"][mode]


def test_fingerprint_hashes_the_resolved_run_only(release):
    parameters = {"mode": "baseline"}
    value = fingerprint(release, parameters)
    assert len(value) == 64
    payload = resolve_payload(release, parameters)
    assert payload == {"v": 2, "image": "sha256:" + "a" * 64, "inputs": {},
                       "run": release.execution_definition.resolve(parameters).computation_dict()}
    # Key order never matters.
    assert fingerprint_of(dict(reversed(list(payload.items())))) == value
    # Labels and locations are not the computation.
    assert value == fingerprint(replace(release, display_name="New label"), parameters)
    assert value == fingerprint(replace(release, model_id="another"), parameters)
    assert value == fingerprint(replace(release, image_digest="mirror.example/x@sha256:" + "a" * 64), parameters)
    assert value != fingerprint(replace(release, image_digest="image@sha256:" + "b" * 64), parameters)
    assert value != fingerprint(release, {"mode": "alternative"})
    modes = dict(release.execution_definition.modes)
    modes["alternative"] = replace(modes["alternative"], arguments=("changed",))
    assert value == fingerprint(replace(release, execution_definition=ExecutionDefinition(modes)), parameters)
    # A mode with the same resolved run under another label is the same computation.
    renamed = {"renamed": modes["baseline"]}
    assert value == fingerprint(replace(release, execution_definition=ExecutionDefinition(renamed)),
                                {"mode": "renamed"})
    modes["baseline"] = replace(modes["baseline"], arguments=("changed",))
    assert value != fingerprint(replace(release, execution_definition=ExecutionDefinition(modes)), parameters)


def test_stored_payload_must_still_match_release(release):
    parameters = {"mode": "baseline"}
    payload = resolve_payload(release, parameters)
    value = fingerprint_of(payload)
    assert matches_payload(release, parameters, payload, value)
    assert not matches_payload(release, parameters, None, value)
    assert not matches_payload(release, parameters, payload, "a" * 64)
    assert not matches_payload(release, {"mode": "missing"}, payload, value)
    modes = dict(release.execution_definition.modes)
    modes["baseline"] = replace(modes["baseline"], arguments=("changed",))
    changed = replace(release, execution_definition=ExecutionDefinition(modes))
    assert not matches_payload(changed, parameters, payload, value)


@pytest.mark.parametrize("number", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_payloads_rejected(number):
    with pytest.raises(ValueError):
        fingerprint_of({"v": 2, "run": {"number": number}})


def test_forced_rerun_keeps_the_same_fingerprint(release):
    catalog = Mock()
    catalog.get_release.return_value = ModelRelease(uuid4(), release)
    submit = SubmitRun(catalog, Mock())
    forced = submit.execute(uuid4(), {"mode": "baseline"}, reuse=False)
    assert not forced.reuse_requested
    assert forced.fingerprint == submit.execute(uuid4(), {"mode": "baseline"}).fingerprint


def test_submission_has_no_model_specific_dispatch(release):
    catalog, store = Mock(), Mock()
    catalog.get_release.return_value = ModelRelease(uuid4(), release)
    submit = SubmitRun(catalog, store)
    first = submit.execute(uuid4(), {"mode": "baseline"})
    second = submit.execute(uuid4(), {"mode": "baseline"}, uuid4())
    assert first.fingerprint == second.fingerprint and first.id != second.id
    assert first.fingerprint == fingerprint_of(first.fingerprint_payload)
    assert first.reuse_requested
    assert store.save_requested.call_count == 2
    with pytest.raises(ModelError):
        submit.execute(uuid4(), {})
    assert store.save_requested.call_count == 2


@pytest.mark.parametrize("change", [
    {"image_digest": "image:latest"}, {"version": "unused-label"}, {"model_id": "../escape"},
    {"execution_definition": {}}, {"credentials": "forbidden"},
    {"execution_definition": {"modes": {}}},
    {"execution_definition": {"modes": {"../escape": {}}}},
])
def test_invalid_registration_rejected(change):
    catalog = Mock()
    with pytest.raises(ModelError):
        RegisterRelease(catalog).execute(CONFIG | change)
    catalog.register.assert_not_called()


@pytest.mark.parametrize("content", ["{", '{"value": NaN}', '{"value": Infinity}'])
def test_invalid_json_files(tmp_path, content):
    path = tmp_path / "input.json"
    path.write_text(content)
    with pytest.raises(ModelError):
        read_json(path)
