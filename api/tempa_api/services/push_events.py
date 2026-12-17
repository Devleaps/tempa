"""What a Git host's webhook delivery says (TEMPA-081): who sent it, whether it is a push, its delivery id and
the branches it pushed. Pure: headers and the parsed JSON body in, a `PushEvent` out.

The payload is never trusted for what to publish (the sync reads the branch head itself); it only decides
whether a verified delivery is worth a sync (a push to the configured branch) and how to recognise a
redelivery.

| Host | Event | Delivery id | Branches |
|------|-------|-------------|----------|
| GitHub | `X-GitHub-Event: push` (`ping` is answered) | `X-GitHub-Delivery` | `ref` |
| GitLab | `X-Gitlab-Event: Push Hook` | `X-Gitlab-Event-UUID` | `ref` |
| Bitbucket Cloud | `X-Event-Key: repo:push` | `X-Request-UUID` | `push.changes[].new.name` (branches) |
| Azure DevOps | body `eventType: git.push` | body `id` | `resource.refUpdates[].name` |
| any other | `X-Tempa-Event` (default `push`) | `X-Tempa-Delivery` | `ref`, if any |
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

Kind = Literal["push", "ping", "other"]
HEADS = "refs/heads/"
MAX_DELIVERY_ID = 200
MAX_REFS = 20


@dataclass(frozen=True)
class PushEvent:
    sender: str
    """github, gitlab, bitbucket, azure or git."""
    kind: Kind
    event: str
    """The host's own name for the event, for the answer and the log."""
    delivery_id: str | None
    refs: tuple[str, ...] | None
    """The pushed branch refs (`refs/heads/<branch>`); None when the payload names none we know (then any
    verified push syncs: the sync reads the configured branch anyway)."""

    def ref_text(self) -> str | None:
        return ", ".join(self.refs)[:500] if self.refs else None


def _get(data: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _text(value: Any, limit: int = MAX_DELIVERY_ID) -> str | None:
    if isinstance(value, str | int) and str(value).strip():
        return str(value).strip()[:limit]
    return None


def _deleted(payload: Mapping[str, Any]) -> bool:
    after = payload.get("after")
    return payload.get("deleted") is True or (isinstance(after, str) and bool(after) and set(after) == {"0"})


def _single_ref(payload: Mapping[str, Any]) -> tuple[str, ...] | None:
    ref = payload.get("ref")
    if not isinstance(ref, str) or not ref:
        return None
    return () if _deleted(payload) else (ref,)


def _bitbucket_refs(payload: Mapping[str, Any]) -> tuple[str, ...] | None:
    changes = _get(payload, "push", "changes")
    if not isinstance(changes, list):
        return None
    refs = [
        HEADS + new["name"]
        for change in changes[:MAX_REFS]
        if isinstance(new := _get(change, "new"), dict)
        and new.get("type") == "branch"
        and isinstance(new.get("name"), str)
    ]
    return tuple(refs)


def _azure_refs(payload: Mapping[str, Any]) -> tuple[str, ...] | None:
    updates = _get(payload, "resource", "refUpdates")
    if not isinstance(updates, list):
        return None
    refs = [
        update["name"]
        for update in updates[:MAX_REFS]
        if isinstance(update, dict)
        and isinstance(update.get("name"), str)
        and set(str(update.get("newObjectId") or "x")) != {"0"}
    ]
    return tuple(refs)


def parse(headers: Mapping[str, str], payload: Mapping[str, Any]) -> PushEvent:
    """The delivery, from its (case-insensitive) headers and JSON body."""
    if "x-github-event" in headers:
        event = headers["x-github-event"]
        kind: Kind = "push" if event == "push" else "ping" if event == "ping" else "other"
        return PushEvent("github", kind, event, _text(headers.get("x-github-delivery")), _single_ref(payload))
    if "x-gitlab-event" in headers:
        event = headers["x-gitlab-event"]
        kind = "push" if event == "Push Hook" else "other"
        return PushEvent(
            "gitlab", kind, event, _text(headers.get("x-gitlab-event-uuid")), _single_ref(payload)
        )
    if "x-event-key" in headers:
        event = headers["x-event-key"]
        kind = "push" if event == "repo:push" else "other"
        return PushEvent(
            "bitbucket", kind, event, _text(headers.get("x-request-uuid")), _bitbucket_refs(payload)
        )
    azure = payload.get("eventType")
    if isinstance(azure, str) and payload.get("publisherId") == "tfs":
        kind = "push" if azure == "git.push" else "other"
        return PushEvent("azure", kind, azure, _text(payload.get("id")), _azure_refs(payload))
    event = headers.get("x-tempa-event", "push")
    kind = "push" if event == "push" else "ping" if event == "ping" else "other"
    return PushEvent("git", kind, event, _text(headers.get("x-tempa-delivery")), _single_ref(payload))


def matches(event: PushEvent, branches: Iterable[str]) -> bool:
    """Whether a push is for one of the configured branches: True when the payload names no refs we know."""
    if event.refs is None:
        return True
    wanted = {HEADS + b for b in branches}
    return any(ref in wanted for ref in event.refs)
