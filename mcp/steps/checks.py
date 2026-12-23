"""Save-time checks for a workflow's `signals:` and `next:` (branches and arrows): a workflow that uses them
wrongly is refused before it runs, with a message naming the step and the rule it broke. See the "Branches"
part of skills/delegate-workflows/SKILL.md for the YAML these checks are about.

Each rule below is one small function over a workflow's *top-level* steps (a loop's inner steps are only
looked at by the one rule that is about them); `find_problems` runs the rules in order and joins what they
return. No side effects: nothing here changes the steps it is given."""
from typing import Any, Mapping, Sequence

DEFAULT_SIGNALS = ("done", "failed")   # every step may end with one of these, declared or not (shell.py)


def _dicts(steps: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """`steps`, with anything that is not itself a mapping left out (already reported elsewhere)."""
    return [st for st in steps if isinstance(st, dict)]


def _signal_words(st: Mapping[str, Any]) -> list[str]:
    sig = st.get("signals")
    return [w for w in sig if isinstance(w, str)] if isinstance(sig, list) else []


def _bad_signal_lists(steps: Sequence[Mapping[str, Any]]) -> list[str]:
    """`signals` is a list of non-empty words with no repeats."""
    errs = []
    for st in _dicts(steps):
        if "signals" not in st: continue
        sid, sig = st.get("id"), st.get("signals")
        if not isinstance(sig, list) or not sig or not all(isinstance(w, str) and w.strip() for w in sig):
            errs.append(f"step '{sid}': `signals` must be a list of non-empty words"); continue
        seen = set()
        for w in sig:
            if w in seen: errs.append(f"step '{sid}': `signals` repeats '{w}'")
            seen.add(w)
    return errs


def _bad_next_keys(steps: Sequence[Mapping[str, Any]]) -> list[str]:
    """Every key of `next` is one of the step's own signals (or `done` or `failed`)."""
    errs = []
    for st in _dicts(steps):
        nxt = st.get("next")
        if not isinstance(nxt, dict): continue
        sid = st.get("id")
        allowed = set(DEFAULT_SIGNALS) | set(_signal_words(st))
        for k in nxt:
            if k not in allowed:
                errs.append(f"step '{sid}': `next` key '{k}' is not one of this step's signals")
    return errs


def _bad_next_targets(steps: Sequence[Mapping[str, Any]]) -> list[str]:
    """Every target of `next` is the id of a top-level step, or `end`."""
    dicts = _dicts(steps)
    ids = {st.get("id") for st in dicts}
    errs = []
    for st in dicts:
        nxt = st.get("next")
        if not isinstance(nxt, dict): continue
        sid = st.get("id")
        for target in nxt.values():
            if target != "end" and target not in ids:
                errs.append(f"step '{sid}': `next` target '{target}' is not a step")
    return errs


def _next_inside_loop(steps: Sequence[Mapping[str, Any]]) -> list[str]:
    """`next` is not used on a step inside a loop."""
    errs = []
    for st in _dicts(steps):
        if "loop" not in st: continue
        for inner in _dicts(st.get("steps") or []):
            if "next" in inner:
                errs.append(f"step '{inner.get('id')}': `next` cannot be used on a step inside a loop")
    return errs


def _missing_next_entries(steps: Sequence[Mapping[str, Any]]) -> list[str]:
    """A step that declares `signals` and routes with `next` needs a `next` entry for every one of its signals -
    a signal with no entry would otherwise silently fall through to whichever step happens to sit next in the
    file. A step with `signals` but no `next` at all uses none of them for routing, so nothing to check here."""
    errs = []
    for st in _dicts(steps):
        nxt = st.get("next")
        if not isinstance(nxt, dict): continue
        sid = st.get("id")
        for w in _signal_words(st):
            if w not in nxt:
                errs.append(f"step '{sid}': `next` has no entry for signal '{w}'")
    return errs


def _edges(steps: Sequence[Mapping[str, Any]]) -> dict[str, tuple[set[str], bool]]:
    """{step id: (the top-level step ids it may jump to, whether it may end the run there)}: for each of a
    step's possible signals (its own `signals`, plus `done` and `failed`, always possible - see shell.py),
    follow its `next` entry when it has one (`end` counts as ending the run, an unknown target is left out, that
    is `_bad_next_targets`'s problem to report), or fall through to the step that follows it in the list, the
    same routing `Run._run_branches` follows at runtime. The last step falling through ends the run. Except
    `failed` with `on_error` at its default `stop`: `Run.run_step` fails the run before `next` is read, so it
    goes nowhere and does not end the run either (the model's `failed` final state, `verify/model.py`)."""
    dicts = _dicts(steps)
    order = [st.get("id") for st in dicts]
    by_id = {st.get("id"): st for st in dicts}
    out: dict[str, tuple[set[str], bool]] = {}
    for i, sid in enumerate(order):
        st = by_id[sid]
        nxt = st.get("next") if isinstance(st.get("next"), dict) else {}
        signals = ({"failed"} if "decide" in st else set(DEFAULT_SIGNALS)) | set(_signal_words(st))   # a decide step never ends `done`
        targets: set[str] = set()
        ends = False
        for sig in signals:
            if sig == "failed" and st.get("on_error", "stop") == "stop": continue
            if sig in nxt:
                target = nxt[sig]
                if target == "end": ends = True
                elif target in by_id: targets.add(target)
            elif i + 1 < len(order): targets.add(order[i + 1])
            else: ends = True
        out[sid] = (targets, ends)
    return out


def _unreachable(steps: Sequence[Mapping[str, Any]]) -> list[str]:
    """Every top-level step can be reached from the first one."""
    dicts = _dicts(steps)
    if not dicts: return []
    edges = _edges(dicts)
    seen, stack = {dicts[0].get("id")}, [dicts[0].get("id")]
    while stack:
        cur = stack.pop()
        for nxt in edges[cur][0]:
            if nxt not in seen: seen.add(nxt); stack.append(nxt)
    return [f"step '{st.get('id')}': cannot be reached from the first step" for st in dicts if st.get("id") not in seen]


def _dead_ends(steps: Sequence[Mapping[str, Any]]) -> list[str]:
    """From every top-level step some path reaches the end (the target `end`, or the last step going on)."""
    dicts = _dicts(steps)
    edges = _edges(dicts)
    can_end = {sid for sid, (_, ends) in edges.items() if ends}
    reverse: dict[str, set[str]] = {}
    for sid, (targets, _) in edges.items():
        for t in targets: reverse.setdefault(t, set()).add(sid)
    frontier = set(can_end)
    while frontier:
        grown = set()
        for sid in frontier:
            for pred in reverse.get(sid, ()):
                if pred not in can_end: can_end.add(pred); grown.add(pred)
        frontier = grown
    return [f"step '{st.get('id')}': no path from it reaches the end" for st in dicts if st.get("id") not in can_end]


_RULES = (_bad_signal_lists, _bad_next_keys, _bad_next_targets, _next_inside_loop, _missing_next_entries,
          _unreachable, _dead_ends)


def find_problems(steps: Sequence[Mapping[str, Any]]) -> list[str]:
    """Every problem in how `steps` (a workflow's top-level steps) uses `signals:` and `next:`, one message per
    problem, each naming the step it is about. No side effects; an empty list means none of it is misused. A
    workflow that uses neither key at all always gets an empty list back."""
    errs: list[str] = []
    for rule in _RULES: errs.extend(rule(steps))
    return errs
