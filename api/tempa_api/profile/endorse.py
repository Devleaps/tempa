"""`python -m tempa_api.profile.endorse`: the previous signing key vouches for the new one (TEMPA-237).

Run it once during a signing key rotation, on a machine that holds the previous key's seed, and put the JSON
it prints into `TEMPA_SIGNING_KEY_ENDORSEMENTS` (a JSON list) next to the new key. CLIs pinned the keys they
saw at login; they take the new key only with this endorsement. The seeds come from the environment, never
from the command line, and nothing secret is printed.

    TEMPA_ENDORSE_PREVIOUS_KEY_ID=tempa-2026-10 TEMPA_ENDORSE_PREVIOUS_SEED=… \\
    TEMPA_ENDORSE_NEW_KEY_ID=tempa-2026-11 TEMPA_ENDORSE_NEW_SEED=… \\
    uv run python -m tempa_api.profile.endorse
"""

import json
import os
import sys

from tempa_api.profile.signing import SigningKey, endorse_key


def main(env: dict[str, str]) -> int:
    names = (
        "TEMPA_ENDORSE_PREVIOUS_KEY_ID",
        "TEMPA_ENDORSE_PREVIOUS_SEED",
        "TEMPA_ENDORSE_NEW_KEY_ID",
        "TEMPA_ENDORSE_NEW_SEED",
    )
    missing = [n for n in names if not env.get(n)]
    if missing:
        print(f"missing: {', '.join(missing)}", file=sys.stderr)
        return 2
    previous = SigningKey.from_seed(env[names[0]], env[names[1]])
    new = SigningKey.from_seed(env[names[2]], env[names[3]])
    print(json.dumps(endorse_key(new.key_id, new.public_b64url, previous)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(dict(os.environ)))
