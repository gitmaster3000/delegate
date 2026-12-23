"""Registry of step kinds: `register` adds one (built-in kinds register themselves on import; a workflow's own
code can register more without touching the engine), `find` picks the right one for a step."""
from typing import Any, Mapping

from .base import Step, StepError

_registry: list[type[Step]] = []


def register(cls: type[Step]) -> type[Step]:
    """Add a step class to the registry. Returns the class, so it can be used as a decorator."""
    _registry.append(cls)
    return cls


def find(st: Mapping[str, Any]) -> type[Step]:
    """The first registered class whose `matches` is true for this step. `StepError` naming the step's id when
    none matches."""
    for cls in _registry:
        if cls.matches(st): return cls
    raise StepError(st.get("id"))


def kinds() -> list[str]:
    """The `kind` of every registered class, in registration order."""
    return [cls.kind for cls in _registry]


def kinds_of(st: Mapping[str, Any]) -> list[str]:
    """The `kind` of every registered class that matches this step (a valid step matches exactly one)."""
    return [cls.kind for cls in _registry if cls.matches(st)]
