"""Forwarding the audit log to a tenant's SIEM (TEMPA-133): the setting, its refusals, at-least-once delivery
with retries against a fake receiver, and the tenant boundary."""

import base64
import functools
import hashlib
import hmac
import json
import os
import socket
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.audit import export
from tempa_api.config import Settings
from tempa_api.db.models import AuditForwarding, AuditLog, ConfigVersion
from tempa_api.db.rls import bind_tenant
from tempa_api.secret_store import kek_provider
from tempa_api.services import audit_forwarding as fwd
from tempa_api.services import tenant_secrets as ts
from tests.auth_helpers import auth, entra_token
from tests.test_tenant_isolation import SIDES
from tests.test_tenant_isolation import world as world  # noqa: F401 (devleaps and acme)

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
AUDITOR = entra_token("audit@example.com", ["grp-auditors"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
HMAC_KEY = "k" * 32
PUBLIC = "93.184.216.34"
SIEM = {"kind": "webhook", "url": "https://siem.example.com/tempa/audit"}


def resolver(host: str, port: int, *args: Any) -> list[tuple[Any, ...]]:
    """DNS for the tests: siem and otel names are public, internal.example.com is not."""
    address = "10.0.0.5" if host.startswith("internal.") else PUBLIC
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]


@dataclass
class Receiver:
    """A SIEM that answers with the statuses it is given (then 200), or fails to answer at all."""

    statuses: list[int | str] = field(default_factory=list)
    requests: list[fwd.Outbound] = field(default_factory=list)

    def __call__(self, outbound: fwd.Outbound) -> int:
        self.requests.append(outbound)
        status = self.statuses.pop(0) if self.statuses else 200
        if isinstance(status, str):
            raise fwd.DeliveryFailed(status)
        return status

    def events(self, i: int = -1) -> list[dict[str, Any]]:
        return list(json.loads(self.requests[i].body)["events"])

    def unique(self) -> list[str]:
        """The event hashes a receiver that dedupes on them keeps, in order."""
        seen: list[str] = []
        for request in self.requests:
            for event in json.loads(request.body).get("events", []):
                if event["hash"] not in seen:
                    seen.append(event["hash"])
        return seen


@pytest.fixture
def kek(settings: Settings) -> Settings:
    settings.secrets_kek = SecretStr(base64.b64encode(os.urandom(32)).decode())
    return settings


@pytest.fixture
def owner(client: TestClient, published: ConfigVersion, kek: Settings) -> Iterator[None]:
    assert client.get("/v1/me", headers=auth(OWNER)).status_code == 200
    yield


def put_secret(
    client: TestClient, name: str = "audit_webhook_secret", token: str = OWNER, **body: Any
) -> None:
    response = client.put(f"/v1/tenant/secrets/{name}", headers=auth(token), json=body or {"value": HMAC_KEY})
    assert response.status_code == 200, response.text


def set_forwarding(client: TestClient, token: str = OWNER, **body: Any) -> Any:
    return client.put("/v1/tenant/audit/forwarding", headers=auth(token), json=SIEM | body)


def deliver(db: Session, settings: Settings, receiver: Receiver, tenant: str = "devleaps", **kw: Any) -> Any:
    """One run for one tenant, in a session bound to it like the job's."""
    with Session(db.get_bind(), expire_on_commit=False) as session:
        bind_tenant(session, tenant)
        return fwd.deliver_tenant(session, kek_provider(settings), tenant, receiver, resolver, **kw)


def state(db: Session, tenant: str = "devleaps") -> AuditForwarding:
    db.expire_all()
    row = db.get(AuditForwarding, tenant)
    assert row is not None
    return row


def write(db: Session, n: int, tenant: str = "devleaps") -> list[AuditLog]:
    rows = [
        audit.record(db, tenant_id=tenant, actor=f"a{i}@{tenant}.example", action=audit.Action.LOGIN)
        for i in range(n)
    ]
    db.commit()
    return rows


# --- the setting -------------------------------------------------------------------------------------------


def test_forwarding_is_off_until_a_platform_owner_sets_it(
    client: TestClient, owner: None, db: Session
) -> None:
    answer = client.get("/v1/tenant/audit/forwarding", headers=auth(OWNER)).json()
    assert answer["forwarding"] is None
    assert answer["secret_names"] == {"webhook": "audit_webhook_secret", "otlp": "audit_otlp_credential"}
    assert fwd.tenants_to_forward(db, datetime.now(UTC)) == []


def test_set_change_and_remove_the_destination_audited_without_secrets(
    client: TestClient, owner: None, db: Session
) -> None:
    put_secret(client)
    response = set_forwarding(client)
    assert response.status_code == 200, response.text
    shown = response.json()["forwarding"]
    assert shown["kind"] == "webhook" and shown["host"] == "siem.example.com" and shown["has_secret"] is True
    assert shown["pending"] == 1  # its own audit.forwarding_change: the first event the SIEM gets
    assert set_forwarding(client, enabled=False).json()["forwarding"]["enabled"] is False
    assert client.delete("/v1/tenant/audit/forwarding", headers=auth(OWNER)).json() == {"removed": True}
    assert client.delete("/v1/tenant/audit/forwarding", headers=auth(OWNER)).status_code == 404
    entries = db.scalars(
        select(AuditLog).where(AuditLog.action == "audit.forwarding_change").order_by(AuditLog.id)
    )
    details = [e.details for e in entries]
    assert [d["op"] for d in details] == ["create", "update", "remove"]
    assert details[0] == {
        "op": "create",
        "kind": "webhook",
        "host": "siem.example.com",
        "secret": "audit_webhook_secret",
        "enabled": True,
        "start": None,
    }
    assert HMAC_KEY not in json.dumps(details) and "/tempa/audit" not in json.dumps(details)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"url": "http://siem.example.com/x"}, "https://"),
        ({"url": "https://user:pw@siem.example.com/x"}, "no credentials in the URL"),
        ({"url": "https://siem.example.com/x?token=abc"}, "no query string"),
        ({"url": "https://localhost/x"}, "not a valid host name"),
        ({"url": "https://tempa-api.tempa.svc/x"}, "internal name"),
        ({"url": "https://10.1.2.3/x"}, "not a public address"),
        ({"url": "https://metadata.google.internal/x"}, "internal name"),
        ({"url": "https://169.254.169.254/latest"}, "not a public address"),
        ({"url": "https://otel.example.com:4318/v1/logs"}, "port 443"),
        ({"url": "https://siem.example.com/x", "start": "yesterday"}, ""),
        ({"url": "https://siem.example.com/x", "kind": "syslog"}, ""),
    ],
)
def test_unsafe_or_invalid_destinations_are_refused(
    client: TestClient, owner: None, body: dict[str, Any], message: str
) -> None:
    put_secret(client)
    response = set_forwarding(client, **body)
    assert response.status_code == 422
    assert message in response.text


def test_the_secret_must_be_stored_first(client: TestClient, owner: None) -> None:
    response = set_forwarding(client)
    assert (
        response.status_code == 422 and "store the destination's secret audit_webhook_secret" in response.text
    )
    put_secret(client)  # the webhook's secret does not do for an OTLP endpoint
    response = set_forwarding(client, kind="otlp", url="https://otel.example.com/v1/logs")
    assert response.status_code == 422 and "audit_otlp_credential" in response.text


def test_only_platform_owners_see_or_change_forwarding(client: TestClient, owner: None) -> None:
    put_secret(client)
    for token in (AUDITOR, NL_ADMIN):
        assert client.get("/v1/tenant/audit/forwarding", headers=auth(token)).status_code == 403
        assert set_forwarding(client, token).status_code == 403
        assert client.delete("/v1/tenant/audit/forwarding", headers=auth(token)).status_code == 403
    assert client.get("/v1/tenant/audit/forwarding").status_code == 401


def test_a_short_audit_webhook_secret_is_refused(client: TestClient, owner: None) -> None:
    response = client.put(
        "/v1/tenant/secrets/audit_webhook_secret", headers=auth(OWNER), json={"value": "short"}
    )
    assert response.status_code == 422 and "at least 16 characters" in response.text


# --- delivery ----------------------------------------------------------------------------------------------


def test_a_webhook_gets_signed_batches_to_the_checked_address(
    client: TestClient, owner: None, db: Session, settings: Settings
) -> None:
    put_secret(client)
    set_forwarding(client)
    rows = write(db, 3)
    receiver = Receiver()
    outcome = deliver(db, settings, receiver)
    assert (outcome.sent, outcome.error) == (4, None)
    [request] = receiver.requests
    assert (request.host, request.address, request.port, request.path) == (
        "siem.example.com",
        PUBLIC,
        443,
        "/tempa/audit",
    )
    events = receiver.events()
    assert [e["action"] for e in events] == [
        "audit.forwarding_change",
        "auth.login",
        "auth.login",
        "auth.login",
    ]
    assert [e["hash"] for e in events[1:]] == [r.hash for r in rows]
    assert export.check(events).ok  # every event verifies like an exported row
    body = json.loads(request.body)
    assert body["source"] == "tempa" and body["tenant"] == "devleaps"
    timestamp, mac = request.headers["Tempa-Signature"].removeprefix("t=").split(",v1=")
    expected = hmac.new(
        HMAC_KEY.encode(), f"{timestamp}.".encode() + request.body, hashlib.sha256
    ).hexdigest()
    assert hmac.compare_digest(mac, expected)
    assert (
        request.headers["Idempotency-Key"]
        == hashlib.sha256("\n".join(e["hash"] for e in events).encode()).hexdigest()
    )
    row = state(db)
    assert (row.cursor, row.failures, row.last_error) == (rows[-1].id, 0, None) and row.last_success_at
    assert deliver(db, settings, receiver).sent == 0 and len(receiver.requests) == 1  # nothing new


def test_failures_retry_with_backoff_and_the_same_idempotency_key(
    client: TestClient, owner: None, db: Session, settings: Settings
) -> None:
    put_secret(client)
    set_forwarding(client)
    cursor = state(db).cursor
    write(db, 2)
    receiver = Receiver(statuses=[503, "no answer from siem.example.com (ConnectTimeout)"])
    first = deliver(db, settings, receiver)
    assert first.error == "the destination answered 503" and first.sent == 0
    row = state(db)
    assert (row.cursor, row.failures, row.last_error) == (cursor, 1, "the destination answered 503")
    assert row.next_attempt_at is not None
    wait = row.next_attempt_at - datetime.now(UTC)
    assert timedelta(seconds=25) < wait <= timedelta(seconds=30)
    # Not due yet: the job does not try again, nor list the tenant.
    assert deliver(db, settings, receiver).sent == 0 and len(receiver.requests) == 1
    assert fwd.tenants_to_forward(db, datetime.now(UTC)) == []
    assert fwd.tenants_to_forward(db, datetime.now(UTC) + timedelta(seconds=31)) == ["devleaps"]
    later = datetime.now(UTC) + timedelta(minutes=1)
    with Session(db.get_bind(), expire_on_commit=False) as session:
        bind_tenant(session, "devleaps")
        timeout = fwd.deliver_once(session, kek_provider(settings), "devleaps", receiver, resolver, later)
    assert timeout.error == "no answer from siem.example.com (ConnectTimeout)"
    assert state(db).failures == 2
    with Session(db.get_bind(), expire_on_commit=False) as session:
        bind_tenant(session, "devleaps")
        done = fwd.deliver_once(
            session, kek_provider(settings), "devleaps", receiver, resolver, later + timedelta(hours=1)
        )
    assert done.sent == 3 and state(db).failures == 0 and state(db).next_attempt_at is None
    # Three tries of the same batch, the same key each time; a receiver that dedupes keeps each row once.
    assert len({r.headers["Idempotency-Key"] for r in receiver.requests}) == 1
    assert len(receiver.unique()) == 3


def test_backoff_doubles_up_to_an_hour() -> None:
    assert [fwd.backoff(n).total_seconds() for n in (1, 2, 3, 4)] == [30, 60, 120, 240]
    assert fwd.backoff(20) == timedelta(hours=1)


def test_a_backlog_goes_in_batches_and_resumes_after_a_failure(
    client: TestClient, owner: None, db: Session, settings: Settings
) -> None:
    put_secret(client)
    set_forwarding(client, start="beginning")
    write(db, fwd.BATCH + 30)
    receiver = Receiver(statuses=[200, 500])
    outcome = deliver(db, settings, receiver)
    assert outcome.sent == fwd.BATCH and outcome.error == "the destination answered 500"
    cursor = state(db).cursor
    assert cursor == receiver.events(0)[-1]["id"] and len(receiver.events(0)) == fwd.BATCH
    # The failed second batch starts right after the acknowledged one and is not acknowledged.
    assert receiver.events(1)[0]["id"] == cursor + 1


def test_start_from_the_beginning_sends_the_whole_log(
    client: TestClient, owner: None, db: Session, settings: Settings
) -> None:
    before = write(db, 2)
    put_secret(client)
    set_forwarding(client, start="beginning")
    receiver = Receiver()
    deliver(db, settings, receiver)
    ids = [e["id"] for e in receiver.events()]
    assert ids[0] == 1 and before[0].id in ids
    assert export.check(receiver.events(), strict=True).ok


def test_a_destination_that_resolves_internally_gets_nothing(
    client: TestClient, owner: None, db: Session, settings: Settings
) -> None:
    put_secret(client)
    set_forwarding(client, url="https://internal.example.com/hook")
    receiver = Receiver()
    outcome = deliver(db, settings, receiver)
    assert receiver.requests == []
    assert outcome.error is not None and "resolves to an internal address" in outcome.error
    assert state(db).failures == 1


def test_a_missing_secret_or_a_disabled_destination_sends_nothing(
    client: TestClient, owner: None, db: Session, settings: Settings
) -> None:
    put_secret(client)
    set_forwarding(client)
    assert client.delete("/v1/tenant/secrets/audit_webhook_secret", headers=auth(OWNER)).status_code == 200
    receiver = Receiver()
    outcome = deliver(db, settings, receiver)
    assert outcome.error == "the secret audit_webhook_secret is not set (or the secret store is off)"
    assert receiver.requests == []
    put_secret(client)
    set_forwarding(client, enabled=False)
    assert deliver(db, settings, receiver).sent == 0 and receiver.requests == []
    assert fwd.tenants_to_forward(db, datetime.now(UTC)) == []


def test_an_otlp_endpoint_gets_log_records_with_its_headers(
    client: TestClient, owner: None, db: Session, settings: Settings
) -> None:
    put_secret(
        client, "audit_otlp_credential", headers={"Authorization": "Bearer otel-token", "Content-Type": "x"}
    )
    response = set_forwarding(client, kind="otlp", url="https://otel.example.com:443/v1/logs")
    assert response.status_code == 200, response.text
    write(db, 1)
    receiver = Receiver()
    deliver(db, settings, receiver)
    [request] = receiver.requests
    assert request.port == 443 and request.path == "/v1/logs"
    assert request.headers["Authorization"] == "Bearer otel-token"
    assert request.headers["Content-Type"] == "application/json"  # Tempa's own headers win
    body = json.loads(request.body)
    resource = body["resourceLogs"][0]["resource"]["attributes"]
    assert {"key": "tempa.tenant", "value": {"stringValue": "devleaps"}} in resource
    records = body["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
    assert [r["eventName"] for r in records] == ["audit.forwarding_change", "auth.login"]
    attributes = {a["key"]: next(iter(a["value"].values())) for a in records[1]["attributes"]}
    assert attributes["tempa.audit.action"] == "auth.login" and attributes["tempa.audit.hash"]
    assert attributes["tempa.audit.actor"] == "a0@devleaps.example"
    assert "Tempa-Signature" not in request.headers


def test_the_http_sender_pins_the_address_and_keeps_the_name_for_tls() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202)

    outbound = fwd.Outbound(
        "https://siem.example.com/x", "siem.example.com", PUBLIC, 443, "/x", {"A": "b"}, b"{}"
    )
    assert fwd.http_sender(outbound, httpx.MockTransport(handler)) == 202
    [request] = seen
    assert str(request.url) == f"https://{PUBLIC}/x"
    assert (
        request.headers["Host"] == "siem.example.com"
        and request.extensions["sni_hostname"] == "siem.example.com"
    )

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    send = functools.partial(fwd.http_sender, transport=httpx.MockTransport(refuse))
    with pytest.raises(fwd.DeliveryFailed, match=r"no answer from siem.example.com \(ConnectTimeout\)"):
        send(outbound)


# --- the tenant boundary -----------------------------------------------------------------------------------


def test_each_tenant_forwards_only_its_own_log(
    client: TestClient,
    world: dict[str, Any],  # noqa: F811
    db: Session,
    kek: Settings,
) -> None:
    for tenant, side in SIDES.items():
        assert (
            client.put(
                "/v1/tenant/secrets/audit_webhook_secret",
                headers=side.owner,
                json={"value": f"{tenant}-{HMAC_KEY}"},
            ).status_code
            == 200
        )
        body = SIEM | {"url": f"https://siem.{tenant}.example/hook", "start": "beginning"}
        assert client.put("/v1/tenant/audit/forwarding", headers=side.owner, json=body).status_code == 200
        write(db, 2, tenant)
    sent: dict[str, list[fwd.Outbound]] = {"devleaps": [], "acme": []}

    def receiver(outbound: fwd.Outbound) -> int:
        sent[outbound.host.split(".")[1]].append(outbound)
        return 200

    outcomes = fwd.forward_everywhere(kek, receiver, resolver)
    assert {o.tenant_id for o in outcomes} == {"devleaps", "acme"} and not any(o.error for o in outcomes)
    for tenant, requests in sent.items():
        events = [e for r in requests for e in json.loads(r.body)["events"]]
        assert events and {e["tenant_id"] for e in events} == {tenant}
        assert export.check(events, strict=True).ok
        # Signed with the tenant's own key.
        timestamp, mac = requests[0].headers["Tempa-Signature"].removeprefix("t=").split(",v1=")
        key = f"{tenant}-{HMAC_KEY}".encode()
        assert hmac.new(key, f"{timestamp}.".encode() + requests[0].body, hashlib.sha256).hexdigest() == mac


def test_a_tenant_session_sees_only_its_own_destination(
    client: TestClient,
    world: dict[str, Any],  # noqa: F811
    db: Session,
    kek: Settings,
) -> None:
    for side in SIDES.values():
        client.put("/v1/tenant/secrets/audit_webhook_secret", headers=side.owner, json={"value": HMAC_KEY})
        client.put("/v1/tenant/audit/forwarding", headers=side.owner, json=SIEM)
    with Session(db.get_bind()) as session:
        bind_tenant(session, "acme")
        assert [r.tenant_id for r in session.scalars(select(AuditForwarding))] == ["acme"]
        # The delivery of another tenant from acme's session finds nothing to send.
        receiver = Receiver()
        outcome = fwd.deliver_once(
            session, kek_provider(kek), "devleaps", receiver, resolver, datetime.now(UTC)
        )
        assert outcome.sent == 0 and receiver.requests == []
        # Nor does it see the other tenant's secret.
        assert ts.names(session, "devleaps") == set()
