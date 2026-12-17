"""A partner's client's branding (#676): display name, logos, colours, and the theme derived from them.

**Who.** The partner that manages a client sets it (`services/client_branding.py`, `/v1/partner/clients/{id}/
branding`, MCP `set_client_branding`); the client's own people only read it. It is not tied to a plan, and
there is no custom domain: everyone stays on the Tempa domain.

**Colours.** A partner gives an accent and optionally a second accent, as `#rrggbb` (never free CSS). The
console paints the full token set from them for both the dark and the light mode (`derive`): the accent is
moved towards white (dark mode) or black (light mode) until it reads at 4.5:1 against every ground of every
Tempa theme and a text colour on it reads at 4.5:1 too; the second accent until it reads at 4.5:1 as text
(borders and controls need 3:1, which 4.5:1 covers). A colour that had to move is reported in `adjustments`,
so the partner sees what the tenant gets before saving.

**Images.** PNG or WebP only, recognised by their first bytes whatever a client says, at most
`MAX_IMAGE_BYTES`. SVG is refused: Tempa has no SVG sanitiser, and an SVG can carry scripts and external
references. The bytes are served from tempa-api's own origin (through tempa-web) by `/v1/branding/{tenant}/
assets/{asset}`, never inside a list or detail answer.

**Powered by.** Every branded surface says `POWERED_BY`; nothing in the branding turns it off. A tenant
without branding looks as Tempa always did, without it.

Pure apart from `load` and `asset_of`, which read through a session bound to the tenant.
"""

import base64
import binascii
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from tempa_api.db.models import TenantBranding

POWERED_BY = "Powered by Tempa · Devleaps"
MAX_IMAGE_BYTES = 256 * 1024
MAX_IMAGE_BASE64 = (MAX_IMAGE_BYTES + 2) // 3 * 4
TEXT_CONTRAST = 4.5
UI_CONTRAST = 3.0

Asset = Literal["logo_light", "logo_dark", "favicon"]
ASSETS: tuple[Asset, ...] = ("logo_light", "logo_dark", "favicon")
ASSET_PATHS: dict[str, Asset] = {"logo-light": "logo_light", "logo-dark": "logo_dark", "favicon": "favicon"}
"""The asset endpoint's path segment for each image."""

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
PNG = b"\x89PNG\r\n\x1a\n"
WHITE = "#ffffff"
NEAR_BLACK = "#0c0b0a"

DARK_GROUNDS = (
    *("#0c0b0a", "#141210", "#1c1916", "#221f1b"),  # Forge orange and Devleaps red
    *("#0b0d12", "#12151c", "#181c25", "#1e2430"),  # Temper blue
)
"""Every background, surface and selected surface of the three dark themes (docs/design-system)."""
LIGHT_GROUNDS = ("#f4f5f7", "#ffffff", "#eceef1", "#e4e7eb")
"""The light mode's background and surfaces, the same in every theme."""


class BrandingError(Exception):
    """Refused branding; `status` is the HTTP status the API answers with."""

    status = 422


class TooLarge(BrandingError):
    status = 413


class NotAnImage(BrandingError):
    status = 415


# --- colours ------------------------------------------------------------------------------------------------


def rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def hex_of(red: float, green: float, blue: float) -> str:
    return "#" + "".join(f"{max(0, min(255, round(c))):02x}" for c in (red, green, blue))


def luminance(color: str) -> float:
    """WCAG 2.x relative luminance."""

    def channel(value: int) -> float:
        s = value / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(v) for v in rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    """The WCAG contrast ratio of two colours, 1 to 21."""
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def mix(a: str, b: str, share: float) -> str:
    """`a` moved `share` (0 to 1) of the way to `b`, in sRGB."""
    return hex_of(*(x + (y - x) * share for x, y in zip(rgb(a), rgb(b), strict=True)))


def worst(color: str, grounds: tuple[str, ...]) -> float:
    return min(contrast(color, ground) for ground in grounds)


def on_colour(color: str) -> str:
    """The text colour on a filled control in `color`: near-black or white, whichever reads better."""
    return NEAR_BLACK if contrast(color, NEAR_BLACK) >= contrast(color, WHITE) else WHITE


def white(_: str) -> str:
    return WHITE


def _readable(color: str, grounds: tuple[str, ...], text_on: Callable[[str], str] | None) -> bool:
    return worst(color, grounds) >= TEXT_CONTRAST and (
        text_on is None or contrast(color, text_on(color)) >= TEXT_CONTRAST
    )


def toward(
    color: str, target: str, grounds: tuple[str, ...], text_on: Callable[[str], str] | None = None
) -> str:
    """`color`, or the first step from it towards `target` (2% at a time) that reads at 4.5:1 on every
    ground and, with `text_on`, under the text colour a filled control in it gets. White on the dark grounds
    (with near-black text) and black on the light ones (with white text) always do, so there is always one."""
    for step in range(51):
        candidate = mix(color, target, step / 50)
        if _readable(candidate, grounds, text_on):
            return candidate
    return target


@dataclass(frozen=True)
class Theme:
    """The colours the console paints for a branding, per mode, and what had to move."""

    dark_accent: str
    dark_accent_hover: str
    dark_on_accent: str
    light_accent: str
    dark_accent_2: str | None
    light_accent_2: str | None
    adjustments: tuple[str, ...]

    def json(self) -> dict[str, Any]:
        return {
            "dark": {
                "accent": self.dark_accent,
                "accent_hover": self.dark_accent_hover,
                "on_accent": self.dark_on_accent,
                "accent_2": self.dark_accent_2,
            },
            "light": {
                "accent": self.light_accent,
                "on_accent": WHITE,
                "accent_2": self.light_accent_2,
            },
        }


def _note(label: str, given: str, used: str, mode: str, grounds: tuple[str, ...]) -> str | None:
    if used == given:
        return None
    way = "lightened" if luminance(used) > luminance(given) else "darkened"
    return (
        f"The {label} {given} reads at {worst(given, grounds):.1f}:1 on the {mode} mode's background, under "
        f"the {TEXT_CONTRAST}:1 text needs, so the {mode} mode uses it {way} to {used} "
        f"({worst(used, grounds):.1f}:1)."
    )


def derive(accent: str, accent_2: str | None = None) -> Theme:
    """The token set for both modes from the partner's colours (lower-case `#rrggbb`). Pure."""
    dark = toward(accent, WHITE, DARK_GROUNDS, on_colour)
    on = on_colour(dark)
    hover = mix(dark, WHITE, 0.15)
    if contrast(hover, on) < TEXT_CONTRAST or worst(hover, DARK_GROUNDS) < TEXT_CONTRAST:
        hover = dark
    light = toward(accent, "#000000", LIGHT_GROUNDS, white)  # the light mode's text on the accent is white
    dark_2 = toward(accent_2, WHITE, DARK_GROUNDS) if accent_2 else None
    light_2 = toward(accent_2, "#000000", LIGHT_GROUNDS) if accent_2 else None
    notes = [
        _note("accent", accent, dark, "dark", DARK_GROUNDS),
        _note("accent", accent, light, "light", LIGHT_GROUNDS),
    ]
    if accent_2 and dark_2 and light_2:
        notes += [
            _note("second accent", accent_2, dark_2, "dark", DARK_GROUNDS),
            _note("second accent", accent_2, light_2, "light", LIGHT_GROUNDS),
        ]
    return Theme(dark, hover, on, light, dark_2, light_2, tuple(n for n in notes if n))


# --- the partner's input ------------------------------------------------------------------------------------


def colour(value: str) -> str:
    if not HEX.match(value):
        raise ValueError("a colour is a hex value like #1a6dff (six digits, no CSS)")
    return value.lower()


class Colours(BaseModel):
    """`POST .../branding/preview`: the colours to derive a theme from, nothing saved."""

    model_config = ConfigDict(extra="forbid")

    accent: str = Field(max_length=7)
    accent_2: str | None = Field(None, max_length=7)

    @field_validator("accent", "accent_2")
    @classmethod
    def _hex(cls, value: str | None) -> str | None:
        return None if value is None else colour(value)


class BrandingChange(Colours):
    """`PUT /v1/partner/clients/{id}/branding`. The images are base64 PNG or WebP and tri-state: absent keeps
    what is there, null removes it, a value replaces it. There is no field to hide "Powered by"."""

    display_name: str = Field(min_length=1, max_length=80)
    logo_light: str | None = Field(None, max_length=MAX_IMAGE_BASE64 + 4)
    logo_dark: str | None = Field(None, max_length=MAX_IMAGE_BASE64 + 4)
    favicon: str | None = Field(None, max_length=MAX_IMAGE_BASE64 + 4)

    @field_validator("display_name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("a display name is needed")
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("a display name has no control characters")
        return value


def image_type(data: bytes) -> str:
    """The content type of a logo or favicon from its own first bytes: PNG or WebP, nothing else."""
    if data.startswith(PNG):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    head = data[:512].lstrip().lower()
    if head.startswith((b"<?xml", b"<svg", b"<!doctype svg")) or b"<svg" in head:
        raise NotAnImage(
            "SVG is not accepted: Tempa has no SVG sanitiser, and an SVG can carry scripts and external "
            "references. Send the logo as PNG or WebP."
        )
    raise NotAnImage("a logo or favicon is a PNG or WebP image")


def decode_image(name: str, value: str) -> tuple[bytes, str]:
    """The bytes and content type of one base64 image; refused when it is not PNG or WebP or too large."""
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise BrandingError(f"{name} is not base64") from None
    if len(data) > MAX_IMAGE_BYTES:
        raise TooLarge(
            f"{name} is {len(data)} bytes; at most {MAX_IMAGE_BYTES} ({MAX_IMAGE_BYTES // 1024} KiB)"
        )
    if not data:
        raise NotAnImage(f"{name} is empty")
    try:
        return data, image_type(data)
    except NotAnImage as exc:
        raise NotAnImage(f"{name}: {exc}") from None


def images_of(change: BrandingChange) -> dict[Asset, tuple[bytes, str] | None]:
    """The images the change sets (bytes and type) or removes (None); absent ones are left out."""
    given = change.model_fields_set
    out: dict[Asset, tuple[bytes, str] | None] = {}
    for name in ASSETS:
        if name in given:
            value = getattr(change, name)
            out[name] = None if value is None else decode_image(name, value)
    return out


# --- stored branding ----------------------------------------------------------------------------------------


def load(session: Session, tenant_id: str) -> TenantBranding | None:
    """The tenant's branding without its images' bytes; `session` is bound to the tenant (or a system context
    the caller limited)."""
    return session.scalar(select(TenantBranding).where(TenantBranding.tenant_id == tenant_id))


def asset_of(session: Session, tenant_id: str, name: Asset) -> tuple[bytes, str] | None:
    """One image's bytes and content type, or None."""
    row = session.scalar(
        select(TenantBranding)
        .where(TenantBranding.tenant_id == tenant_id)
        .options(undefer(getattr(TenantBranding, name)))
    )
    if row is None:
        return None
    data: bytes | None = getattr(row, name)
    kind: str | None = getattr(row, f"{name}_type")
    return (bytes(data), kind) if data is not None and kind is not None else None


def json_of(row: TenantBranding) -> dict[str, Any]:
    """The branding as every reader sees it: no bytes, `has_*` for the images, the derived theme with what had
    to move, `version` to tell a changed image apart in a URL, and the fixed `powered_by`."""
    theme = derive(row.accent, row.accent_2)
    return {
        "tenant": row.tenant_id,
        "display_name": row.display_name,
        "accent": row.accent,
        "accent_2": row.accent_2,
        "has_logo_light": row.logo_light_type is not None,
        "has_logo_dark": row.logo_dark_type is not None,
        "has_favicon": row.favicon_type is not None,
        "theme": theme.json(),
        "adjustments": list(theme.adjustments),
        "version": int(row.updated_at.timestamp()) if row.updated_at else 0,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "powered_by": POWERED_BY,
    }


def of_tenant(session: Session, tenant_id: str) -> dict[str, Any] | None:
    row = load(session, tenant_id)
    return json_of(row) if row is not None else None


def preview_json(colours: Colours) -> dict[str, Any]:
    theme = derive(colours.accent, colours.accent_2)
    return {
        "accent": colours.accent,
        "accent_2": colours.accent_2,
        "theme": theme.json(),
        "adjustments": list(theme.adjustments),
        "powered_by": POWERED_BY,
    }


# --- surfaces outside the console ---------------------------------------------------------------------------


def mail_footer(brand: TenantBranding | None) -> str:
    """The lines a branded tenant's mails end with: its name and "Powered by"; nothing without branding."""
    if brand is None:
        return ""
    return f"\n--\n{brand.display_name}\n{POWERED_BY}\n"
