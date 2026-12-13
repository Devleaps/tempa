"""Opt-in status reporting to Devleaps (TEMPA-346), the installation's side: off by default, the payload has
exactly the documented fields and no personal data, and nothing is sent when it is not configured."""

import asyncio
import io
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy.orm import Session

from tempa_api import main, status_report
from tempa_api.admin.__main__ import main as admin_main
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, Tenant, User
from tempa_api.modules import loader
from tempa_api.modules.loader import installed

DOCS = Path(__file__).parents[2] / "docs" / "operations.md"
URL = "https://fleet.example.com/v1/fleet/status-reports"
TOKEN = "tsr_not-a-real-secret"


def on(settings: Settings) -> Settings:
    return settings.model_copy(update={"status_report_url": URL, "status_report_token": SecretStr(TOKEN)})


def seed_people(db: Session) -> None:
    """Two tenants' worth of people and devices, with names and e-mail addresses that must never leave."""
    now = datetime.now(UTC)
    db.add(Tenant(id="zz-report-acme", name="Acme Secret Project"))
    db.flush()
    seen = [
        ("zz-report-acme", "alice@example.com", now - timedelta(days=1)),
        ("zz-report-acme", "bob@example.com", now - timedelta(days=29)),
        ("devleaps", "carol@example.com", now - timedelta(hours=2)),
        ("devleaps", "dave@example.com", now - timedelta(days=45)),  # outside the 30 days
    ]
    for tenant, email, last_seen in seen:
        user = User(tenant_id=tenant, subject=f"sub-{email}", email=email, name=email.split("@")[0].title())
        db.add(user)
        db.flush()
        db.add(Device(user_id=user.id, name=f"{user.name}'s laptop", last_seen_at=last_seen))
        db.add(Device(user_id=user.id, name="second", last_seen_at=last_seen))  # one person, two devices
    db.commit()


def report(db: Session, settings: Settings) -> dict[str, Any]:
    return status_report.build_report(db, settings, installed())


# --- off by default -----------------------------------------------------------------------------------------


def test_off_by_default(settings: Settings) -> None:
    assert Settings().status_report_url is None
    assert not status_report.configured(settings)
    assert status_report.configured(on(settings))


def test_url_and_token_come_together_over_https() -> None:
    with pytest.raises(ValidationError, match="both TEMPA_STATUS_REPORT_URL and TEMPA_STATUS_REPORT_TOKEN"):
        Settings(status_report_url=URL)
    with pytest.raises(ValidationError, match="both TEMPA_STATUS_REPORT_URL"):
        Settings(status_report_token=SecretStr(TOKEN))
    for url in (
        "http://fleet.example.com/r",
        "https://user:pw@fleet.example.com/r",
        "https://f.example/?a=1",
    ):
        with pytest.raises(ValidationError, match="must be an https URL"):
            Settings(status_report_url=url, status_report_token=SecretStr(TOKEN))
    assert Settings(status_report_url="http://localhost:8000/r", status_report_token=SecretStr(TOKEN))


def test_nothing_is_sent_when_it_is_not_configured(settings: Settings, published: ConfigVersion) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"sent to {request.url} although status reporting is off")

    assert status_report.report_once(settings, installed(), httpx.MockTransport(refuse)) is None
    # The loop returns at once instead of waiting for its first report.
    asyncio.run(asyncio.wait_for(status_report.report_loop(settings, installed()), timeout=1))


def test_the_lifespan_starts_the_loop_only_when_configured(
    app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(app):
        assert "status_report" not in app.state.background_loops
    monkeypatch.setattr(main, "get_settings", lambda: on(settings))
    reporting = main.create_app()  # an app's lifespan runs once
    with TestClient(reporting):
        assert "status_report" in reporting.state.background_loops


# --- the payload --------------------------------------------------------------------------------------------


def test_the_report_has_exactly_the_documented_fields(
    db: Session, settings: Settings, published: ConfigVersion
) -> None:
    body = report(db, settings)
    assert tuple(body) == status_report.FIELDS
    assert body["format"] == "tempa.status-report/1"
    assert body["version"] == settings.version
    # What the installed modules make it (the cloud and evidence modules here; none in the public core).
    assert body["edition"] == loader.installed().edition()
    assert [m["id"] for m in body["modules"]] == [m.id for m in loader.installed().modules]
    assert all(set(m) == {"id", "version", "licence"} for m in body["modules"])
    # No module here needs a licence file: the state without one, and no id or customer ever.
    assert body["licence"] == {"state": "none", "expires": None, "grace_ends": None}
    assert body["health"] == {"database": True}
    assert body["migrations"]["up_to_date"] is True
    assert body["telemetry_store"] == settings.telemetry_store_kind
    # docs/operations.md lists every field, in a table row of its own.
    documented = re.findall(r"^\| `([a-z_0-9]+)` \|", DOCS.read_text(), flags=re.MULTILINE)
    assert [f for f in documented if f in status_report.FIELDS] == list(status_report.FIELDS)


def test_the_installation_id_is_made_once(db: Session, settings: Settings, published: ConfigVersion) -> None:
    first = report(db, settings)["installation_id"]
    assert report(db, settings)["installation_id"] == first


def test_developers_are_a_number_of_the_last_30_days(
    db: Session, settings: Settings, published: ConfigVersion
) -> None:
    seed_people(db)
    assert report(db, settings)["developers_30d"] == 3  # alice, bob and carol; dave was seen 45 days ago


def test_the_report_carries_no_personal_data_or_content(
    db: Session, settings: Settings, published: ConfigVersion
) -> None:
    seed_people(db)
    text = json.dumps(report(db, settings))
    assert "@" not in text
    for leak in ("alice", "Alice", "carol", "laptop", "Acme", "zz-report-acme", "devleaps", "github.com"):
        assert leak not in text, leak


def test_send_posts_the_report_with_the_installation_token(settings: Settings) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202, json={"received": True})

    body = {"format": status_report.FORMAT, "developers_30d": 1}
    assert status_report.send(on(settings), body, httpx.MockTransport(answer)) == 202
    assert str(seen[0].url) == URL
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert json.loads(seen[0].content) == body


def test_report_once_sends_what_the_dry_run_shows(
    settings: Settings, published: ConfigVersion, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(202)

    assert status_report.report_once(on(settings), installed(), httpx.MockTransport(answer)) == 202
    assert tuple(sent[0]) == status_report.FIELDS

    monkeypatch.setattr("tempa_api.admin.__main__.get_settings", lambda: settings)
    out = io.StringIO()
    assert admin_main(["status-report", "--dry-run"], out) == 0
    shown = json.loads(out.getvalue())
    assert tuple(shown) == status_report.FIELDS
    assert shown["installation_id"] == sent[0]["installation_id"]


def test_admin_refuses_to_send_when_it_is_off(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("tempa_api.admin.__main__.get_settings", lambda: settings)
    assert admin_main(["status-report"], io.StringIO()) == 2
    assert "status reporting is off" in capsys.readouterr().err
