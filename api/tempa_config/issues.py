from dataclasses import dataclass
from typing import Literal

MAX_MESSAGE = 500
"""Longest issue message; longer ones end in an ellipsis."""


@dataclass(frozen=True)
class Issue:
    file: str
    """Path relative to the config repo root."""
    line: int | None
    message: str
    level: Literal["error", "warning"] = "error"

    def __post_init__(self) -> None:
        # A message may quote what the config says; a huge value is cut, so an issue list stays small whatever
        # was uploaded (TEMPA-219).
        if len(self.message) > MAX_MESSAGE:
            object.__setattr__(self, "message", self.message[: MAX_MESSAGE - 1] + "…")

    def __str__(self) -> str:
        where = f"{self.file}:{self.line}" if self.line else self.file
        return f"{where}: {self.level}: {self.message}"

    def github_annotation(self) -> str:
        line = f",line={self.line}" if self.line else ""
        return f"::{self.level} file={self.file}{line}::{self.message}"
