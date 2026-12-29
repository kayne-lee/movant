"""Core data models for Movant verification runs and evidence reports."""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Verdict(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    CANT = "CANT"


class OldUnavailable(Exception):
    """Raised when the old API version is no longer available."""


class BudgetExceeded(Exception):
    """Raised when a verification run exceeds its execution budget."""


@dataclass(frozen=True)
class Response:
    status: int
    body: Any

    def __post_init__(self) -> None:
        object.__setattr__(self, "body", copy.deepcopy(self.body))


@dataclass(frozen=True)
class HttpCall:
    method: str
    path: str
    query: dict[str, Any]
    body: Any
    status: int
    json: Any


@dataclass(frozen=True)
class RunResult:
    """Outcome of a single customer-code invocation."""

    output: Any
    error: str | None
    calls: list[HttpCall]
    effects: list[Any]

    def same_as(self, other: RunResult) -> bool:
        """Equivalence definition: same error/output status and identical side effects."""
        return (
            bool(self.error) == bool(other.error)
            and self.output == other.output
            and self.effects == other.effects
        )


@dataclass
class EvidenceReport:
    """Structured evidence produced by a verification run."""

    case_id: str
    verdict: Verdict
    reason: str
    judge: str  # "old_api" | "converter_verified" | "converter_untrusted"
    stages_run: list[str] = field(default_factory=list)
    worlds_tested: int = 0
    requests_compared: int = 0
    distinct_outputs: int = 0
    witness: dict[str, Any] | None = None
    gaps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["verdict"] = self.verdict.value
        return d
