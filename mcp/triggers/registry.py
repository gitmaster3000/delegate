"""Registry of trigger kinds: `register` adds one (the built-in kinds register themselves on import), `find` picks the
right one for a trigger spec."""
from typing import Mapping

from .base import Trigger, TriggerError

_registry: list[type[Trigger]] = []


def register(cls: type[Trigger]) -> type[Trigger]:
    """Add a trigger class to the registry. Returns the class, so it can be used as a decorator."""
    _registry.append(cls)
    return cls


def find(spec: Mapping) -> type[Trigger]:
    """The first registered class whose `matches` is true for this spec. `TriggerError` when none matches."""
    for cls in _registry:
        if cls.matches(spec): return cls
    raise TriggerError(f"no trigger kind matches {sorted(spec)} (kinds: {', '.join(kinds())})")


def kinds() -> list[str]:
    """The `kind` of every registered class, in registration order."""
    return [cls.kind for cls in _registry]
