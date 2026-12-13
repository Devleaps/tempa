"""OTLP/HTTP request decoding: binary protobuf or JSON, optionally gzip compressed. Pure: no I/O."""

import base64
import json
import zlib
from typing import Any, Literal

from google.protobuf import json_format
from google.protobuf.message import DecodeError, Message

MAX_BODY_BYTES = 8 * 1024 * 1024
"""Upper bound for a decompressed export request."""

PROTOBUF = "application/x-protobuf"
JSON = "application/json"
Format = Literal["protobuf", "json"]

_ID_FIELDS = ("traceId", "spanId", "parentSpanId")


class PayloadError(Exception):
    """The body cannot be decoded as an OTLP export request."""


class UnsupportedMediaTypeError(Exception):
    pass


class PayloadTooLargeError(Exception):
    pass


def media_format(content_type: str | None) -> Format:
    media = (content_type or "").split(";")[0].strip().lower()
    if media == PROTOBUF:
        return "protobuf"
    if media == JSON:
        return "json"
    raise UnsupportedMediaTypeError(f"unsupported content type {content_type!r}, use {PROTOBUF}")


def decompress(body: bytes, content_encoding: str | None) -> bytes:
    encoding = (content_encoding or "identity").strip().lower()
    if encoding == "identity":
        data = body
    elif encoding == "gzip":
        inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            data = inflater.decompress(body, MAX_BODY_BYTES + 1)
        except zlib.error as exc:
            raise PayloadError("invalid gzip body") from exc
        if inflater.unconsumed_tail:
            raise PayloadTooLargeError("decompressed body is too large")
    else:
        raise UnsupportedMediaTypeError(f"unsupported content encoding {content_encoding!r}")
    if len(data) > MAX_BODY_BYTES:
        raise PayloadTooLargeError("body is too large")
    return data


def decode[M: Message](data: bytes, fmt: Format, message: M) -> M:
    """Parse `data` into `message` (an empty request instance) and return it."""
    try:
        if fmt == "protobuf":
            message.ParseFromString(data)
        else:
            json_format.ParseDict(_hex_ids_to_base64(json.loads(data)), message, ignore_unknown_fields=True)
    except (DecodeError, json_format.ParseError, ValueError, TypeError) as exc:
        raise PayloadError(f"invalid OTLP {fmt} payload") from exc
    return message


def encode(message: Message, fmt: Format) -> tuple[bytes, str]:
    if fmt == "protobuf":
        return message.SerializeToString(), PROTOBUF
    return json_format.MessageToJson(message).encode(), JSON


def _hex_ids_to_base64(node: Any) -> Any:
    """OTLP/JSON writes trace and span ids as hex, protobuf JSON mapping expects base64."""
    if isinstance(node, list):
        return [_hex_ids_to_base64(v) for v in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _ID_FIELDS and isinstance(value, str) and value:
            try:
                out[key] = base64.b64encode(bytes.fromhex(value)).decode()
            except ValueError:
                out[key] = value
        else:
            out[key] = _hex_ids_to_base64(value)
    return out
