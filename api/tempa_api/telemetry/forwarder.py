"""Hands scrubbed OTLP payloads to the internal OTEL Collector."""

from typing import Annotated, Protocol

import httpx
from fastapi import Depends

from tempa_api.config import SettingsDep
from tempa_api.telemetry.codec import PROTOBUF


class ForwardError(Exception):
    """The collector could not be reached."""


class Forwarder(Protocol):
    async def forward(self, path: str, payload: bytes) -> int:
        """POST a binary protobuf export request to `path` (for example /v1/logs); return the status."""
        ...


class HttpForwarder:
    def __init__(self, base_url: str, token: str | None, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = {"Content-Type": PROTOBUF}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self.timeout = timeout

    async def forward(self, path: str, payload: bytes) -> int:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(f"{self.base_url}{path}", content=payload, headers=self.headers)
        except httpx.HTTPError as exc:
            raise ForwardError(str(exc)) from exc
        return response.status_code


def get_forwarder(settings: SettingsDep) -> Forwarder:
    token = settings.otel_collector_token
    return HttpForwarder(settings.otel_collector_url, token.get_secret_value() if token else None)


ForwarderDep = Annotated[Forwarder, Depends(get_forwarder)]
