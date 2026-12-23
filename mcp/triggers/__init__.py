"""Trigger kinds (every, file): one class per kind, found through the registry. Importing this package registers every
built-in kind; `find` and `kinds` are the engine's only way in, `Trigger`/`RunRequest`/`TriggerError` are the interface
a new kind implements."""
from .base import RunRequest, Trigger, TriggerError
from .registry import find, kinds
from . import every, file  # noqa: F401  (imported for the registration their modules do)

__all__ = ["RunRequest", "Trigger", "TriggerError", "find", "kinds"]
