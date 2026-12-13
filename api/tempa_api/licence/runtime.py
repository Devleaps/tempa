"""The licence as a running tempa-api holds it (TEMPA-323, docs/licence.md): read at the start and every day.

`Licensing` lives in the active modules (`app.state.modules.licensing`). It keeps the last read of the licence
and gives each module's state at the moment it is asked, so a licence turns read-only when its grace ends
without waiting for the next daily read. The daily read picks up a replaced licence file.
"""

import asyncio
import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tempa_api import licence as lic
from tempa_api.config import Settings
from tempa_api.licence import Check, ModuleState

log = logging.getLogger("tempa.licence")


def read(settings: Settings, now: datetime | None = None) -> Check:
    """The installation's licence: `TEMPA_LICENCE` (the contents) or `TEMPA_LICENCE_FILE` (a path), checked
    against the public keys in this image. A file that cannot be read is an invalid licence, not a stop: the
    core never depends on the licence."""
    moment = now or datetime.now(UTC)
    text = settings.licence
    if text is None and settings.licence_file is not None:
        try:
            text = Path(settings.licence_file).read_text()
        except OSError as exc:
            return Check(problem=f"TEMPA_LICENCE_FILE cannot be read ({exc.strerror})", checked_at=moment)
    return lic.check(text, lic.PUBLIC_KEYS, moment)


class Licensing:
    """The licence the app read last, and what each active module needs from it."""

    def __init__(self, check: Check | None = None, names: Mapping[str, str | None] | None = None) -> None:
        self.check = check or Check()
        self.names: dict[str, str | None] = dict(names or {})
        """Module id to the name the licence must list (None: the module needs no licence)."""

    def refresh(self, check: Check) -> None:
        before = self.check.licence.payload.licence_id if self.check.licence else None
        self.check = check
        after = check.licence.payload.licence_id if check.licence else None
        if before != after or check.problem:
            log.warning("licence now %s", after or check.problem or "none")

    def needed(self) -> bool:
        """Whether this installation has anything the licence decides: a module that needs one, or a
        licence given."""
        if any(name is not None for name in self.names.values()):
            return True
        return self.check.licence is not None or self.check.problem is not None

    def state(self, module_id: str, now: datetime | None = None) -> ModuleState:
        return self.check.module_state(self.names.get(module_id), now or datetime.now(UTC))

    def reason(self, module_id: str, now: datetime | None = None) -> str:
        name = self.names.get(module_id)
        if name is None:
            return "it needs no licence"
        return self.check.reason(name, now or datetime.now(UTC))

    def writable(self, module_id: str, now: datetime | None = None) -> bool:
        return self.state(module_id, now) in ("active", "grace")

    def public_json(self, now: datetime | None = None) -> dict[str, Any]:
        """What discovery and `GET /v1/me` report: the licence's state and dates, never its id, customer or
        contents."""
        moment = now or datetime.now(UTC)
        return self.check.public_json(moment)

    def owner_json(self, now: datetime | None = None) -> dict[str, Any] | None:
        """What platform owners see on the overview: the notice from 30 days before expiry and what the
        licence grants; None when nothing on this installation needs a licence."""
        if not self.needed():
            return None
        moment = now or datetime.now(UTC)
        payload = self.check.licence.payload if self.check.licence else None
        return self.public_json(moment) | {
            "notice": self.check.notice(moment),
            "licence_id": payload.licence_id if payload else None,
            "customer": payload.customer if payload else None,
            "developers": payload.developers if payload else None,
            "modules": {
                module_id: self.state(module_id, moment)
                for module_id, name in self.names.items()
                if name is not None
            },
        }


async def licence_loop(settings: Settings, licensing: Licensing, checked: Callable[[], None]) -> None:
    """Every `licence_check_hours`: read the licence again, then `checked` (the lifespan stops the loops of
    modules that are no longer writable)."""
    if settings.licence_check_hours <= 0:
        return
    while True:
        await asyncio.sleep(settings.licence_check_hours * 3600)
        licensing.refresh(await asyncio.to_thread(read, settings))
        checked()
