"""Regenerates schema/examples/signed-profile.json from schema/examples/profile.json with the TEST key.

Run from the repo root: cd api && uv run python ../scripts/make-signed-example.py
The fixture lets the Python and TypeScript sides prove they canonicalise and verify identically.
"""

import json
from pathlib import Path

from tempa_api.profile.signing import SigningKey, sign_profile

ROOT = Path(__file__).parents[1] / "schema" / "examples"

key_file = json.loads((ROOT / "signing-test-key.json").read_text())
key = SigningKey.from_seed(key_file["key_id"], key_file["private_seed"])
assert key.public_b64url == key_file["public_key"]

profile = json.loads((ROOT / "profile.json").read_text())
# Exercise the canonical form: non-ASCII text, escapes and nested ordering.
profile["standards"][0]["description"] = "Café & naïve: «quotes» \"double\" \\ back\nslash\ttab"
signed = sign_profile(profile, key)
(ROOT / "signed-profile.json").write_text(json.dumps(signed, indent=2, ensure_ascii=False) + "\n")
print("signature", signed["signature"]["value"])
