"""The `person` step kind: asks a person a question and waits. The run saves, ends its process and has the status
`waiting`; `answer_run` (engine.py) gives the answer and starts the run again, and the step then ends with the
chosen word as its signal and the note as its output."""
from typing import Any, Mapping

from .base import StepResult, Waiting
from .registry import register


@register
class PersonStep:
    kind = "person"

    @classmethod
    def matches(cls, st: Mapping[str, Any]) -> bool:
        return "person" in st

    def run(self, run: Any, st: Mapping[str, Any], loop: Mapping[str, Any] | None) -> StepResult:
        answer = run.take_answer(st["id"])
        if answer:
            return StepResult(answer["signal"], text=answer.get("note") or "", data={"by": answer.get("by"), "at": answer.get("at")})
        question = run.render(st["person"], loop)
        show = run.render(st["show"], loop) if st.get("show") else ""
        run.ask(st["id"], question, show, st.get("signals") or ["done"])
        raise Waiting(st["id"])
