"""Proof before a run (ADR 0010, decision 4): for each property, a breadth-first search over pairs of (model
state, monitor state), from the model's first state. Entering a state feeds its `atoms` (when not empty); taking
an edge feeds its `events`, in order. The result is `proven`, `broken` (with the shortest run that breaks it),
or `cannot be shown` (a closed child stood in the way, and nothing broke anyway)."""
import heapq
from dataclasses import dataclass
from typing import Hashable, Sequence

from .model import END, FAILED, Model
from .patterns import BROKEN, Pattern


@dataclass(frozen=True)
class Finding:
    name: str
    text: str
    verdict: str                 # "proven", "broken" or "cannot be shown"
    path: tuple[str, ...]        # for "broken": the shortest run that breaks it, as readable items


def _label(event: frozenset[str]) -> str:
    """One event, as a readable path item: a start (a state's atoms) shows the step's id, dropping its tags; an
    end (an edge's event) is already `<id>.<signal>`, its only member."""
    plain = [x for x in event if not x.startswith("#")]
    return plain[0] if plain else next(iter(event))


def _feed(pattern: Pattern, state: Hashable, path: tuple[str, ...],
          events: Sequence[frozenset[str]]) -> tuple[Hashable, tuple[str, ...], bool]:
    """`events`, fed to the monitor in order. Returns the monitor's state after, the path with one item added
    per event, and whether it broke partway through (the remaining events are never fed)."""
    for event in events:
        state = pattern.step(state, event)
        path = path + (_label(event),)
        if state is BROKEN:
            return state, path, True
    return state, path, False


def _check_one(model: Model, pattern: Pattern) -> Finding:
    heap: list[tuple[int, str, Hashable, tuple[str, ...]]] = [(0, model.initial, pattern.start(), ())]
    best: dict[tuple[str, Hashable], int] = {}
    saw_closed = False
    while heap:
        dist, mstate, mon, path = heapq.heappop(heap)
        key = (mstate, mon)
        if best.get(key, dist + 1) <= dist:
            continue
        best[key] = dist
        if mstate == FAILED:
            continue
        if mstate == END:
            if pattern.owed(mon):
                return Finding(pattern.name, pattern.text(), "broken", path + ("end",))
            continue
        state = model.states[mstate]
        if state.closed:
            saw_closed = True
        mon, path, broke = _feed(pattern, mon, path, [state.atoms] if state.atoms else [])
        if broke:
            return Finding(pattern.name, pattern.text(), "broken", path)
        for edge in state.edges:
            emon, epath, ebroke = _feed(pattern, mon, path, edge.events)
            if ebroke:
                return Finding(pattern.name, pattern.text(), "broken", epath)
            ekey = (edge.target, emon)
            if best.get(ekey, len(epath) + 1) > len(epath):
                heapq.heappush(heap, (len(epath), edge.target, emon, epath))
    verdict = "cannot be shown" if saw_closed else "proven"
    return Finding(pattern.name, pattern.text(), verdict, ())


def check(model: Model, patterns: Sequence[Pattern]) -> list[Finding]:
    """One `Finding` per pattern, in the order given. No side effects; the same model and patterns always give
    the same findings."""
    return [_check_one(model, pattern) for pattern in patterns]
