"""Times and days in UTC whatever the database server's time zone (#653).

The database tests here mean most against a server whose zone is not UTC: CI runs them (and the billing, fleet
and plan tests) against one in Europe/Amsterdam (the `api-timezone` job).
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import make_url, text

from tempa_api.auth.deps import revoked_message
from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import Device

AMSTERDAM = ZoneInfo("Europe/Amsterdam")
HALF_PAST_MIDNIGHT = datetime(2026, 10, 31, 0, 30, tzinfo=AMSTERDAM)
"""30 October 23:30 UTC: another day in Amsterdam than in UTC."""


def test_the_api_talks_to_the_database_in_utc(settings: Settings) -> None:
    with get_engine(settings).connect() as conn:
        assert conn.execute(text("SHOW timezone")).scalar() == "UTC"
        at = conn.execute(text("SELECT TIMESTAMPTZ '2026-10-30 23:30:00+00'")).scalar()
    assert isinstance(at, datetime) and at.isoformat() == "2026-10-30T23:30:00+00:00"


def test_utc_keeps_the_other_connection_options(settings: Settings) -> None:
    url = make_url(settings.database_url).update_query_dict({"options": "-c lock_timeout=2000"})
    settings.database_url = url.render_as_string(hide_password=False)
    with get_engine(settings).connect() as conn:
        assert conn.execute(text("SHOW timezone")).scalar() == "UTC"
        assert conn.execute(text("SHOW lock_timeout")).scalar() == "2s"


def test_a_revoked_device_names_the_utc_day() -> None:
    assert "revoked on 2026-10-30." in revoked_message(Device(revoked_at=HALF_PAST_MIDNIGHT))
