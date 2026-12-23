"""The five kinds of property a workflow can state about its own run (ADR 0010, decisions 2 and 3), and the
parsing that turns a workflow's `properties:` list into `Pattern` objects. One class per kind, all behind the
`Pattern` interface, found through a small registry (the same shape as `mcp/steps/registry.py`): a new kind is
one class and one line (`@register`), nothing here or in the engine needs to change.

A run is a sequence of events (`mcp/verify/model.py`): each event is a `frozenset[str]` of names - a step id, a
tag as `#tag`, or `<id>.<signal>`. A property's monitor reads these one by one (`step`) and says `BROKEN` the
moment it is broken, or stays in some other state; at the end of a run that passed, `owed` says whether it is
still waiting on something. `step` is a pure function: no side effects, so the same monitor can run inside the
proof search (`check.py`) and while a real run goes on."""
from dataclasses import dataclass, replace
from typing import Any, ClassVar, Final, Hashable, Mapping, Protocol, Sequence

BROKEN: Final = "broken"

NEVER: Final[str] = "never"
ONLY_AFTER: Final[str] = "only_after"
AT_MOST: Final[str] = "at_most"
EVENTUALLY: Final[str] = "eventually"
ALWAYS_FOLLOWED: Final[str] = "always_followed"


class Pattern(Protocol):
    kind: ClassVar[str]          # the YAML key: never, only_after, at_most, eventually, always_followed
    safety: ClassVar[bool]       # True: can only be broken by something happening
    name: str                    # the property's `name:`, or its text when it has none

    def text(self) -> str: ...                              # the property in one plain sentence
    def mentions(self) -> frozenset[str]: ...                # the names it talks about
    def start(self) -> Hashable: ...                         # the monitor's first state
    def step(self, state: Hashable, event: frozenset[str]) -> Hashable: ...   # next state, or BROKEN
    def owed(self, state: Hashable) -> bool: ...             # at the end of a passed run: still owed?


class PropertyError(Exception):
    """A `properties:` entry that cannot be read. `str(e)` names the entry."""


_registry: list[type] = []


def register(cls: type) -> type:
    """Add a pattern class to the registry. Returns the class, so it can be used as a decorator."""
    _registry.append(cls)
    return cls


def kinds() -> list[str]:
    """The `kind` of every registered class, in registration order."""
    return [cls.kind for cls in _registry]


def _by_kind() -> dict[str, type]:
    return {cls.kind: cls for cls in _registry}


def _str_field(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"`{label}` must be a non-empty string")
    return value


def _mapping_fields(value: Any, required: tuple[str, ...], label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value.keys()) != set(required):
        raise ValueError(f"`{label}` must be a mapping with exactly {' and '.join(required)}")
    return dict(value)


@register
@dataclass(frozen=True)
class Never:
    """`never: X`: broken by the first event that has X."""
    what: str
    name: str = ""
    kind: ClassVar[str] = NEVER
    safety: ClassVar[bool] = True

    @classmethod
    def build(cls, value: Any) -> "Never":
        return cls(what=_str_field(value, NEVER))

    def text(self) -> str:
        return f"'{self.what}' never happens"

    def mentions(self) -> frozenset[str]:
        return frozenset({self.what})

    def start(self) -> Hashable:
        return "watching"

    def step(self, state: Hashable, event: frozenset[str]) -> Hashable:
        return BROKEN if self.what in event else state

    def owed(self, state: Hashable) -> bool:
        return False


@register
@dataclass(frozen=True)
class OnlyAfter:
    """`only_after: {what: X, first: Y}`: broken by an event with X when no earlier event had Y. An event with
    both does not count as Y first - so the break is checked before the move to "seen Y" is made."""
    what: str
    first: str
    name: str = ""
    kind: ClassVar[str] = ONLY_AFTER
    safety: ClassVar[bool] = True

    @classmethod
    def build(cls, value: Any) -> "OnlyAfter":
        fields = _mapping_fields(value, ("what", "first"), ONLY_AFTER)
        return cls(what=_str_field(fields["what"], "what"), first=_str_field(fields["first"], "first"))

    def text(self) -> str:
        return f"'{self.what}' never happens unless '{self.first}' happened earlier"

    def mentions(self) -> frozenset[str]:
        return frozenset({self.what, self.first})

    def start(self) -> Hashable:
        return "before"

    def step(self, state: Hashable, event: frozenset[str]) -> Hashable:
        if self.what in event and state == "before":
            return BROKEN
        if self.first in event and self.what not in event:
            return "after"
        return state

    def owed(self, state: Hashable) -> bool:
        return False


@register
@dataclass(frozen=True)
class AtMost:
    """`at_most: {what: X, times: n}`: broken by event number n+1 with X."""
    what: str
    times: int
    name: str = ""
    kind: ClassVar[str] = AT_MOST
    safety: ClassVar[bool] = True

    @classmethod
    def build(cls, value: Any) -> "AtMost":
        fields = _mapping_fields(value, ("what", "times"), AT_MOST)
        what = _str_field(fields["what"], "what")
        times = fields["times"]
        if not isinstance(times, int) or isinstance(times, bool) or times < 0:
            raise ValueError("`times` must be a whole number, 0 or more")
        return cls(what=what, times=times)

    def text(self) -> str:
        return f"'{self.what}' happens at most {self.times} times"

    def mentions(self) -> frozenset[str]:
        return frozenset({self.what})

    def start(self) -> Hashable:
        return 0

    def step(self, state: Hashable, event: frozenset[str]) -> Hashable:
        if self.what not in event:
            return state
        count = state + 1
        return BROKEN if count > self.times else count

    def owed(self, state: Hashable) -> bool:
        return False


@register
@dataclass(frozen=True)
class Eventually:
    """`eventually: X`: owed until an event has X. Judged only at the end of a run that passed."""
    what: str
    name: str = ""
    kind: ClassVar[str] = EVENTUALLY
    safety: ClassVar[bool] = False

    @classmethod
    def build(cls, value: Any) -> "Eventually":
        return cls(what=_str_field(value, EVENTUALLY))

    def text(self) -> str:
        return f"the run eventually does '{self.what}'"

    def mentions(self) -> frozenset[str]:
        return frozenset({self.what})

    def start(self) -> Hashable:
        return False

    def step(self, state: Hashable, event: frozenset[str]) -> Hashable:
        return bool(state) or self.what in event

    def owed(self, state: Hashable) -> bool:
        return not state


@register
@dataclass(frozen=True)
class AlwaysFollowed:
    """`always_followed: {what: X, by: Y}`: owed from an event with X until a later event with Y. The state is
    how many X's are still waiting for their Y; a Y in the same event as its own X does not resolve it."""
    what: str
    by: str
    name: str = ""
    kind: ClassVar[str] = ALWAYS_FOLLOWED
    safety: ClassVar[bool] = False

    @classmethod
    def build(cls, value: Any) -> "AlwaysFollowed":
        fields = _mapping_fields(value, ("what", "by"), ALWAYS_FOLLOWED)
        return cls(what=_str_field(fields["what"], "what"), by=_str_field(fields["by"], "by"))

    def text(self) -> str:
        return f"'{self.what}' is always followed later by '{self.by}'"

    def mentions(self) -> frozenset[str]:
        return frozenset({self.what, self.by})

    def start(self) -> Hashable:
        return 0

    def step(self, state: Hashable, event: frozenset[str]) -> Hashable:
        count = state
        if self.by in event and count > 0:
            count -= 1
        if self.what in event:
            count += 1
        return count

    def owed(self, state: Hashable) -> bool:
        return state > 0


def _parse_one(i: int, entry: Any) -> Pattern:
    if not isinstance(entry, Mapping):
        raise PropertyError(f"property {i}: must be a mapping")
    by_kind = _by_kind()
    present = [k for k in entry if k in by_kind]
    if len(present) != 1:
        raise PropertyError(f"property {i}: needs exactly one of {sorted(by_kind)}, found {sorted(present)}")
    cls = by_kind[present[0]]
    try:
        pat = cls.build(entry[present[0]])
    except ValueError as e:
        raise PropertyError(f"property {i}: {e}") from e
    if "name" in entry:
        name = entry["name"]
        if not isinstance(name, str) or not name.strip():
            raise PropertyError(f"property {i}: `name` must be a non-empty string")
    else:
        name = pat.text()
    return replace(pat, name=name)


def parse(props: Sequence[Mapping[str, Any]]) -> list[Pattern]:
    """Every entry of a workflow's `properties:`, turned into a `Pattern`. Raises `PropertyError` naming the
    first entry that cannot be read."""
    return [_parse_one(i, entry) for i, entry in enumerate(props)]


def problems(props: Any) -> list[str]:
    """Every problem in `props` (a workflow's `properties:`, before it is known to be a usable list), one
    message per bad entry, each naming the entry. Never raises; an empty list means `parse` will not raise."""
    if props is None:
        return []
    if not isinstance(props, list):
        return ["`properties` must be a list"]
    msgs: list[str] = []
    for i, entry in enumerate(props):
        try:
            _parse_one(i, entry)
        except PropertyError as e:
            msgs.append(str(e))
    return msgs
