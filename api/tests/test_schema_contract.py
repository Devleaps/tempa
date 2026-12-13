"""Contract tests: the JSON Schemas, their examples and the generated models agree."""

import json
from pathlib import Path

import jsonschema
import pytest
from pydantic import BaseModel, ValidationError

from tempa_api.schema import Decision, Pack, Profile, TempaEvent
from tempa_config.pack import PackFile
from tempa_config.yaml_lines import load_yaml

SCHEMA_DIR = Path(__file__).parents[2] / "schema"
MODELS: dict[str, type[BaseModel]] = {
    "event": TempaEvent,
    "decision": Decision,
    "profile": Profile,
    "pack": Pack,
}
PACK_FIXTURE = Path(__file__).parent / "fixtures" / "packs" / "python-basics" / "pack.yaml"


def load(*parts: str) -> dict[str, object]:
    data: dict[str, object] = json.loads(SCHEMA_DIR.joinpath(*parts).read_text())
    return data


@pytest.mark.parametrize("name", sorted(MODELS))
def test_schema_is_valid(name: str) -> None:
    jsonschema.Draft202012Validator.check_schema(load(f"{name}.json"))


@pytest.mark.parametrize("name", sorted(MODELS))
def test_example_matches_schema_and_model(name: str) -> None:
    example = load("examples", f"{name}.json")
    jsonschema.validate(example, load(f"{name}.json"), cls=jsonschema.Draft202012Validator)
    model = MODELS[name].model_validate(example)
    assert model.model_dump(mode="json", exclude_unset=True) == example


def test_event_rejects_unknown_type() -> None:
    example = load("examples", "event.json") | {"type": "tool.maybe"}
    with pytest.raises(ValidationError):
        TempaEvent.model_validate(example)


def test_the_pack_schema_and_the_validators_model_agree() -> None:
    """schema/pack.json (editors, generated types) and tempa_config's PackFile (the validator) read pack.yaml
    the same way: the fixture pack's manifest is the schema's example."""
    manifest = PackFile.model_validate(load_yaml(PACK_FIXTURE.read_text()))
    example = load("examples", "pack.json")
    assert manifest.model_dump(mode="json", exclude_unset=True) == example
    schema = load("pack.json")
    for bad in (
        example | {"version": "1.1"},
        example | {"id": "Bad_Id"},
        example | {"owner": "me"},
        example | {"changelog": []},
    ):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema, cls=jsonschema.Draft202012Validator)
        with pytest.raises(ValidationError):
            PackFile.model_validate(bad)


def test_decision_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        Decision.model_validate(load("examples", "decision.json") | {"extra": 1})
