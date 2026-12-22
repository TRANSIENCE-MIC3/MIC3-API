from copy import deepcopy
from dataclasses import replace

import pytest

from mic3_api.application.models.catalog import ModelError
from mic3_api.application.models.catalog_changes import ensure_active_modes_unchanged
from mic3_api.application.models.execution import ExecutionDefinition
from mic3_api.application.models.outputs import OutputRequirements
from mic3_api.application.runs.fingerprint import fingerprint
from tests.catalog_data import CONFIG, MODE, PARAMETERS, release_definition as definition


def test_output_requirements_stay_outside_the_fingerprint_and_roundtrip():
    expected = fingerprint(definition(), PARAMETERS)
    for paths in ([], ["export/b.csv", "export/a.csv"]):
        config = deepcopy(CONFIG)
        config["execution_definition"]["modes"][MODE]["required_outputs"] = paths
        changed = definition(config)
        assert fingerprint(changed, PARAMETERS) == expected
        invocation = changed.execution_definition.resolve(PARAMETERS)
        assert invocation.output_requirements.required_files == tuple(sorted(paths))
        assert ExecutionDefinition.from_dict(changed.execution_definition.to_dict()) == changed.execution_definition


@pytest.mark.parametrize("paths", [None, [1], [""], ["."],
    ["a/../file"], ["/absolute"], ["C:/file"], ["a\\file"], ["a//file"], ["./file"],
    ["*.csv"], ["a?.csv"], ["[ab].csv"], ["a\0b"], ["a\nb"], ["a", "a"]])
def test_invalid_required_outputs_rejected(paths):
    with pytest.raises(ModelError):
        OutputRequirements.from_list(paths)


def test_only_active_modes_are_protected_and_output_order_is_irrelevant():
    current = ExecutionDefinition.from_dict({"modes": {"active": {
        "arguments": ["model"], "working_directory": "/model", "output_directory": "/out",
        "required_outputs": ["b", "a"],
    }}})
    reordered = current.to_dict()
    reordered["modes"]["active"]["required_outputs"] = ["b", "a"]
    ensure_active_modes_unchanged(current, ExecutionDefinition.from_dict(reordered), ["active"])
    active = current.modes["active"]
    for change in (replace(active, arguments=("new",)),
                   replace(active, output_requirements=OutputRequirements(("new.csv",)))):
        with pytest.raises(ModelError, match="accepted unfinished"):
            ensure_active_modes_unchanged(current, ExecutionDefinition({"active": change}), ["active"])
    changed = ExecutionDefinition({"other": active})
    ensure_active_modes_unchanged(current, changed, [])
    with pytest.raises(ModelError, match="accepted unfinished"):
        ensure_active_modes_unchanged(current, changed, ["active"])
