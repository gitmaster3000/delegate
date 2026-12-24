#!/usr/bin/env python3
"""A wave: its files read into one plan, the fixed prefix every brief and coordinator message starts with, the
dependency helpers the runner uses, and the coordinator's answers.

Everything here is a pure function of the files on disk: `load` twice over the same files gives the same dict, so
the prefix of two loads is byte-identical and the agents' prompt cache is worth something. Nothing here starts a
run, merges a branch or writes a file: the `Runner` (task 3) and `main` (task 6) do that.
"""
import json, os, re, signal, subprocess, time

import yaml

import engine
import engines

WAVE_RE = re.compile(r"[A-Za-z0-9_-]+")
TASK_ID_RE = re.compile(r"[A-Za-z0-9_-]+")
LINE_RANGE = re.compile(r":\d+(-\d+)?$")   # `a.py:10-20` names the same file as `a.py`

WAVE_KEYS = {"goal", "plan", "done_when", "budget", "parallel", "setup", "coordinator", "roles", "tasks"}
PROJECT_KEYS = {"goal", "roles"}
BUDGET_KEYS = {"minutes", "tokens", "usd", "quota_pct"}
ROLE_KEYS = {"workflow", "vars", "brief_var", "capabilities", "skills"}
COORDINATOR_KEYS = {"agent", "model", "engine"}
TASK_KEYS = {"id", "title", "role", "brief", "files", "verify", "depends_on"}

DEFAULT_MINUTES, MAX_MINUTES = 120, 480
DEFAULT_PARALLEL, MIN_PARALLEL, MAX_PARALLEL = 3, 1, 8
DEFAULT_COORDINATOR = {"agent": "coordinator", "model": "sonnet"}

DECISION_ACTIONS = ("restart", "redo", "accept", "drop", "architect")
CASES = ("failed", "not approved", "conflict", "verify", "no changes")
JSON_BLOCK = re.compile(r"```json\s*\n(.*?)```", re.S)

MAX_DECISIONS = 2   # a task gets at most two coordinator decisions; a third case fails it without asking

CASE_SENTENCE = {
    "failed": "the task's run failed",
    "not approved": "the reviewer never approved the work",
    "conflict": "merging the task's branch into the wave branch conflicted",
    "verify": "the task's checks failed on the wave branch, and the merge was undone",
    "no changes": "the task's branch held nothing to merge",
}

ANSWERS = """Answer with one or two sentences and one json block, nothing else, exactly one of:
{"action": "restart", "step": "<a step id above>", "note": "what to change", "why": "one sentence"}
{"action": "redo", "why": "one sentence", "note": "what to do differently this time"}
{"action": "accept", "why": "one sentence"}
{"action": "drop", "why": "one sentence"}
{"action": "architect", "question": "what the architect must decide", "why": "one sentence"}
`restart` and `redo` may also carry "agent", "model" and "engine" ("opencode", "claude-code", which only runs Claude models, or "codex", which only runs OpenAI models and has full access). Use `restart` only when the run failed or was never
approved, and `accept` only when the reviewer never approved."""

RULES = """Rules for this task:
- Finish the work in this turn. Never end your turn while a command you started is still running.
- Touch only the files this task names; change nothing else.
- Do not commit. Leave the change in your worktree."""


class WaveError(Exception):
    """Every problem one check found, at once. `errors` is the list; the message joins it with `; `."""

    def __init__(self, errors):
        self.errors = errors if isinstance(errors, list) else [errors]
        super().__init__("; ".join(self.errors))


def _number(v):
    """A number, and a bool is not one (`True` is not a budget)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _unknown(mapping, allowed, where, errs):
    for k in sorted(mapping):
        if k not in allowed:
            errs.append(f"{where}: unknown key `{k}`")


def _read_yaml(path, errs, where):
    """One file as a mapping, or None with a problem added to `errs`."""
    try:
        text = open(path).read()
    except OSError as e:
        errs.append(f"{where} cannot be read: {e}")
        return None
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        errs.append(f"{where} is not valid YAML: {e}")
        return None
    if doc is None:
        return {}
    if not isinstance(doc, dict):
        errs.append(f"{where} must be a YAML mapping")
        return None
    return doc


def load(origin, wave):
    """Read `.delegate/project.yaml`, `.delegate/waves/<wave>.yaml` and `.delegate/memory.md` from `origin` (as they
    are on disk, committed or not), fill in the defaults and check everything. Returns the plan dict:

    {wave, origin, project_goal, goal, plan, done_when, budget, parallel, setup, coordinator, roles, tasks, memory}.
    Roles carry `skills_text` (the text of every file in `skills`, joined) and `brief_var`. Raises one WaveError
    listing every problem."""
    if not isinstance(wave, str) or not WAVE_RE.fullmatch(wave):
        raise WaveError([f"'{wave}' is not a wave name (letters, digits, _ and - only)"])
    errs = []
    rel = f".delegate/waves/{wave}.yaml"
    pfile = os.path.join(origin, ".delegate", "project.yaml")
    project = _read_yaml(pfile, errs, ".delegate/project.yaml") if os.path.isfile(pfile) else {}
    wfile = os.path.join(origin, ".delegate", "waves", wave + ".yaml")
    if not os.path.isfile(wfile):
        raise WaveError([f"{rel}: no such wave file"])
    raw = _read_yaml(wfile, errs, rel)
    if raw is None:
        raise WaveError(errs)
    _unknown(project, PROJECT_KEYS, ".delegate/project.yaml", errs)
    _unknown(raw, WAVE_KEYS, rel, errs)

    w = {"wave": wave, "origin": origin}
    pgoal = project.get("goal")
    if pgoal is not None and not isinstance(pgoal, str):
        errs.append(".delegate/project.yaml: `goal` must be a string")
        pgoal = ""
    w["project_goal"] = pgoal or ""
    goal = raw.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        errs.append(f"{rel}: needs a `goal` (one line: what this wave must achieve)")
        goal = ""
    w["goal"] = goal
    plan = raw.get("plan")
    if plan is not None and not isinstance(plan, str):
        errs.append(f"{rel}: `plan` must be the path of the document the briefs point into")
        plan = ""
    w["plan"] = plan or ""
    setup = raw.get("setup")
    if setup is not None and not isinstance(setup, str):
        errs.append(f"{rel}: `setup` must be one shell command, run in every fresh worktree")
        setup = ""
    w["setup"] = setup or ""

    dw = raw.get("done_when")
    if dw is None:
        errs.append(f"{rel}: needs a `done_when` (the checks of the whole wave; an empty list is fine)")
        dw = []
    elif not isinstance(dw, list) or any(not isinstance(c, str) or not c.strip() for c in dw):
        errs.append(f"{rel}: `done_when` must be a list of command strings")
        dw = []
    w["done_when"] = list(dw)

    parallel = raw.get("parallel", DEFAULT_PARALLEL)
    if not isinstance(parallel, int) or isinstance(parallel, bool) or not MIN_PARALLEL <= parallel <= MAX_PARALLEL:
        errs.append(f"{rel}: `parallel` must be a number from {MIN_PARALLEL} to {MAX_PARALLEL}")
        parallel = DEFAULT_PARALLEL
    w["parallel"] = parallel

    budget = {"minutes": DEFAULT_MINUTES}
    given = raw.get("budget")
    if given is not None:
        if not isinstance(given, dict):
            errs.append(f"{rel}: `budget` must be a mapping of minutes, tokens, usd, quota_pct")
        else:
            _unknown(given, BUDGET_KEYS, f"{rel}: budget", errs)
            for k, v in given.items():
                if not _number(v) or v < 0:
                    errs.append(f"{rel}: budget `{k}` must be a number, 0 or more")
                    continue
                budget[k] = v
            m = given.get("minutes")
            if _number(m) and not 0 < m <= MAX_MINUTES:
                errs.append(f"{rel}: budget `minutes` must be more than 0 and at most {MAX_MINUTES}")
                budget["minutes"] = DEFAULT_MINUTES
    w["budget"] = budget

    co = dict(DEFAULT_COORDINATOR)
    given = raw.get("coordinator")
    if given is not None:
        if not isinstance(given, dict):
            errs.append(f"{rel}: `coordinator` must be a mapping of agent and model")
        else:
            _unknown(given, COORDINATOR_KEYS, f"{rel}: coordinator", errs)
            if "agent" in given:
                co["agent"] = given["agent"]
            if "model" in given:
                co["model"] = given["model"]
            if given.get("engine"):
                co["engine"] = given["engine"]
    agents = engine.load_agents()
    if not isinstance(co["agent"], str) or co["agent"] not in agents:
        errs.append(f"{rel}: unknown coordinator agent '{co['agent']}' (agents: {', '.join(sorted(agents)) or 'none'})")
        co["agent"] = DEFAULT_COORDINATOR["agent"]
    if not isinstance(co["model"], str) or not co["model"].strip():
        errs.append(f"{rel}: coordinator `model` must be a model name")
        co["model"] = DEFAULT_COORDINATOR["model"]
    why = engines.refusal(co.get("engine"), co["model"])
    if why:
        errs.append(f"{rel}: coordinator: {why}")
        co.pop("engine", None)
    w["coordinator"] = {"agent": co["agent"], "model": co["model"], **({"engine": co["engine"]} if co.get("engine") else {})}

    w["roles"] = _roles(origin, project.get("roles"), raw.get("roles"), rel, errs)
    w["tasks"] = _tasks(raw.get("tasks"), w["roles"], rel, errs)

    mfile = os.path.join(origin, ".delegate", "memory.md")
    w["memory"] = ""
    if os.path.isfile(mfile):
        try:
            w["memory"] = open(mfile).read()
        except OSError as e:
            errs.append(f".delegate/memory.md cannot be read: {e}")
    if errs:
        raise WaveError(errs)
    return w


def _roles(origin, project_roles, wave_roles, rel, errs):
    """The roles: project.yaml's, each wave role merged over its same-named project role, every one checked against
    the workflow it names. Returns {name: role} with `skills_text` and `brief_var` filled in."""
    merged = {}
    for where, given in ((".delegate/project.yaml: roles", project_roles), (f"{rel}: roles", wave_roles)):
        if given is None:
            continue
        if not isinstance(given, dict):
            errs.append(f"{where} must be a mapping of name -> role")
            continue
        for name, r in given.items():
            if not isinstance(r, dict):
                errs.append(f"{where}: role '{name}' must be a mapping")
                continue
            merged[name] = {**(merged.get(name) or {}), **r}

    out = {}
    for name in sorted(merged):
        r = merged[name]
        where = f"role '{name}'"
        _unknown(r, ROLE_KEYS, where, errs)
        role = {"workflow": "", "vars": {}, "brief_var": "brief", "capabilities": {}, "skills": [], "skills_text": ""}
        wf = r.get("workflow")
        if not isinstance(wf, str) or not wf.strip() or not WAVE_RE.fullmatch(wf):
            errs.append(f"{where}: needs a `workflow` (the name of a saved workflow)")
            out[name] = role
            continue
        role["workflow"] = wf
        path = engine.named_path(wf)
        if path is None:
            errs.append(f"{where}: no workflow named '{wf}' (see workflow_list)")
            out[name] = role
            continue
        try:
            doc = engine.validate(engine.parse(open(path).read()))
        except (engine.WorkflowError, OSError) as e:
            errs.extend(f"{where}: workflow '{wf}': {m}" for m in getattr(e, "errors", [str(e)]))
            out[name] = role
            continue
        declared = doc.get("vars") or {}
        given = r.get("vars")
        if given is None:
            given = {}
        if not isinstance(given, dict):
            errs.append(f"{where}: `vars` must be a mapping of the workflow's own vars")
            given = {}
        else:
            for k in sorted(given):
                if k not in declared:
                    errs.append(f"{where}: workflow '{wf}' does not declare var '{k}' "
                                f"(declared: {', '.join(declared) or 'none'})")
        role["vars"] = dict(given)
        bv = r.get("brief_var", "brief")
        if not isinstance(bv, str) or bv not in declared:
            errs.append(f"{where}: workflow '{wf}' does not declare brief_var '{bv}'")
            bv = "brief" if "brief" in declared else (next(iter(declared), "brief"))
        role["brief_var"] = bv
        caps = r.get("capabilities")
        if caps is None:
            caps = {}
        if not isinstance(caps, dict):
            errs.append(f"{where}: `capabilities` must be a mapping of name -> enabled/disabled")
            caps = {}
        else:
            for k, v in caps.items():
                if v not in ("enabled", "disabled", True, False):
                    errs.append(f"{where}: `capabilities.{k}` must be enabled or disabled")
        role["capabilities"] = dict(caps)
        sk = r.get("skills")
        if sk is None:
            sk = []
        if not isinstance(sk, list) or any(not isinstance(p, str) or not p.strip() for p in sk):
            errs.append(f"{where}: `skills` must be a list of markdown paths, relative to the origin")
            sk = []
        texts = []
        for p in sk:
            try:
                texts.append(open(os.path.join(origin, p)).read())
            except OSError as e:
                errs.append(f"{where}: skill '{p}' cannot be read: {e}")
        role["skills"] = list(sk)
        role["skills_text"] = "\n\n".join(texts)
        out[name] = role
    return out


def _tasks(given, roles, rel, errs):
    """The tasks, checked, in file order. Returns [{id, title, role, brief, files, verify, depends_on}]."""
    if not isinstance(given, list) or not given:
        errs.append(f"{rel}: needs `tasks` (at least one)")
        return []
    out, seen = [], {}
    for n, t in enumerate(given, 1):
        where = f"task {n}"
        if not isinstance(t, dict):
            errs.append(f"{where}: must be a mapping")
            continue
        tid = t.get("id")
        if not isinstance(tid, str) or not TASK_ID_RE.fullmatch(tid):
            errs.append(f"{where}: `id` is required (letters, digits, _ and -)")
            continue
        where = f"task '{tid}'"
        if tid in seen:
            errs.append(f"{where}: id used twice")
            continue
        seen[tid] = t
        _unknown(t, TASK_KEYS, where, errs)
        role = t.get("role")
        if not isinstance(role, str) or role not in roles:
            errs.append(f"{where}: unknown role '{role}' (roles: {', '.join(sorted(roles)) or 'none'})")
            role = ""
        brief = t.get("brief")
        if not isinstance(brief, str) or not brief.strip():
            errs.append(f"{where}: needs a `brief` (the work order, in full)")
            brief = ""
        files = t.get("files")
        if not isinstance(files, list) or not files or any(not isinstance(f, str) or not f.strip() for f in files):
            errs.append(f"{where}: needs `files` (the paths this task touches)")
            files = []
        verify = t.get("verify")
        if not isinstance(verify, list) or not verify or any(not isinstance(v, str) or not v.strip() for v in verify):
            errs.append(f"{where}: needs `verify` (the commands that prove it)")
            verify = []
        deps = t.get("depends_on")
        if deps is None:
            deps = []
        if not isinstance(deps, list) or any(not isinstance(d, str) for d in deps):
            errs.append(f"{where}: `depends_on` must be a list of task ids")
            deps = []
        title = t.get("title") if isinstance(t.get("title"), str) and t["title"].strip() else tid
        out.append({"id": tid, "title": title, "role": role, "brief": brief, "files": list(files),
                    "verify": list(verify), "depends_on": list(deps)})

    ids = [t["id"] for t in out]
    deps = {t["id"]: [d for d in t["depends_on"] if d in ids] for t in out}
    for t in out:
        for d in t["depends_on"]:
            if d not in ids:
                errs.append(f"task '{t['id']}': depends_on '{d}' is not a task")
    reach = {i: _reach(i, deps) for i in deps}
    for i in ids:
        if i in reach[i]:
            errs.append(f"task '{i}': depends_on makes a circle")
    for n, a in enumerate(out):
        for b in out[n + 1:]:
            if a["id"] in reach[b["id"]] or b["id"] in reach[a["id"]]:
                continue
            shared = sorted({_bare(f) for f in a["files"]} & {_bare(f) for f in b["files"]})
            for f in shared:
                errs.append(f"task '{a['id']}' and task '{b['id']}' both list '{f}' "
                            "and neither depends on the other")
    return out


def _reach(start, deps):
    """Every task reachable from `start` by following depends_on."""
    seen, stack = set(), list(deps.get(start, []))
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(deps.get(n, []))
    return seen


def _bare(path):
    """A listed path without its `:lines` part (`a.py:10-20` -> `a.py`)."""
    return LINE_RANGE.sub("", path.strip())


def prefix(w):
    """The fixed block every brief and every coordinator message starts with, in this order: the project goal, the
    wave goal, `done_when`, the rules, the roles, the memory. Nothing that changes during a wave is in it, so two
    loads of the same files give the same text."""
    out = []
    if w.get("project_goal"):
        out.append(f"Project goal: {w['project_goal']}")
    out.append(f"Wave goal: {w['goal']}")
    checks = w.get("done_when") or []
    out.append("Done when the whole wave ends: " + ("; ".join(checks) if checks else "no checks were given"))
    out.append(RULES)
    out.append("Roles:")
    roles = w.get("roles") or {}
    for name in sorted(roles):
        out.append(f"- {name}: runs the `{roles[name]['workflow']}` workflow")
    if not roles:
        out.append("- none")
    out.append("What earlier waves learned (project memory):")
    out.append(w.get("memory") or "(nothing yet)")
    return "\n".join(out) + "\n"


def _state(ledger, tid):
    """A task's state: what the ledger says, or `waiting` when it has no entry yet."""
    entry = (ledger or {}).get(tid)
    state = entry.get("state") if isinstance(entry, dict) else None
    return state if isinstance(state, str) and state else "waiting"


def ready(tasks, ledger):
    """The ids, in file order, that may start: state `waiting` and every dependency `merged`."""
    return [t["id"] for t in tasks
            if _state(ledger, t["id"]) == "waiting"
            and all(_state(ledger, d) == "merged" for d in t.get("depends_on") or [])]


def blocked(tasks, ledger):
    """The `waiting` ids that will never start: a dependency is `failed`, `dropped` or `not started (…)`."""
    def dead(d):
        s = _state(ledger, d)
        return s in ("failed", "dropped") or s.startswith("not started")

    return [t["id"] for t in tasks
            if _state(ledger, t["id"]) == "waiting"
            and any(dead(d) for d in t.get("depends_on") or [])]


def parse_decision(reply):
    """The coordinator's answer: the last fenced `json` block of `reply`, an object with `action` one of
    restart/redo/accept/drop/architect and a `why`. `restart` also needs `step`; `architect` needs `question`.
    Raises WaveError saying what is wrong with it."""
    blocks = JSON_BLOCK.findall(reply or "")
    if not blocks:
        raise WaveError(["the coordinator's reply has no json block (one ```json … ``` block is required)"])
    try:
        d = json.loads(blocks[-1])
    except ValueError as e:
        raise WaveError([f"the coordinator's json block does not parse: {e}"])
    if not isinstance(d, dict):
        raise WaveError(["the coordinator's json block must be an object"])
    if d.get("action") not in DECISION_ACTIONS:
        raise WaveError([f"`action` must be one of {', '.join(DECISION_ACTIONS)} (found {d.get('action')!r})"])
    if not isinstance(d.get("why"), str) or not d["why"].strip():
        raise WaveError(["`why` is required (one sentence saying why this answer)"])
    if d["action"] == "restart" and (not isinstance(d.get("step"), str) or not d["step"].strip()):
        raise WaveError(["`restart` needs the `step` to restart"])
    if d["action"] == "architect" and (not isinstance(d.get("question"), str) or not d["question"].strip()):
        raise WaveError(["`architect` needs a `question` for the architect"])
    return d


def check_decision(d, what, steps):
    """The reason this parsed decision cannot be applied to a task in this case, or None. `what` is why the task is
    in front of the coordinator: failed, not approved, conflict, verify or no changes. `steps` is the run's step ids
    at any depth."""
    action = (d or {}).get("action")
    if action not in DECISION_ACTIONS:
        return f"unknown action {action!r}"
    if action == "restart":
        if what not in ("failed", "not approved"):
            return f"restart is only for a run that failed or was never approved, not for '{what}'"
        if d.get("step") not in list(steps or []):
            return f"'{d.get('step')}' is not a step of the run (steps: {', '.join(steps or []) or 'none'})"
    if action == "accept" and what != "not approved":
        return f"accept is only for work the reviewer never approved, not for '{what}'"
    return None


def _minutes(st):
    """How long a finished run took, in minutes (0 when it never got both marks)."""
    started, ended = st.get("started"), st.get("ended")
    if not isinstance(started, (int, float)) or not isinstance(ended, (int, float)):
        return 0.0
    return round(max(ended - started, 0.0) / 60.0, 3)


class Runner:
    """Carries one wave out: starts the ready tasks of a plan (task 2) in their own worktrees, merges passed work into
    the wave worktree and checks it there, keeps the ledger and writes the report. It makes no plan and no design.

    `workdir` is the wave worktree on branch `wave/<wave>`; `run_id` is the wave run (the tasks are its children);
    `ask` is how the coordinator is reached (task 4): it is given a message and returns the coordinator's reply — with
    no `ask`, a task that did not end merged fails with the reason; `coordinator_run_id` is the coordinator's own run,
    when there is one, so its spend counts against the budget too (task 5). `run()` returns the step output: the
    verdict line, then the report (and, when the coordinator sent a question up, the question on the second line, or
    the limit that was passed when the budget stopped the wave)."""

    check_timeout = 300   # seconds a task check or a done_when command may take; a timeout is a failed check
    warn_at = 0.8         # a limit this far spent gets one warning line, and the coordinator is told (task 5)

    def __init__(self, origin, wave, workdir, run_id, ask=None):
        self.origin = origin
        self.wave = wave
        self.workdir = workdir
        self.run_id = run_id
        self.ask = ask            # the coordinator (task 4): message -> its reply; None: no coordinator to ask
        self.plan = None
        self.ledger = {}          # task id -> its record (the ledger)
        self.running = {}         # task id -> the run id still going
        self.checks = []          # the done_when results
        self.verdict = None
        self.architect = None    # the question a coordinator sent up: nothing new starts, the wave ends NEEDS ARCHITECT
        # -- the budget (task 5): what this run alone spent, the limits, and what crossing one does
        self.started = time.time()       # `minutes` is counted from here, since this wave run started
        self.task_runs = []              # every task run this run started: what `spent` reads, live
        self.coordinator_run_id = None   # the coordinator's run, when there is one (tasks 5 and 6)
        self.warnings = []               # one warning line per limit past 80%, written once
        self.warned = set()
        self.stopped = None              # `WAVE: STOPPED (budget|time)` once a hard limit was passed
        self.stopped_detail = ""         # the limit and by how much it was passed: the output's second line
        self.previous = {}               # what earlier runs of this wave spent: shown in the report, never counted
        self._stopping = False
        self._old_term = None

    # -- the files of a wave: the ledger after every change, the report at the end

    def _wave_dir(self):
        d = os.path.join(self.origin, ".delegate", "waves")
        os.makedirs(d, exist_ok=True)
        return d

    def _save(self):
        path = os.path.join(self._wave_dir(), self.wave + ".ledger.json")
        with open(path, "w") as f:
            json.dump({"wave": self.wave, "verdict": self.verdict, "tasks": self.ledger}, f, indent=1)

    def _write_report(self, report):
        with open(os.path.join(self._wave_dir(), self.wave + ".md"), "w") as f:
            f.write(report)

    # -- running the wave

    def run(self):
        try:
            self.plan = load(self.origin, self.wave)
        except WaveError as e:
            return f"WAVE: FAILED ({e.errors[0]})\n"
        previous = self._previous()
        self._init_ledger(previous)
        if self.plan.get("setup") and not self._setup():
            return "WAVE: FAILED (setup)\n"
        self._old_term = self._install_term()
        try:
            override = self._loop()
        finally:
            if self._old_term is not None:
                signal.signal(signal.SIGTERM, self._old_term)
        self.verdict = override or self._verdict()
        self._save()
        report = self._report()
        self._write_report(report)
        head = self.verdict + "\n"
        if self.architect:
            head += self.architect.strip() + "\n"
        elif self.stopped_detail:
            head += self.stopped_detail + "\n"
        if self.warnings:
            head += "\n".join(self.warnings) + "\n"
        return head + report

    def _previous(self):
        """The ledger of an earlier run of this wave, if there is one (task 5): its `merged` tasks stay merged and are
        not run again, and what it spent is kept in `self.previous` for the report — never counted against this run."""
        try:
            doc = json.load(open(os.path.join(self._wave_dir(), self.wave + ".ledger.json")))
        except (OSError, ValueError):
            return {}
        tasks = doc.get("tasks") if isinstance(doc, dict) else None
        if not isinstance(tasks, dict) or not tasks:
            return {}
        tot = {"tokens": 0, "usd": 0.0, "minutes": 0.0, "quota_pct": 0.0}
        for e in tasks.values():
            if not isinstance(e, dict):
                continue
            tot["tokens"] += int(e.get("tokens") or 0)
            tot["usd"] = round(tot["usd"] + float(e.get("usd") or 0.0), 6)
            tot["minutes"] = round(tot["minutes"] + float(e.get("minutes") or 0.0), 3)
            tot["quota_pct"] = round(tot["quota_pct"] + float(e.get("quota_pct") or 0.0), 3)
        self.previous = tot
        return tasks

    def _install_term(self):
        """Catch SIGTERM so the task runs are stopped before this process ends. Returns the previous handler."""
        try:
            old = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, self._on_term)
            return old
        except (ValueError, OSError):     # not the main thread: nothing to catch, the waves still end on their own
            return None

    def _on_term(self, *_):
        self._stopping = True

    def _init_ledger(self, previous=None):
        """The ledger of this run: a task an earlier run merged stays merged (and is not run again), every other task
        is `waiting` again with its decisions counted from zero. Tasks added to the wave file since are picked up; an
        id the file no longer has is left out (task 5)."""
        previous = previous or {}
        for t in self.plan["tasks"]:
            old = previous.get(t["id"])
            if isinstance(old, dict) and old.get("state") == "merged":
                self.ledger[t["id"]] = {"title": t["title"], "role": t["role"], "state": "merged",
                                        "run_id": old.get("run_id"), "runs": old.get("runs", 0),
                                        "decisions": old.get("decisions") or [], "tokens": old.get("tokens", 0),
                                        "usd": old.get("usd", 0.0), "minutes": old.get("minutes", 0.0),
                                        "quota_pct": old.get("quota_pct", 0.0), "why": old.get("why") or "",
                                        "carried": True}
            else:
                self.ledger[t["id"]] = {"title": t["title"], "role": t["role"], "state": "waiting", "run_id": None,
                                        "runs": 0, "decisions": [], "tokens": 0, "usd": 0.0, "minutes": 0.0, "why": ""}
        self._save()

    def _setup(self):
        try:
            r = subprocess.run(self.plan["setup"], shell=True, cwd=self.workdir, capture_output=True, text=True)
        except OSError:
            return False
        return r.returncode == 0

    def _loop(self):
        tasks, parallel = self.plan["tasks"], self.plan.get("parallel") or 3
        while True:
            if self._stopping:
                self._stop_all()
                return "WAVE: FAILED (stopped)"
            if self.stopped:            # a hard limit was passed: nothing else runs (task 5)
                return self.stopped
            if self.architect is None:  # a question sent up: nothing new starts, the running tasks are left to end
                self._drop_blocked()
            hit = self._budget_hit()    # checked at every look, before every start and every question (task 5)
            if hit and (self.running or ready(tasks, self.ledger)):
                return self._stop_budget(hit)
            if self.architect is None and self._start_ready(parallel):
                continue
            if self.running:
                time.sleep(engine.CHILD_POLL)
                self._collect()
                continue
            if self.architect is not None:
                self._finish_architect()
            self._done_when()
            return None

    def _drop_blocked(self):
        for tid in blocked(self.plan["tasks"], self.ledger):
            dep = self._dead_dep(tid)
            self._set(tid, "dropped", f"waited for '{dep}'")

    def _dead_dep(self, tid):
        task = self._task(tid)
        for d in task.get("depends_on") or []:
            s = self.ledger.get(d, {}).get("state", "waiting")
            if s in ("failed", "dropped") or s.startswith("not started"):
                return d
        return (task.get("depends_on") or [""])[0]

    def _start_ready(self, parallel):
        """Start the first ready task, one per call — so the budget is checked (in `_loop`) before every start. False
        when no slot is free or nothing is ready."""
        if len(self.running) >= parallel:
            return False
        ids = ready(self.plan["tasks"], self.ledger)
        if not ids:
            return False
        self._start(ids[0])
        return True

    def _start(self, tid):
        task = self._task(tid)
        role = self.plan["roles"].get(task["role"]) or {}
        entry = self.ledger[tid]
        vars_ = dict(role.get("vars") or {})
        vars_[role.get("brief_var") or "brief"] = self._brief(task, entry.get("note") or "")
        if _declares(role.get("workflow"), "verify"):
            vars_["verify"] = "\n".join(task["verify"])
        entry["note"] = ""
        r = engine.start_run(role.get("workflow"), vars_, self.workdir,
                             capabilities=role.get("capabilities") or None,
                             title=f"wave {self.wave}: {task['title']}",
                             parent={"run_id": self.run_id, "step": tid, "depth": 1,
                                     "origin": self.origin, "own_worktree": True})
        if not r.get("started"):
            self._not_merged(tid, "failed", "; ".join(r.get("errors") or ["could not start the task's workflow"]))
            return
        entry["run_id"] = r["run_id"]
        entry["runs"] = entry.get("runs", 0) + 1
        self._note_run(r["run_id"])
        self._set(tid, "running", "")
        self.running[tid] = r["run_id"]

    def _collect(self):
        for tid, rid in list(self.running.items()):
            st = engine.run_state(rid)
            if st.get("status") in ("starting", "running"):
                continue
            del self.running[tid]
            self._ended(tid, rid, st)

    def _ended(self, tid, rid, st):
        self._record_run(tid, st)
        if st.get("status") != "passed":
            what = "not approved" if "no match" in (st.get("error") or "") else "failed"
            self._not_merged(tid, what, st.get("error") or st.get("output") or "")
            return
        self._merge(tid, rid, st)

    def _merge(self, tid, rid, st):
        branch = st.get("branch") or ("delegate/" + rid)
        before = self._git("rev-parse", "HEAD").stdout.strip()
        m = subprocess.run(["git", "-c", "user.name=delegate", "-c", "user.email=delegate@localhost",
                            "merge", "--no-ff", "--no-edit", branch],
                           cwd=self.workdir, capture_output=True, text=True)
        if m.returncode != 0:
            subprocess.run(["git", "merge", "--abort"], cwd=self.workdir, capture_output=True)
            self._not_merged(tid, "conflict", (m.stdout + m.stderr).strip())
            return
        if self._git("rev-parse", "HEAD").stdout.strip() == before:
            self._not_merged(tid, "no changes", "")
            return
        failed = self._run_checks(self._task(tid)["verify"])
        if failed:
            subprocess.run(["git", "reset", "--hard", "ORIG_HEAD"], cwd=self.workdir, capture_output=True)
            self._not_merged(tid, "verify", failed)
            return
        self._set(tid, "merged", "")

    def _run_checks(self, checks):
        """Run the task's checks in the wave worktree. None when they all pass, else the failing check's last lines."""
        for c in checks:
            try:
                r = subprocess.run(c, shell=True, cwd=self.workdir, capture_output=True, text=True,
                                   timeout=self.check_timeout)
            except subprocess.TimeoutExpired:
                return f"`{c}` timed out after {self.check_timeout}s"
            if r.returncode != 0:
                tail = (r.stdout + r.stderr).strip().splitlines()[-5:]
                return f"`{c}` failed:\n" + "\n".join(tail)
        return None

    def _not_merged(self, tid, what, detail=""):
        """A run that did not end merged: the coordinator decides what happens next (task 4). With no coordinator, or
        once a coordinator has sent a question up, the task simply fails with `what` as its why."""
        if self.ask is None or self.architect is not None:
            self._set(tid, "failed", what)
            return
        self.decide(self._task(tid), what, detail)

    def decide(self, task, what, detail=""):
        """Ask the coordinator about a task that did not end merged, and apply its answer (task 4). The message is the
        fixed prefix, the task, what happened, the detail, the run's steps, the decisions left, the budget left and the
        five answers. A task gets two decisions; a third case fails it without asking. A hard budget limit passed since
        the task ended means no question is asked at all (task 5). Returns the parsed answer."""
        tid = task["id"]
        entry = self.ledger[tid]
        if len(entry["decisions"]) >= MAX_DECISIONS:
            self._set(tid, "failed", what)
            return None
        hit = self._budget_hit()
        if hit:
            self._set(tid, "failed", "stopped (" + ("time" if hit[0] == "minutes" else "budget") + f", {hit[0]})")
            self._stop_budget(hit)
            return None
        d = self._answer(self._message(task, what, detail), what, list(self._run_steps(entry["run_id"])), tid)
        entry["decisions"].append({"what": what, "action": d.get("action"), "why": d.get("why") or "",
                                   "step": d.get("step"), "note": d.get("note"), "agent": d.get("agent"),
                                   "model": d.get("model"), "engine": d.get("engine"), "question": d.get("question")})
        self._apply_decision(tid, what, d)
        return d

    def _answer(self, message, what, steps, tid):
        """The coordinator's parsed answer: its reply to `message`, sent back once with the reason when `parse_decision`
        or `check_decision` refuse it; refused twice, `architect` with the question (task 4)."""
        for _ in (1, 2):
            try:
                d = parse_decision(self.ask(message))
                reason = check_decision(d, what, steps)
                if reason:
                    raise WaveError([reason])
                return d
            except WaveError as e:
                message += ("\n\nYour reply was refused: " + "; ".join(e.errors)
                            + "\nAnswer again with one json block, using the shapes above.\n")
        return {"action": "architect", "why": "the coordinator's reply was refused twice",
                "question": f"the coordinator gave no usable decision for task {tid}"}

    def _message(self, task, what, detail=""):
        """What the coordinator is asked: the fixed prefix, then the task, what happened, the detail the coordinator
        must read, the run's steps, the decisions left, the budget left and the five answers (task 4)."""
        entry = self.ledger[task["id"]]
        steps = self._run_steps(entry["run_id"])
        out = [prefix(self.plan),
               f"Task {task['id']}: {task['title']} ({task['role']})",
               task["brief"].rstrip("\n"),
               "Files: " + ", ".join(task["files"]),
               "Checks: " + "; ".join(task["verify"]),
               "What happened: " + CASE_SENTENCE.get(what, what)]
        if detail:
            out.append("Detail:\n" + str(detail).strip()[:4000])
        if steps:
            out.append("The run's steps now:")
            out += [f"- {sid}: {state}" for sid, state in steps.items()]
        out.append(f"Decisions left for this task: {MAX_DECISIONS - len(entry['decisions'])} of {MAX_DECISIONS}")
        out += self.warnings
        out.append("Budget left: " + self._budget_left())
        out.append(ANSWERS)
        return "\n".join(out) + "\n"

    def _budget_left(self):
        """What is left of every limit the wave file gives, for the coordinator's message (task 4), with the warning
        line of every limit past 80% (task 5)."""
        budget, spent = self.plan.get("budget") or {}, self.spent()
        left = [f"{k}: {round(max(float(budget[k]) - float(spent.get(k, 0) or 0), 0), 2)} of {budget[k]}"
                for k in ("minutes", "tokens", "usd", "quota_pct") if k in budget]
        return "; ".join(left) if left else "no limit set"

    # -- the budget (task 5): spent, the limits, the warning at 80% and the stop at 100%

    def spent(self):
        """What this wave run has spent: the live numbers of every task run it started and of the coordinator's run, and
        the minutes since it started. A run of an earlier wave is not in here, so it is never counted twice."""
        tot = {"minutes": round((time.time() - self.started) / 60.0, 3), "tokens": 0, "usd": 0.0, "quota_pct": 0.0}
        ids = list(self.task_runs)
        if self.coordinator_run_id:
            ids.append(self.coordinator_run_id)
        for rid in ids:
            st = self._run_state(rid)
            tot["tokens"] += int(st.get("tokens") or 0)
            tot["usd"] = round(tot["usd"] + float(st.get("cost_usd") or 0.0), 6)
            if st.get("quota_pct") is not None:
                tot["quota_pct"] = round(tot["quota_pct"] + float(st["quota_pct"]), 3)
        return tot

    def _run_state(self, run_id):
        """A run's state, or `{}` when the id is unknown (so a stale id never breaks the budget or the stop)."""
        try:
            st = engine.run_state(run_id)
        except ValueError:
            return {}
        return st if isinstance(st, dict) else {}

    def _budget_hit(self):
        """The first limit this run has passed, as `(key, spent, limit)`, or None. Every limit the wave file gives is
        checked; a limit at 80% or more (and below 100%) gets one warning line, once."""
        budget = self.plan.get("budget") or {}
        spent, hit = self.spent(), None
        for key in ("minutes", "tokens", "usd", "quota_pct"):
            if key not in budget:
                continue
            limit = float(budget[key])
            value = float(spent.get(key, 0) or 0)
            if limit <= 0:
                continue
            if value >= limit:
                if hit is None:
                    hit = (key, value, limit)
            elif value >= self.warn_at * limit and key not in self.warned:
                self.warned.add(key)
                self.warnings.append(f"Budget warning: {key} is at {round(100 * value / limit)}% "
                                     f"of {limit} (used {value})")
        return hit

    def _stop_budget(self, hit):
        """A hard limit was passed: stop the task runs and the coordinator's, mark the tasks that never started, and
        make the verdict `WAVE: STOPPED (budget)`, or `(time)` for minutes. The ledger and the report are still
        written (they are, at the end of `run`). Returns the verdict line."""
        key, value, limit = hit
        kind = "time" if key == "minutes" else "budget"
        self.stopped_detail = (f"{key} limit {limit} passed by {round(value - limit, 2)} (used {round(value, 2)})")
        for tid in list(self.running):
            self._set(tid, "failed", f"stopped ({kind}, {key})")
        self._stop_all()
        for t in self.plan["tasks"]:
            if self.ledger[t["id"]]["state"] == "waiting":
                self._set(t["id"], f"not started ({kind})")
        self.stopped = f"WAVE: STOPPED ({kind})"
        return self.stopped

    def _note_run(self, run_id):
        """Remember a task run this wave started, so `spent` reads it (a redo's new run is a run of this run too)."""
        if run_id and run_id not in self.task_runs:
            self.task_runs.append(run_id)

    def _apply_decision(self, tid, what, d):
        """Apply one parsed coordinator answer (task 4). An engine call that answers `ok: false` fails the task with
        that error."""
        action, entry = d["action"], self.ledger[tid]
        if action == "architect":
            self.architect = d.get("question") or f"the plan is unclear about task {tid}"
            self._set(tid, "failed", what)
            return
        if action == "drop":
            self._set(tid, "dropped", what)
            return
        if action == "redo":
            entry["note"] = d.get("note") or ""    # kept for its next brief: a new run from the wave branch as it is
            self._set(tid, "waiting", "")
            return
        rid = entry["run_id"]
        r = self._restart(rid, d) if action == "restart" else self._accept(rid)
        if not r.get("ok"):
            self._set(tid, "failed", r.get("error") or f"the run could not be {action}ed")
            return
        entry["run_id"] = r.get("run_id") or rid
        self._note_run(entry["run_id"])
        self._set(tid, "running", "")
        self.running[tid] = entry["run_id"]

    def _restart(self, rid, d):
        """Restart the task's run at `d['step']` (task 4). The task runs are children of the wave run, which
        `engine.restart_run` refuses (it acts on the parent's step), so the request it would write is written and the
        run resumed here."""
        r = engine.restart_run(rid, d["step"], model=d.get("model"), note=d.get("note"),
                               agent=d.get("agent"), rounds=1, engine=d.get("engine"))
        if r.get("ok") or "is a child of" not in (r.get("error") or ""):
            return r
        req = {"from": d["step"], "rounds": 1}
        if d.get("note"):
            req["notes"] = {d["step"]: d["note"]}
        if d.get("model"):
            req["models"] = {d["step"]: d["model"]}
        if d.get("engine"):
            req["engines"] = {d["step"]: d["engine"]}
        if d.get("agent"):
            req["agents"] = {d["step"]: d["agent"]}
        return self._resume(rid, req)

    def _accept(self, rid):
        """Accept a loop the reviewer never passed (task 4). Same child problem and the same way around it: name the
        run's one loop that has not passed, as `engine.accept_loop` would with no loop given."""
        r = engine.accept_loop(rid)
        if r.get("ok") or "is a child of" not in (r.get("error") or ""):
            return r
        loops = [e["id"] for e in (engine.run_state(rid).get("steps") or [])
                 if isinstance(e, dict) and e.get("type") == "loop" and e.get("status") != "passed"]
        if len(loops) != 1:
            return {"ok": False, "error": "no loop in this run needs accepting" if not loops
                    else f"name a loop: {', '.join(loops)}"}
        return self._resume(rid, {"accept": loops[0]})

    def _resume(self, rid, request):
        """Write `request` as the run's `resume.json` and resume it. Returns `{"ok": ...}` like the engine calls."""
        try:
            d = engine.run_dir(rid)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        with open(os.path.join(d, "resume.json"), "w") as f:
            json.dump(request, f, indent=1)
        r = engine.resume_run(rid)
        if not r.get("resumed"):
            return {"ok": False, "error": "; ".join(r.get("errors") or ["could not resume the run"])}
        return {"ok": True, "run_id": rid}

    def _run_steps(self, rid):
        """The run's step ids at any depth, mapped to their state now (`pending` when it does not say). A task whose
        run never started has no id yet and no steps — the wave still has to reach a verdict."""
        out = {}
        if not rid:
            return out

        def walk(items):
            for e in items or []:
                if isinstance(e, dict) and e.get("id"):
                    out[e["id"]] = e.get("status") or "pending"
                    walk(e.get("steps"))

        walk(engine.run_state(rid).get("steps"))
        return out

    def _finish_architect(self):
        """Tasks that never started, once a coordinator has sent the question up (task 4)."""
        for t in self.plan["tasks"]:
            if self.ledger[t["id"]]["state"] == "waiting":
                self._set(t["id"], "not started (architect)")

    def _record_run(self, tid, st):
        entry = self.ledger[tid]
        entry["tokens"] = entry.get("tokens", 0) + int(st.get("tokens") or 0)
        entry["usd"] = round(entry.get("usd", 0.0) + float(st.get("cost_usd") or 0.0), 6)
        entry["minutes"] = round(entry.get("minutes", 0.0) + _minutes(st), 3)
        if st.get("quota_pct") is not None:
            entry["quota_pct"] = round((entry.get("quota_pct") or 0.0) + float(st["quota_pct"]), 3)
        entry["why"] = ""

    def _stop_all(self):
        """SIGTERM, or a hard budget limit: stop every task run — and the coordinator's, when it has one — and wait
        until each has left `running` before this process ends."""
        ids = list(self.running.values())
        if self.coordinator_run_id:
            ids.append(self.coordinator_run_id)
        for rid in ids:
            engine.stop_run(rid)
        for tid, rid in list(self.running.items()):
            while self._run_state(rid).get("status") in ("starting", "running"):
                time.sleep(engine.CHILD_POLL)
            del self.running[tid]
        while self.coordinator_run_id and \
                self._run_state(self.coordinator_run_id).get("status") in ("starting", "running"):
            time.sleep(engine.CHILD_POLL)

    def _done_when(self):
        for c in self.plan["done_when"]:
            t0 = time.time()
            try:
                r = subprocess.run(c, shell=True, cwd=self.workdir, capture_output=True, text=True,
                                   timeout=self.check_timeout)
                ok = r.returncode == 0
                detail = "" if ok else "\n".join((r.stdout + r.stderr).strip().splitlines()[-5:])
            except subprocess.TimeoutExpired:
                ok, detail = False, f"timed out after {self.check_timeout}s"
            self.checks.append({"cmd": c, "ok": ok, "detail": detail, "seconds": round(time.time() - t0, 2)})
        self._save()

    # -- the verdict and the report

    def _verdict(self):
        if self.architect:
            return "WAVE: NEEDS ARCHITECT"
        merged = all(e["state"] == "merged" for e in self.ledger.values())
        checks = all(c["ok"] for c in self.checks)
        return "WAVE: DONE" if (merged and checks) else "WAVE: PARTLY DONE"

    def _report(self):
        p = self.plan
        out = [f"# Wave {self.wave}", f"Verdict: {self.verdict}"]
        if self.architect:
            out.append(f"Question for the architect: {self.architect.strip()}")
        out += [f"Goal: {p['goal']}", "", "## Tasks"]
        for t in p["tasks"]:
            e = self.ledger[t["id"]]
            if e["state"] == "merged":
                out.append(f"- {t['id']} ({t['role']}): merged — {e['runs']} run(s), {len(e['decisions'])} decision(s), "
                           f"{e['tokens']} tokens, ${e['usd']:.4f}, {e['minutes']:.2f} min"
                           + (" (from an earlier run)" if e.get("carried") else ""))
            else:
                out.append(f"- {t['id']} ({t['role']}): {e['state']} — {e['why'] or 'no reason given'}")
        out += ["", "## Checks (done_when)"]
        if p["done_when"]:
            for c in self.checks:
                out.append(f"- `{c['cmd']}`: {'passed' if c['ok'] else 'failed'}"
                           + (f" — {c['detail']}" if c["detail"] else ""))
        else:
            out.append("- none given")
        out += ["", "## Decisions"]
        taken = [(t["id"], d) for t in p["tasks"] for d in self.ledger[t["id"]]["decisions"]]
        if taken:
            for tid, d in taken:
                out.append(f"- {tid}: {d.get('what')} -> {d.get('action')}: {d.get('why')}")
        else:
            out.append("- none")
        out += ["", "## Budget"]
        tot, b = self.spent(), p["budget"]
        if self.previous:
            out.append(f"- earlier runs (not counted against this run): {self.previous['tokens']} tokens, "
                       f"${self.previous['usd']:.4f}, {self.previous['minutes']:.2f} min, "
                       f"{self.previous['quota_pct']:.2f}% quota")
        out.append(f"- minutes: {tot['minutes']:.2f} of {b.get('minutes', '-')}")
        out.append(f"- tokens: {tot['tokens']} of {b.get('tokens', '-')}")
        out.append(f"- usd: ${tot['usd']:.4f} of {b.get('usd', '-')}")
        out.append(f"- quota_pct: {tot['quota_pct']:.2f} of {b.get('quota_pct', '-')}")
        return "\n".join(out) + "\n"

    # -- small helpers

    def _task(self, tid):
        return next(t for t in self.plan["tasks"] if t["id"] == tid)

    def _brief(self, task, note=""):
        role = self.plan["roles"].get(task["role"]) or {}
        out = [prefix(self.plan)]
        if role.get("skills_text"):
            out.append(role["skills_text"].rstrip("\n") + "\n")
        out.append(f"Task {task['id']}: {task['title']}\n")
        out.append(task["brief"].rstrip("\n") + "\n")
        out.append("Files: " + ", ".join(task["files"]) + "\n")
        out.append("Checks: " + "; ".join(task["verify"]) + "\n")
        if note:
            out.append("Note from the coordinator: " + note.rstrip("\n") + "\n")
        return "".join(out)

    def _set(self, tid, state, why=""):
        e = self.ledger[tid]
        e["state"] = state
        if why:
            e["why"] = why if isinstance(why, str) else str(why)
        self._save()

    def _git(self, *args):
        return subprocess.run(["git", *args], cwd=self.workdir, capture_output=True, text=True)


def _declares(workflow, var):
    """Whether the saved workflow declares `var` (so a brief may fill it)."""
    path = engine.named_path(workflow) if workflow else None
    if not path:
        return False
    try:
        doc = engine.validate(engine.parse(open(path).read()))
    except Exception:
        return False
    return var in (doc.get("vars") or {})


class CoordinatorDown(Exception):
    """Raised by the `ask` of `main()` when the coordinator's own run has failed twice in a row. Ends the wave at
    once with `WAVE: FAILED (coordinator)`, whatever state the tasks are in."""


def _wait_run(run_id):
    """Wait for a run to leave starting/running, then its state (as `wait_for_run` in the tests does)."""
    while True:
        st = engine.run_state(run_id)
        if st.get("status") not in ("starting", "running"):
            return st
        time.sleep(engine.CHILD_POLL)


def _coordinator_ask(runner, workdir, wave):
    """The `ask` given to `runner` (task 4): one task run, for the life of this wave run, continued for every
    question — the coordinator agent's own instructions go in front of the first question only; the session
    remembers them after that. `runner.plan` (set by `Runner.run()` before `ask` is ever called) names the
    coordinator's agent and model. `runner.coordinator_run_id` is set once the run exists, so its spend counts
    against the budget (task 5) and it is stopped like the task runs on SIGTERM or a hard limit. Two run-level
    failures in a row (the run itself did not end `passed`, not merely an unusable reply) raise CoordinatorDown."""
    held = {"run_id": None, "fails": 0}

    def ask(message):
        co = runner.plan["coordinator"]
        if held["run_id"] is None:
            agent = engine.load_agents().get(co["agent"]) or {}
            instructions = (agent.get("instructions") or "").strip()
            text = f"{instructions}\n\n{message}" if instructions else message
            r = engine.start_task(text, model=co["model"], tier="sh", workdir=workdir,
                                  title=f"wave {wave}: coordinator", engine=co.get("engine"), asks=False)
            if not r.get("started"):
                held["fails"] += 1
                if held["fails"] >= 2:
                    raise CoordinatorDown()
                return ""
            held["run_id"] = r["run_id"]
            runner.coordinator_run_id = held["run_id"]
        else:
            r = engine.continue_task(held["run_id"], message)
            if not r.get("continued"):
                held["fails"] += 1
                if held["fails"] >= 2:
                    raise CoordinatorDown()
                return ""
        st = _wait_run(held["run_id"])
        if st.get("status") != "passed":
            held["fails"] += 1
            if held["fails"] >= 2:
                raise CoordinatorDown()
            return st.get("output") or ""
        held["fails"] = 0
        return st.get("output") or ""

    return ask


def main():
    """The `work` step of the `wave` workflow (`engine.py wave`): reads `VAR_wave`, `RUN_ID` and `RUN_ORIGIN` from
    the environment and the working folder from `os.getcwd()` (the wave's own worktree, on branch `wave/<wave>`,
    where the `wave` workflow run's `branch:` already put it). Runs the wave, asking a coordinator task run (task 4)
    only when a task did not end merged. Prints the runner's output and returns 0."""
    e = os.environ
    wave_name = e.get("VAR_wave") or ""
    run_id = e.get("RUN_ID") or ""
    workdir = os.getcwd()
    origin = os.path.abspath(e.get("RUN_ORIGIN") or workdir)
    runner = Runner(origin, wave_name, workdir, run_id)
    runner.ask = _coordinator_ask(runner, workdir, wave_name)
    try:
        out = runner.run()
    except CoordinatorDown:
        runner._stop_all()
        out = "WAVE: FAILED (coordinator)\n"
    print(out)
    return 0
