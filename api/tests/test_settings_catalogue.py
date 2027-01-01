"""The settings catalogue (TEMPA-085): every setting the validator knows is described, from one source, and
its schema agrees with the validator."""

from typing import Any

import jsonschema
import pytest

from tempa_api.profile.resolver import SCALAR_DEFAULTS
from tempa_config.catalogue import CATALOGUE, MODES, catalogue_json
from tempa_config.model import (
    COLLECTION_KEYS,
    PERMISSIONS_KEY,
    POLICY_EXCEPTIONS_KEY,
    SCALAR_KEYS,
    CollectionSetting,
    PermissionsSetting,
    PolicyExceptionsSetting,
    ScalarSetting,
    parse_settings,
)

SHAPE_MODEL = {
    "list": CollectionSetting,
    "object": PermissionsSetting,
    "entries": PolicyExceptionsSetting,
    "value": ScalarSetting,
}
SHAPE_OF = {PERMISSIONS_KEY: "object", POLICY_EXCEPTIONS_KEY: "entries"}

# Values each value setting must accept and refuse, through the catalogue's schema and the validator alike.
EXAMPLES: dict[str, tuple[list[Any], list[Any]]] = {
    "sync_interval": (["15m", "30s", "7d"], ["soon", "15", 15]),
    "default_decision": (["allow", "ask", "deny"], ["maybe", True]),
    "fail_mode": (["ask", "closed"], ["open", "deny", False]),
    "allow_external_mcp": ([True, False], ["yes", 1]),
    "telemetry": ([True, False], ["on"]),
    "log_prompts": ([False], ["false"]),
    "log_tool_details": ([True], [None]),
    "local_evaluation": ([True, False], ["off", 0]),
    "decision_trail": ([True, False], ["on", 1]),
    "decision_trail_check": (["block", "warn", "off"], ["Block", True, None]),
    "work_references": (
        [[], [{"tracker": "github", "pattern": "TEMPA-(\\d+)", "url": "https://x.test/{key}"}]],
        [
            {},
            [{"tracker": "github"}],
            [{"tracker": "Git Hub", "pattern": "x"}],
            [{"tracker": "a", "pattern": "x", "url": "http://x/{key}"}],
        ],
    ),
    "work_board": (
        [{"visibility": "team"}, {"visibility": "named", "approved_ref": "https://atlas/doc/dpia"}],
        [{"visibility": "named"}, {"visibility": "everyone"}, {"visibility": "team", "extra": 1}, "team"],
    ),
    "account_policy": (
        [
            {},
            {"allowed_kinds": ["api_key", "cloud", "team_or_enterprise"], "on_violation": "block"},
            {"require_training_attestation": True, "on_violation": "ask"},
            {"allowed_kinds": []},
        ],
        [
            "block",
            {"allowed_kinds": ["chatgpt"]},
            {"allowed_kinds": ["cloud", "cloud"]},
            {"allowed_kinds": "cloud"},
            {"on_violation": "warn"},
            {"require_training_attestation": "yes"},
            {"allowed_kinds": [], "extra": 1},
        ],
    ),
}


def test_every_setting_the_validator_knows_is_in_the_catalogue() -> None:
    """Fails when a setting is added to the model without a catalogue entry (or the other way round)."""
    known = {*COLLECTION_KEYS, PERMISSIONS_KEY, POLICY_EXCEPTIONS_KEY, *SCALAR_KEYS}
    assert set(CATALOGUE) == known
    for key, spec in CATALOGUE.items():
        assert spec.key == key and spec.label and spec.description and spec.docs.startswith("docs/config.md#")
        assert spec.default_mode in spec.modes
        # What a level below may do, per mode the level above may give it.
        assert set(spec.inheritance) == set(spec.modes) <= set(MODES)
        expected = "list" if key in COLLECTION_KEYS else SHAPE_OF.get(key, "value")
        assert spec.shape == expected
        # The validator agrees on the shape and on the default mode.
        body: dict[str, Any] = {"value": spec.default} if spec.shape == "value" else {}
        parsed = parse_settings({key: body})[key]
        assert isinstance(parsed, SHAPE_MODEL[spec.shape])
        if spec.shape != "value":
            assert parsed.mode == spec.default_mode


def test_value_settings_cannot_be_extendable_and_list_items_name_assets() -> None:
    for spec in CATALOGUE.values():
        if spec.shape == "value":
            assert spec.modes == ["locked", "open"] and spec.fields == ["value"]
        if spec.shape == "list":
            assert spec.item_kind == COLLECTION_KEYS[spec.key] and spec.fields == ["add", "remove"]
    assert CATALOGUE["permissions"].fields == ["allow", "ask", "deny"]


def test_the_defaults_are_the_resolvers() -> None:
    assert {key: CATALOGUE[key].default for key in SCALAR_KEYS} == SCALAR_DEFAULTS


@pytest.mark.parametrize("key", SCALAR_KEYS)
def test_value_schemas_agree_with_the_validator(key: str) -> None:
    spec = CATALOGUE[key]
    jsonschema.Draft202012Validator.check_schema(spec.value_schema)
    good, bad = EXAMPLES[key]
    for value in [spec.default, *good]:
        jsonschema.validate(value, spec.value_schema)
        parse_settings({key: {"mode": "open", "value": value}})
    for value in bad:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(value, spec.value_schema)
        with pytest.raises(ValueError):
            parse_settings({key: {"mode": "open", "value": value}})


def test_policy_exception_entries_agree_with_the_validator() -> None:
    schema = CATALOGUE[POLICY_EXCEPTIONS_KEY].value_schema
    jsonschema.Draft202012Validator.check_schema(schema)
    good = [
        {"tool": "Bash", "command": "terraform plan:*", "waives": ["tf_guardrails"]},
        {"command": "make deploy-dev", "waives": ["tempa/default-decision"], "reason": "r", "request": "x"},
    ]
    bad: list[Any] = [
        {"command": "terraform plan"},
        {"command": "terraform plan", "waives": []},
        {"command": "ls", "waives": ["tempa/mcp-allowlist"]},
        {"tool": "WebFetch", "command": "x", "waives": ["universal"]},
        {"command": "ls", "waives": ["universal"], "extra": 1},
    ]
    for entry in good:
        jsonschema.validate(entry, schema)
        parse_settings({POLICY_EXCEPTIONS_KEY: {"mode": "extendable", "add": [entry]}})
    for entry in bad:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(entry, schema)
        with pytest.raises(ValueError):
            parse_settings({POLICY_EXCEPTIONS_KEY: {"add": [entry]}})


@pytest.mark.parametrize(
    "command", ["terraform plan; rm -rf /", "git push | tee", "echo $(id)", "a && b", "cat < x", "ls `x`", ""]
)
def test_policy_exception_commands_refuse_metacharacters(command: str) -> None:
    with pytest.raises(ValueError):
        parse_settings({POLICY_EXCEPTIONS_KEY: {"add": [{"command": command, "waives": ["universal"]}]}})


def test_list_items_follow_the_item_schema() -> None:
    schema = CATALOGUE["policies"].value_schema
    jsonschema.validate("python_uv", schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate("Not a name", schema)


def test_the_catalogue_as_served() -> None:
    body = catalogue_json()
    assert set(body) == {"modes", "kinds", "roles", "settings"}
    assert body["kinds"] == ["tenant", "opco", "dept", "team", "project"]
    assert "developer" in body["roles"]
    assert [s["key"] for s in body["settings"]] == list(CATALOGUE)
    policies = next(s for s in body["settings"] if s["key"] == "policies")
    assert policies["inheritance"]["locked"].startswith("only add bundles")
