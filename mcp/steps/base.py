"""The step interface: one class per step kind. `Run.run_step` (engine.py) finds the right class through the
registry and calls its `run`; everything the same across kinds (events, state, timing, cost) stays in the engine."""
from dataclasses import dataclass
from typing import Any, ClassVar, Mapping, Protocol


@dataclass(frozen=True)
class StepResult:
    """What a step kind's `run` reports back to `Run.run_step`. `signal` may be any word: `"failed"` always
    fails the step (unless the step's `next:` sends it somewhere else), every other word (`"done"` included)
    counts as passed. Most kinds only ever return `"done"` or `"failed"`; the `shell` kind can return a word of
    its own, read from a `SIGNAL: <word>` line. `text` is the step's output; `data` carries whatever extra
    bookkeeping that kind needs recorded (cost, session, model, the raw exit code, stderr) - every key is
    optional, defaulted by the engine when absent."""
    signal: str
    text: str = ""
    data: Mapping[str, Any] | None = None


class Step(Protocol):
    """One step kind. `kind` names it for `validate` and the state tree; `matches` picks it for a given step;
    `run` does the kind's own work and reports a `StepResult`."""
    kind: ClassVar[str]

    @classmethod
    def matches(cls, st: Mapping[str, Any]) -> bool: ...

    def run(self, run: Any, st: Mapping[str, Any], loop: Mapping[str, Any] | None) -> StepResult: ...


class StepError(Exception):
    """No registered step kind matches a step."""


class Waiting(Exception):
    """A person step has no answer yet: the run saves and ends as `waiting`. Defined here, not in engine.py: the
    engine runs as `__main__` in a run's process, and a step that raised `engine.Waiting` would raise another
    module's class than the one the engine catches."""
    def __init__(self, step: str) -> None:
        self.step = step
        super().__init__(step)
