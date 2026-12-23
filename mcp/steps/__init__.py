"""Step kinds: one class per kind (agent, shell, diff, workflow, person, decision, parallel), found through the registry instead of a chain
of `if`s in the engine. Importing this package registers every built-in kind; `find` and `kinds` are the engine's
only way in, `Step`/`StepResult`/`StepError` are the interface a new kind implements."""
from .base import Step, StepError, StepResult
from .registry import find, kinds, kinds_of
from . import agent, decision, diff, parallel, person, shell, workflow  # noqa: F401  (imported for the registration their modules do)

__all__ = ["Step", "StepError", "StepResult", "find", "kinds"]
