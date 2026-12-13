"""The operators' search (TEMPA-282): tenants by id or name, people by e-mail, devices by name or id, across
every tenant, for operators only, every search audited in the home tenant.

Uses TEMPA-055's two-tenant `world` (tests/test_lifecycle.py): `devleaps` (home) and `acme`, each with an
owner, a developer and a device named `<tenant>-laptop`.
"""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import Device, Tenant, User
from tempa_api.services import operator_search
from tests.test_lifecycle import (
    ACME_OWNER,
    HOME_OWNER,
    OPERATOR,
    OPERATOR_EMAIL,
    audit_rows,
    world,  # noqa: F401 (the two-tenant fixture, used by every test through `pytestmark`)
)

pytestmark = pytest.mark.usefixtures("world")


def search(client: TestClient, q: str) -> dict[str, Any]:
    response = client.get("/v1/operator/search", params={"q": q}, headers=OPERATOR)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_finds_a_tenant_by_name_and_by_id(client: TestClient, db: Session) -> None:
    db.add(Tenant(id="globex", name="Globex Corporation", platform_settings={}))
    db.commit()
    assert [t["id"] for t in search(client, "corporation")["tenants"]] == ["globex"]
    assert [t["id"] for t in search(client, "ACM")["tenants"]] == ["acme"]


def test_finds_a_person_by_e_mail_with_their_tenant(client: TestClient) -> None:
    people = search(client, "dev@acme")["people"]
    assert [(p["email"], p["tenant"]) for p in people] == [("dev@acme.example", "acme")]


def test_finds_a_device_by_name_and_by_id(client: TestClient, db: Session) -> None:
    devices = search(client, "acme-lap")["devices"]
    assert [(d["name"], d["tenant"], d["owner"]) for d in devices] == [
        ("acme-laptop", "acme", "dev@acme.example")
    ]
    device = db.scalars(select(Device).where(Device.name == "acme-laptop")).one()
    assert [d["id"] for d in search(client, str(device.id).upper())["devices"]] == [str(device.id)]
    assert [d["id"] for d in search(client, str(device.id)[:8])["devices"]] == [str(device.id)]


def test_wildcards_in_the_query_are_literal(client: TestClient) -> None:
    found = search(client, "%_")
    assert found["tenants"] == [] and found["people"] == [] and found["devices"] == []


def test_results_are_capped_per_kind(client: TestClient, db: Session) -> None:
    acme_user = db.scalars(select(User).where(User.email == "dev@acme.example")).one()
    db.add_all(
        Device(user_id=acme_user.id, name=f"build-agent-{n:02d}") for n in range(operator_search.LIMIT + 1)
    )
    db.commit()
    found = search(client, "build-agent")
    assert len(found["devices"]) == operator_search.LIMIT and found["truncated"] is True


@pytest.mark.parametrize("q", ["", "a", "  b  ", "x" * 201])
def test_a_too_short_or_too_long_query_is_refused(client: TestClient, q: str) -> None:
    response = client.get("/v1/operator/search", params={"q": q}, headers=OPERATOR)
    assert response.status_code == 400


def test_every_search_is_audited_in_the_home_tenant_only(client: TestClient, db: Session) -> None:
    search(client, "acme")
    [entry] = audit_rows(db, "devleaps", "operator.search")
    assert entry.actor.lower().startswith(OPERATOR_EMAIL.split("@")[0])
    assert entry.details["query"] == "acme"
    assert entry.details["found"] == {"tenants": 1, "people": 2, "devices": 1}
    assert audit_rows(db, "acme", "operator.search") == []


def test_only_operators_search(client: TestClient, db: Session) -> None:
    assert client.get("/v1/operator/search", params={"q": "acme"}).status_code == 401
    for headers in (HOME_OWNER, ACME_OWNER):
        assert client.get("/v1/operator/search", params={"q": "acme"}, headers=headers).status_code == 403
    assert audit_rows(db, "devleaps", "operator.search") == []
