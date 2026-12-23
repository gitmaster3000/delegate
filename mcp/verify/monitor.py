"""Properties watched during a run (ADR 0010, decision 5): the same monitors the proof search uses
(`mcp/verify/check.py`), fed the real events of a run as they happen instead of every path of the model.

`Watch` keeps one monitor state per pattern, side by side. `before` feeds a step's start event to every
pattern still holding; if that would break one, nothing is kept - the caller leaves the step unrun, so the
event never really happened. `after` feeds a step's end event and commits whatever it finds, broken or not,
because the step has already run and that is simply what happened. `feed` replays events already known to have
happened (a resumed run's own earlier trace, or another run's trace handed to this one) without judging them:
it is bookkeeping, not a check."""
from typing import Hashable, Sequence

from .patterns import BROKEN, Pattern

HOLDS, OWED, BROKEN_STATE = "holds", "owed", "broken"


class Watch:
    """One monitor per pattern in `patterns`, kept by position (not by name, since two patterns may share a
    name). `self.events` is every event this `Watch` was fed, in order, each as a sorted list of names."""

    def __init__(self, patterns: Sequence[Pattern]) -> None:
        self.patterns: list[Pattern] = list(patterns)
        self._state: list[Hashable] = [p.start() for p in self.patterns]
        self._broken: list[bool] = [False] * len(self.patterns)
        self.events: list[list[str]] = []

    def _try(self, event: frozenset[str]) -> tuple[list[Hashable], list[bool], str | None]:
        """`event`, fed to every pattern not already broken, without touching this `Watch`'s own state. Returns
        the states and broken flags it would have after, and the name of the first pattern newly broken (if
        any), so a caller can choose whether to keep the result."""
        states, broken = list(self._state), list(self._broken)
        broken_name = None
        for i, p in enumerate(self.patterns):
            if broken[i]: continue
            s = p.step(states[i], event)
            if s is BROKEN:
                broken[i] = True
                if broken_name is None: broken_name = p.name
            else:
                states[i] = s
        return states, broken, broken_name

    def before(self, step_id: str, tags: Sequence[str]) -> str | None:
        """The start event of `step_id`: its id, and each of `tags` as `#tag`. A name back means that
        property would be broken; nothing here changes, so the step can be left unrun."""
        event = frozenset({step_id, *(f"#{t}" for t in tags)})
        states, broken, name = self._try(event)
        if name is not None: return name
        self._state, self._broken = states, broken
        self.events.append(sorted(event))
        return None

    def after(self, step_id: str, signal: str) -> str | None:
        """The end event of `step_id`: `<step_id>.<signal>`. Always committed - the step has already run."""
        event = frozenset({f"{step_id}.{signal}"})
        self._state, self._broken, name = self._try(event)
        self.events.append(sorted(event))
        return name

    def owed(self) -> list[str]:
        """Names of every property still owed (a liveness property not yet satisfied), in pattern order. A
        property already broken is never owed."""
        return [p.name for i, p in enumerate(self.patterns) if not self._broken[i] and p.owed(self._state[i])]

    def status(self) -> list[dict[str, str]]:
        owed = set(self.owed())
        out = []
        for i, p in enumerate(self.patterns):
            state = BROKEN_STATE if self._broken[i] else OWED if p.name in owed else HOLDS
            out.append({"name": p.name, "text": p.text(), "state": state})
        return out

    def feed(self, events: Sequence[Sequence[str]]) -> None:
        """Replay `events`, in order, as things that already happened: updates every pattern's state (and
        marks a pattern broken when that is what truly happened) but never reports a break."""
        for names in events:
            self._state, self._broken, _ = self._try(frozenset(names))
            self.events.append(sorted(names))
