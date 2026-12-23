"""The `diff` step kind: writes the run's diff since it started."""
from typing import Any, Mapping

from .base import StepResult
from .registry import register


@register
class DiffStep:
    kind = "diff"

    @classmethod
    def matches(cls, st: Mapping[str, Any]) -> bool:
        return "diff" in st

    def run(self, run: Any, st: Mapping[str, Any], loop: Mapping[str, Any] | None) -> StepResult:
        code, out, err = run.diff()
        return StepResult("done" if code == 0 else "failed", text=out, data={"code": code, "err": err})
