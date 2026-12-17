"""What every login provider tempa-api runs itself shares (TEMPA-062, TEMPA-336): the error a failed sign-in
raises and the HTTP calls to the provider."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx

TIMEOUT = 15.0


class ProviderError(Exception):
    """The provider did not complete the sign-in; the message is safe to show (it never holds a token)."""


@contextmanager
def client(http: httpx.Client | None) -> Iterator[httpx.Client]:
    """The given client (tests), or a new one for this sign-in only."""
    if http is not None:
        yield http
        return
    with httpx.Client() as new:
        yield new


def post_form(
    http: httpx.Client, url: str, data: dict[str, str], *, headers: dict[str, str] | None = None
) -> dict[str, Any]:
    """POST a form to a provider's token endpoint; its JSON object, or `ProviderError`."""
    try:
        response = http.post(
            url, data=data, headers={"accept": "application/json"} | (headers or {}), timeout=TIMEOUT
        )
    except httpx.HTTPError as exc:
        raise ProviderError(f"the provider could not be reached ({type(exc).__name__})") from exc
    try:
        body: Any = response.json()
    except ValueError:
        body = None
    if response.status_code != 200 or not isinstance(body, dict):
        raise ProviderError(f"the code exchange failed (HTTP {response.status_code})")
    if "error" in body:
        # OAuth errors are codes such as invalid_grant or bad_verification_code; no secret is in them.
        raise ProviderError(f"the code exchange failed ({str(body['error'])[:64]})")
    return body
