"""What a run asks its caller (ADR 0014): a question an agent ended its turn with, or the choice of a person step.

An agent's question is kept on its step's state entry (`asking`: {"n", "question", "since"}) while the engine process waits;
the answer is a file, `<run dir>/questions/<step>.<n>.json`, written once by whoever answers first. The caller finds the
question with `open_questions` (the tools, the dashboard and the pane all read that) or gets it posted to the run's
`callback` address."""
import json, os, re, time, urllib.parse, urllib.request

import engine

MARK = "QUESTION FOR THE CALLER:"
WAIT_S = 1800        # an agent's question nobody answers must not hold a run for ever: after this it decides itself
MAX_PER_TURN = 3     # questions one step execution may ask before it is told to decide itself
POLL = 0.5
NO_ANSWER = "No answer came. Decide yourself, go on, and say in your report what you assumed."
ENOUGH = "You have asked enough questions. Decide yourself, go on, and say in your report what you assumed."


def in_reply(text):
    """The question a reply ends with, or "": everything after the last line that starts with the mark."""
    found = re.findall(r"(?ms)^[ \t>*_#]*" + re.escape(MARK) + r"[ \t*_]*(.*?)(?=^[ \t>*_#]*" + re.escape(MARK) + r"|\Z)", text or "")
    return found[-1].strip()[:4000] if found else ""


def _path(run_id, step, n): return os.path.join(engine.run_dir(run_id), "questions", f"{step}.{n}.json")


def _walk(items):
    for e in items or []:
        yield e
        yield from _walk(e.get("steps"))


def _about(run_id, st):
    """What a run is for, in its starter's own words, so a question can be answered without opening the run."""
    try:
        with open(os.path.join(engine.run_dir(run_id), "request.json")) as f: req = json.load(f)
    except (OSError, ValueError): return ""
    words = req.get("task") or next((str(v) for v in (req.get("vars") or {}).values() if len(str(v or "").split()) > 3), "")
    text = " ".join((words or (engine.read_yaml(req.get("yaml") or "") or {}).get("description") or "").split())
    return text[:240] + ("…" if len(text) > 240 else "")


def open_questions(run_id, state=None):
    """The questions a run and the runs it started wait on now: [{"run_id", "step", "id", "kind", "question", "since", "do"}].
    `kind` is "agent" (answer in your own words with workflow_message) or "person" (a choice, with its `signals`, for workflow_answer)."""
    st = state or engine.run_state(run_id)
    if st.get("status") == "waiting":
        w = st.get("waiting") or {}
        signals = w.get("signals") or []
        return [{"run_id": run_id, "step": w.get("step"), "id": f"{run_id}/{w.get('step')}/{w.get('since')}", "kind": "person", "question": w.get("question") or "",
                 "about": _about(run_id, st), "show": w.get("show") or "", "signals": signals, "since": w.get("since"),
                 "do": f"ask the person, then workflow_answer({run_id}, <their choice: {', '.join(signals)}>, note=<their words>)"}] if w.get("step") else []
    if st.get("status") != "running": return []
    out = []
    about = None
    for e in _walk(st.get("steps")):
        q = e.get("asking")
        if q and not os.path.exists(_path(run_id, e["id"], q["n"])):
            if about is None: about = _about(run_id, st)
            out.append({"run_id": run_id, "step": e["id"], "about": about, "id": f"{run_id}/{e['id']}/{q['n']}/{q['since']}", "kind": "agent", "question": q["question"], "since": q["since"],
                        "do": f"workflow_message({run_id}, <the answer>, step={e['id']})"})
        if e.get("child_run") and e.get("status") == "running":
            try: out += open_questions(e["child_run"])
            except ValueError: pass   # the child's folder is gone
    return out


def everywhere(days=60):
    """Every open question of every run, newest first, for the dashboard's "Needs you". A child's question comes with its
    top run (`top`) and that run's name (`title`)."""
    out, oldest = [], time.time() - days * 86400
    for rid in sorted(os.listdir(engine.RUNS), reverse=True) if os.path.isdir(engine.RUNS) else []:
        d = os.path.join(engine.RUNS, rid)
        try:
            if os.path.getmtime(d) < oldest or os.path.exists(os.path.join(d, "archived")): continue
            with open(os.path.join(d, "state.json")) as f: st = json.load(f)
            if st.get("status") not in ("running", "waiting") or st.get("parent"): continue
            asked = open_questions(rid)
            if not asked: continue
            with open(os.path.join(d, "request.json")) as f: req = json.load(f)
        except (OSError, ValueError): continue
        out += [{**q, "top": rid, "title": req.get("title") or st.get("name") or "Run"} for q in asked]
    return sorted(out, key=lambda q: q["since"] or 0, reverse=True)


def answer(run_id, step, n, text, by="caller"):
    """Write the answer once. False when somebody answered first."""
    p = _path(run_id, step, n)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    try: fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError: return False
    with os.fdopen(fd, "w") as f: json.dump({"text": text, "by": by, "at": time.time()}, f)
    return True


def ask(run, sid, question):
    """Hold step `sid` of the running `run` until its question is answered. Returns the answer, NO_ANSWER after WAIT_S,
    or None when the run or the step was stopped meanwhile."""
    e = run.index[sid]
    n = 1
    while os.path.exists(_path(run.id, sid, n)): n += 1
    with run.lock: run.asking.add(sid)
    e["asking"] = {"n": n, "question": question, "since": round(time.time(), 3)}
    run.event("info", "step.question", question, sid)
    run.save()
    try:
        reply = post(run.req.get("callback"), {"event": "question", "kind": "agent", "run_id": run.id, "workflow": run.doc.get("name", ""), "step": sid, "question": question,
                                               "answer_with": {"post": "/wf/msg", "body": {"id": run.id, "step": sid, "text": "<the answer>"}}}, run)
        if isinstance(reply, dict) and str(reply.get("answer") or "").strip(): answer(run.id, sid, n, str(reply["answer"]).strip(), "callback")
        until = time.time() + WAIT_S
        while not (run.stopping or run.skipping):
            try:
                with open(_path(run.id, sid, n)) as f: got = json.load(f)
                run.event("info", "step.question.answered", got["text"], sid, by=got.get("by"))
                return got["text"]
            except (OSError, ValueError): pass   # not there yet, or still being written
            if time.time() > until:
                if answer(run.id, sid, n, NO_ANSWER, "time limit"):
                    run.event("warn", "step.question.unanswered", f"no answer in {WAIT_S // 60} minutes; the agent decides itself", sid)
                    return NO_ANSWER
            time.sleep(POLL)
        return None
    finally:
        e.pop("asking", None)
        with run.lock: run.asking.discard(sid)
        run.save()


def callback_error(url):
    """Why `url` cannot be a run's callback, or "". Only a program on this computer: a question can quote private work."""
    try:
        u = urllib.parse.urlsplit(str(url))
        ok = u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1") and not u.username and (u.port is None or u.port > 0)
    except ValueError: ok = False
    return "" if ok else "`callback` must be an http address on this computer, such as http://127.0.0.1:8000/question"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None   # an answer may not send the question on to another host


def post(url, body, run=None):
    """POST `body` to the run's callback; its JSON answer, or None. A callback that fails never fails the run."""
    if not url or callback_error(url): return None
    try:
        req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect).open(req, timeout=10) as r: data = r.read(1 << 16)
        try: return json.loads(data or b"null")
        except ValueError: return None
    except Exception as ex:
        if run: run.event("warn", "callback", f"the callback address did not take the question: {ex}")
        return None
