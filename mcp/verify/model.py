"""A workflow turned into a transition system: one state per step, one edge per signal the step can end with,
and two final states, `end` (passed) and `failed` (ADR 0010, decisions 1 and 2). `build` has no side effects and
reads no file itself: `load` is the only way it reaches a child workflow's document.

A run is a sequence of events; an event is a set of names. A step that starts gives one event (its id, and
`#<tag>` for each of its tags - a state's `atoms`); a step that ends gives one event `{"<id>.<signal>"}`, on the
edge it leaves by. The environment is free: nothing here guesses which signal a step will end with.

Routing follows `Run._run_branches` and `_edges` in `mcp/steps/checks.py`, including `on_error`: a step's own
`next` entry for its signal, else the step that follows it in the same list, else `end` - except a `failed`
signal with `on_error` left at its default `stop` always goes to `failed`, whatever `next` says (that is what
makes `run_step` raise before `next` is ever consulted). A loop's inner steps are opened up once per round
(`Run.run_loop`); a child workflow's steps are opened up with their ids and event names prefixed by the step
that names it (`Run._run_branches` dispatches a `workflow` step exactly like any other: its `done`/`failed`
result goes through the same routing). The limit of 20 visits (`_run_branches`) is not modelled."""
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

END, FAILED = "end", "failed"
_DEFAULT_MAX = 3   # mirrors engine.MAX_ITER; kept local so this module reads no other part of the engine


@dataclass(frozen=True)
class Edge:
    target: str                               # a state id, END or FAILED
    events: tuple[frozenset[str], ...]        # what happens when this edge is taken, in order


@dataclass(frozen=True)
class State:
    id: str
    atoms: frozenset[str]                     # what happens when the state is entered; empty = nothing
    edges: tuple[Edge, ...]
    closed: bool = False                      # a child workflow that could not be opened up


@dataclass(frozen=True)
class Model:
    initial: str                              # a state id, or END for a workflow with no steps
    states: Mapping[str, State]


Loader = Callable[[str], Mapping[str, Any] | None]


def build(doc: Mapping[str, Any], load: Loader | None = None) -> Model:
    """The whole document's `steps`, opened up into one `Model`. `load(name)` returns the document of a saved
    workflow named `name`, or None when there is none; a child whose name is fixed and whose document `load`
    returns is opened up, everything else (a templated name, no `load`, `load` returning None, or a name
    already being opened on this path) stays one closed state."""
    return _build_steps(doc.get("steps") or [], load, ())


def _tags_of(st: Mapping[str, Any]) -> frozenset[str]:
    return frozenset(f"#{t}" for t in (st.get("tags") or []) if isinstance(t, str))


def _signals_of(st: Mapping[str, Any]) -> list[str]:
    """A step's own `signals`, in the order declared, with `done` and `failed` always added at the end if not
    already there (every step may end with one of these, declared or not - see `steps/shell.py`). A `decide` step ends
    with one of its `signals` or `failed`, never `done`."""
    declared = [w for w in (st.get("signals") or []) if isinstance(w, str)]
    return list(dict.fromkeys([*declared, *(() if "decide" in st else ("done",)), "failed"]))


def _resolve_target(st: Mapping[str, Any], sig: str, following: str | None) -> str:
    """Where a step's `sig` edge goes: `failed` with `on_error` at its default `stop` always goes to FAILED,
    whatever `next` says (that is what `run_step` does before `next` is ever read); otherwise the step's own
    `next` entry for `sig`, else `following` (the step after it in the same list), else END."""
    if sig == "failed" and st.get("on_error", "stop") == "stop":
        return FAILED
    nxt = st.get("next") or {}
    if sig in nxt:
        target = nxt[sig]
        return END if target == "end" else target
    return following if following is not None else END


def _prefix_name(name: str, event_prefix: str) -> str:
    """An event/atom name, prefixed for a step opened up inside `event_prefix` - a tag (`#outward`) stays as it is."""
    return name if name.startswith("#") else f"{event_prefix}/{name}"


def _plain_state(st: Mapping[str, Any], state_id: str, event_id: str, following: str | None, closed: bool = False) -> State:
    atoms = frozenset({event_id}) | _tags_of(st)
    edges = tuple(Edge(target=_resolve_target(st, sig, following), events=(frozenset({f"{event_id}.{sig}"}),))
                  for sig in _signals_of(st))
    return State(id=state_id, atoms=atoms, edges=edges, closed=closed)


def _build_step(st: Mapping[str, Any], state_id: str, event_id: str, following: str | None,
                 load: Loader | None, chain: tuple[str, ...]) -> dict[str, State]:
    """One step, opened up at `state_id` (a unique key, already prefixed when nested in a loop round or a
    child workflow), with its own atoms/events named `event_id` (the name a property uses). `following` is
    where its signals go when they have no `next` entry of their own and nothing special applies."""
    if "loop" in st:
        return _build_loop(st, state_id, event_id, following, load, chain)
    if "workflow" in st:
        return _build_workflow_step(st, state_id, event_id, following, load, chain)
    return {state_id: _plain_state(st, state_id, event_id, following)}


def _build_steps(steps: Sequence[Mapping[str, Any]], load: Loader | None, chain: tuple[str, ...]) -> Model:
    """A flat `steps` list - the top of a document, or a child workflow's own top - opened up on its own.
    Falling off its own end always means END from here; a caller that embeds this as a child remaps END/FAILED
    to wherever the workflow step that named it goes next."""
    dicts = [s for s in steps if isinstance(s, dict)]
    order = [s["id"] for s in dicts]
    states: dict[str, State] = {}
    for i, st in enumerate(dicts):
        following = order[i + 1] if i + 1 < len(order) else None
        states.update(_build_step(st, st["id"], st["id"], following, load, chain))
    return Model(initial=order[0] if order else END, states=states)


def _remap_edge(e: Edge, event_prefix: str, state_prefix: str, done_target: str, fail_target: str) -> Edge:
    """A child's edge, embedded under a workflow step: names in its events get the step's prefix, and an edge
    that reached the child's own END/FAILED now reaches the step's own `done`/`failed` edge instead, with the
    step's own end event added after the child's."""
    events = tuple(frozenset(_prefix_name(x, event_prefix) for x in ev) for ev in e.events)
    if e.target == END:
        return Edge(target=done_target, events=events + (frozenset({f"{event_prefix}.done"}),))
    if e.target == FAILED:
        return Edge(target=fail_target, events=events + (frozenset({f"{event_prefix}.failed"}),))
    return Edge(target=f"{state_prefix}/{e.target}", events=events)


def _build_workflow_step(st: Mapping[str, Any], state_id: str, event_id: str, following: str | None,
                          load: Loader | None, chain: tuple[str, ...]) -> dict[str, State]:
    name = st.get("workflow")
    done_t = _resolve_target(st, "done", following)
    fail_t = _resolve_target(st, "failed", following)
    child_doc = None
    if load is not None and isinstance(name, str) and "{{" not in name and name not in chain:
        child_doc = load(name)
    if child_doc is None:
        return {state_id: _plain_state(st, state_id, event_id, following, closed=True)}
    child = _build_steps(child_doc.get("steps") or [], load, chain + (name,))
    out: dict[str, State] = {}
    for cid, cstate in child.states.items():
        new_id = f"{state_id}/{cid}"
        out[new_id] = State(
            id=new_id,
            atoms=frozenset(_prefix_name(a, event_id) for a in cstate.atoms),
            edges=tuple(_remap_edge(e, event_id, state_id, done_t, fail_t) for e in cstate.edges),
            closed=cstate.closed,
        )
    if child.initial == END:
        entry_edge = Edge(target=done_t, events=(frozenset({f"{event_id}.done"}),))
    else:
        entry_edge = Edge(target=f"{state_id}/{child.initial}", events=())
    out[state_id] = State(id=state_id, atoms=frozenset({event_id}) | _tags_of(st), edges=(entry_edge,))
    return out


def _build_loop(st: Mapping[str, Any], state_id: str, event_id: str, following: str | None,
                 load: Loader | None, chain: tuple[str, ...]) -> dict[str, State]:
    inner = [s for s in (st.get("steps") or []) if isinstance(s, dict)]
    mx = st.get("max") if isinstance(st.get("max"), int) else _DEFAULT_MAX
    done_t = _resolve_target(st, "done", following)
    states: dict[str, State] = {}
    first_round_first_id = None
    for r in range(1, mx + 1):
        round_ids = [f"{state_id}/{s['id']}@{r}" for s in inner]
        if r == 1 and round_ids:
            first_round_first_id = round_ids[0]
        for j, s in enumerate(inner):
            sid_full = round_ids[j]
            if j + 1 < len(round_ids):
                states.update(_build_step(s, sid_full, s["id"], round_ids[j + 1], load, chain))
                continue
            decision_id = f"{state_id}@{r}/after"
            states.update(_build_step(s, sid_full, s["id"], decision_id, load, chain))
            edges = [Edge(target=done_t, events=(frozenset({f"{event_id}.done"}),))]
            if r < mx:
                edges.append(Edge(target=f"{state_id}/{inner[0]['id']}@{r + 1}", events=()))
            elif st.get("on_exhausted", "fail") == "continue":
                edges.append(Edge(target=done_t, events=(frozenset({f"{event_id}.done"}),)))
            else:
                edges.append(Edge(target=FAILED, events=()))
            states[decision_id] = State(id=decision_id, atoms=frozenset(), edges=tuple(edges))
    states[state_id] = State(id=state_id, atoms=frozenset({event_id}) | _tags_of(st),
                              edges=(Edge(target=first_round_first_id, events=()),))
    return states
