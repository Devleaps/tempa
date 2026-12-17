"""The chain per item on a node's path (TEMPA-273): every level that added, removed, overrode or locked it."""

from tempa_api.profile import chains
from tempa_api.profile.resolver import ItemChain
from tests.test_profile_resolver import V, model

TENANT, OPCO, TEAM = "devleaps", "devleaps.opco", "devleaps.opco.team"


def steps(chain: ItemChain) -> list[tuple[str, str, str]]:
    return [(s.node, s.action, s.mode) for s in chain.steps]


def test_an_item_set_at_the_tenant_and_removed_at_a_department_shows_both_steps() -> None:
    m = model(
        tenant={"standards": {"mode": "open", "add": ["a", "b"]}},
        opco={"standards": {"mode": "extendable", "remove": ["a"]}},
    )
    found = chains(m, "team", V).items["standards"]
    assert steps(found["a"]) == [(TENANT, "added", "open"), (OPCO, "removed", "extendable")]
    assert found["a"].present is False
    assert steps(found["b"]) == [(TENANT, "added", "open")]
    assert found["b"].present is True


def test_an_override_and_a_lock_are_steps_of_their_own() -> None:
    m = model(
        tenant={"skills": {"mode": "open", "add": ["a", "b"]}},
        opco={"skills": {"mode": "locked", "add": ["a"]}},
        team={"skills": {"mode": "open", "remove": ["b"], "add": ["c"]}},
    )
    found = chains(m, "team", V).items["skills"]
    assert steps(found["a"]) == [(TENANT, "added", "open"), (OPCO, "overridden", "locked")]
    assert steps(found["b"]) == [
        (TENANT, "added", "open"),
        (OPCO, "locked", "locked"),
        (TEAM, "refused", "open"),
    ]
    assert steps(found["c"]) == [(TEAM, "refused", "open")]
    assert (found["b"].present, found["c"].present) == (True, False)


def test_a_remove_the_mode_above_forbids_is_refused_and_a_readd_is_kept() -> None:
    m = model(
        tenant={"skills": {"mode": "extendable", "add": ["a", "b"]}},
        team={"skills": {"mode": "open", "remove": ["a"], "add": ["b"]}},
    )
    found = chains(m, "team", V).items["skills"]
    assert steps(found["a"]) == [(TENANT, "added", "extendable"), (TEAM, "refused", "open")]
    assert steps(found["b"]) == [(TENANT, "added", "extendable"), (TEAM, "kept", "open")]


def test_policies_added_below_a_lock_are_added() -> None:
    m = model(
        tenant={"policies": {"mode": "locked", "bundles": ["a"]}},
        team={"policies": {"mode": "open", "add": ["b"], "remove": ["a"]}},
    )
    found = chains(m, "team", V).items["policies"]
    assert steps(found["a"]) == [(TENANT, "added", "locked"), (TEAM, "refused", "open")]
    assert steps(found["b"]) == [(TEAM, "added", "open")]


def test_settings_show_every_level_that_set_them() -> None:
    m = model(
        tenant={"sync_interval": {"mode": "open", "value": "30m"}},
        opco={"sync_interval": {"mode": "locked", "value": "10m"}},
        team={"sync_interval": {"mode": "open", "value": "5m"}},
    )
    found = chains(m, "team", V).items["settings"]["sync_interval"]
    assert steps(found) == [
        (TENANT, "set", "open"),
        (OPCO, "overridden", "locked"),
        (TEAM, "refused", "open"),
    ]


def test_every_permission_rule_names_the_level_that_set_it() -> None:
    m = model(
        tenant={"permissions": {"mode": "extendable", "deny": ["Bash(rm:*)"], "allow": ["Read"]}},
        team={
            "permissions": {"allow": ["Glob", "Read"], "ask": ["Bash(git push:*)"], "deny": ["Bash(rm:*)"]}
        },
    )
    assert chains(m, "team", V).rules == {
        "allow": {"Read": TENANT, "Glob": TEAM},
        "ask": {"Bash(git push:*)": TEAM},
        "deny": {"Bash(rm:*)": TENANT},
    }


def test_the_chain_stops_at_the_node() -> None:
    m = model(tenant={"skills": {"add": ["a"]}}, team={"skills": {"remove": ["a"]}})
    assert steps(chains(m, "opco", V).items["skills"]["a"]) == [(TENANT, "added", "extendable")]
