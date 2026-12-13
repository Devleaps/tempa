"""A theme per client (#676), the core's part: the theme derived from a branding's colours and the images it
takes (pure). A partner setting its client's branding, and what shows it, are the cloud module's tests
(modules/cloud/tests/test_client_branding.py).
"""

import base64

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from tempa_api.db.models import TenantBranding
from tempa_api.services import branding
from tempa_api.services.branding import (
    DARK_GROUNDS,
    LIGHT_GROUNDS,
    TEXT_CONTRAST,
    UI_CONTRAST,
    WHITE,
    BrandingChange,
    Colours,
    NotAnImage,
    contrast,
    derive,
    worst,
)
from tests.auth_helpers import entra_token

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(range(64))
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + bytes(32)
SVG_SCRIPT = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
SVG_EXTERNAL = b'<?xml version="1.0"?><svg><image href="https://evil.example/x.png"/></svg>'
OWNER = entra_token("owner@example.com", ["grp-platform-owners"])


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def brand_devleaps(db: Session) -> None:
    """The home tenant branded straight in the database, as its partner would (the cloud module's tests set
    it through the API): the evidence module's tests read it."""
    db.add(
        TenantBranding(
            tenant_id="devleaps",
            display_name="Devleaps Client",
            accent="#1a6dff",
            logo_light=PNG,
            logo_light_type="image/png",
            updated_by="pa@example.com",
        )
    )
    db.commit()


# --- the theme derived from the colours (pure) --------------------------------------------------------------

SAMPLES = [
    "#000000", "#ffffff", "#ffeb3b", "#1a6dff", "#ff7a1a", "#777777", "#00ff00", "#0a0a0a",
    "#e91e63", "#3f51b5", "#9e9e9e", "#ffd600", "#004d40", "#8a5a00", "#5b8cff", "#c8282b",
]  # fmt: skip


@pytest.mark.parametrize("accent", SAMPLES)
def test_every_derived_colour_meets_the_contrast_rules(accent: str) -> None:
    theme = derive(accent, accent)
    # Text and filled controls: 4.5:1 on every ground of every theme, in both modes.
    assert worst(theme.dark_accent, DARK_GROUNDS) >= TEXT_CONTRAST
    assert contrast(theme.dark_accent, theme.dark_on_accent) >= TEXT_CONTRAST
    assert contrast(theme.dark_accent_hover, theme.dark_on_accent) >= TEXT_CONTRAST
    assert worst(theme.light_accent, LIGHT_GROUNDS) >= TEXT_CONTRAST
    assert contrast(theme.light_accent, WHITE) >= TEXT_CONTRAST
    assert theme.dark_accent_2 and theme.light_accent_2
    assert worst(theme.dark_accent_2, DARK_GROUNDS) >= TEXT_CONTRAST
    assert worst(theme.light_accent_2, LIGHT_GROUNDS) >= TEXT_CONTRAST
    # Borders and controls (the focus ring is the second accent, the active marker the accent): 3:1 at least.
    assert worst(theme.dark_accent_2, DARK_GROUNDS) >= UI_CONTRAST


def test_a_colour_that_fails_contrast_is_adjusted_with_a_message() -> None:
    theme = derive("#ffeb3b")  # a light yellow: fine on the dark grounds, unreadable on white
    assert theme.dark_accent == "#ffeb3b"
    assert theme.light_accent != "#ffeb3b"
    [note] = theme.adjustments
    assert "#ffeb3b" in note and "light mode" in note and "darkened" in note and "4.5:1" in note
    assert theme.light_accent in note


def test_a_colour_that_passes_is_kept_and_reported_nowhere() -> None:
    theme = derive("#1a1a6e", "#5a3a00")
    assert theme.light_accent == "#1a1a6e" and theme.light_accent_2 == "#5a3a00"
    assert not any("light mode" in note for note in theme.adjustments)


@pytest.mark.parametrize("value", ["red", "#fff", "#12345g", "url(x)", "#1a6dff;color:red", "var(--x)"])
def test_a_colour_is_a_hex_value_never_css(value: str) -> None:
    with pytest.raises(ValidationError):
        Colours(accent=value)


def test_there_is_no_way_to_hide_powered_by() -> None:
    with pytest.raises(ValidationError):
        BrandingChange.model_validate({"display_name": "A", "accent": "#123456", "powered_by": False})
    with pytest.raises(ValidationError):
        BrandingChange.model_validate({"display_name": "A", "accent": "#123456", "hide_powered_by": True})


@pytest.mark.parametrize("svg", [SVG_SCRIPT, SVG_EXTERNAL, b"  <svg onload='x()'/>"])
def test_an_svg_is_refused_saying_why(svg: bytes) -> None:
    with pytest.raises(NotAnImage, match="SVG is not accepted"):
        branding.image_type(svg)


def test_only_png_and_webp_are_images() -> None:
    assert branding.image_type(PNG) == "image/png"
    assert branding.image_type(WEBP) == "image/webp"
    for other in (b"GIF89a" + bytes(16), b"\xff\xd8\xff\xe0" + bytes(16), b"<html>", b"RIFF0000WAVE"):
        with pytest.raises(NotAnImage):
            branding.image_type(other)
