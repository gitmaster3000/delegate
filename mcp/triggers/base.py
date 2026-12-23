"""The trigger interface: one class per kind. `fire_due` (engine.py) finds the right class through the registry and
asks it what is due; starting the runs, the saved state and the on/off switch stay in the engine."""
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar, Mapping, Protocol


@dataclass(frozen=True)
class RunRequest:
    """One run a trigger wants started: the vars it gives the workflow and why, in words (shown in the run's title).
    `skipped` is a run that was due but had no room: the engine starts nothing and says so on the trigger."""
    vars: Mapping[str, str]
    reason: str
    skipped: bool = False


class Trigger(Protocol):
    """One trigger kind. `kind` names it in the YAML; `at_once` is how many of its runs may go at the same time;
    `matches` picks it for a trigger spec; `problems` says what is wrong with the YAML; `text` says when it fires;
    `due` lists the runs to start now."""
    kind: ClassVar[str]
    at_once: ClassVar[int]

    @classmethod
    def matches(cls, spec: Mapping) -> bool: ...

    @classmethod
    def problems(cls, spec: Mapping) -> list[str]: ...

    def __init__(self, spec: Mapping) -> None: ...

    def text(self) -> str: ...

    def due(self, now: datetime, memory: dict, room: int) -> list[RunRequest]:
        """`memory` is this trigger's own dict, changed in place and kept by the caller; `room` is how many runs it
        may start now (0 or more). What is due beyond `room` comes back with `skipped` set."""
        ...

    def refused(self, memory: dict, req: RunRequest, now: datetime) -> None:
        """The start of `req` was refused: change `memory` so it may be asked for again later, or not at all."""
        ...


class TriggerError(Exception):
    """No registered trigger kind matches a spec, or a spec is not usable."""
