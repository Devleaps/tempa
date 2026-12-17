from typing import Any

from sqlalchemy.types import UserDefinedType


class Ltree(UserDefinedType[str]):
    """PostgreSQL ltree, used for node paths such as devleaps.opco_nl.team_platform."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return "LTREE"


def to_ltree_label(key: str) -> str:
    """ltree labels allow letters, digits and underscores only; node keys use hyphens."""
    return key.replace("-", "_")
