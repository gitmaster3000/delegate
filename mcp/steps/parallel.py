"""The `parallel` step kind (ADR 0013): 2 to 8 agent sub-steps that run at the same time. Each child is an ordinary
agent step (`AgentStep` does its turn) that gets its own entry in the state tree, named `<parent>.<child>`, with its own
status, cost, tokens, session, output file and log lines, so it can be watched, talked to, restarted and resumed on its
own. One child failing never stops the others. The parent passes when `min_ok` children passed (all of them by default);
its output holds every child's output in document order, and a later step may read one child's as
`{{steps.<parent>.<child>.output}}`."""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Mapping

from .agent import AgentStep
from .base import StepResult
from .registry import register


def _finish(run: Any, qid: str, e: dict, st: Mapping[str, Any], result: StepResult | None, crash: str | None, t0: float) -> None:
    """Record how one child ended: its output file, status, signal, cost and the `step.end` event."""
    import engine as _engine
    data = (result.data or {}) if result else {}
    ok = bool(result) and result.signal != "failed"
    text = (result.text if result else "").strip() if ok or result else ""
    err = crash or data.get("err", "")
    code = data.get("code", 0 if ok else 1)
    cost, model = data.get("cost", 0.0), data.get("model", "")
    stopped = run.stopping or run.skipping
    of = os.path.join(run.dir, "steps", f"{run.seq:03d}-{qid}.out")
    with open(of, "w") as f: f.write((result.text if result else "") + ("\n--- stderr ---\n" + err if err.strip() else ""))
    with run.lock:
        run.out[qid] = text
        e["status"] = "stopped" if stopped else "passed" if ok else "failed"; run.status[qid] = e["status"]
        e["signal"] = result.signal if result else "failed"; run.signal[qid] = e["signal"]
        run.charge(e, cost, model)
        e["last_output_file"] = of; e["duration_s"] = round(time.time() - t0, 1); e["output_preview"] = text[:300]
        e.pop("error", None)
        if not ok: e["error"] = (_engine.plain(err).strip().splitlines() or [f"exit {code}"])[-1][:300]
    run.event("info" if ok else "error", "step.end", f"{e['status']} in {e['duration_s']}s, ${cost:.4f}" + ("" if ok else f": {e['error']}"), qid,
              run=e["runs"], exit=code, cost_usd=round(cost, 6), output_file=of, output_chars=len(text), session=data.get("session"), outcome=e.get("outcome"))
    run.save()
    if ok and not stopped: run._remember(qid, st["agent"], text)


def _run_child(run: Any, parent: str, kid: Mapping[str, Any], default_timeout: int) -> None:
    qid = f"{parent}.{kid['id']}"
    e = run.index[qid]
    st = {**kid, "id": qid}
    if "timeout" not in st: st["timeout"] = default_timeout
    with run.lock:
        e["runs"] += 1; e["status"] = "running"; e["started"] = time.time(); e.pop("error", None)
    run.event("info", "step.start", "agent step started (parallel)", qid, run=e["runs"], type="agent")
    run.save()
    t0 = time.time()
    try:
        result = AgentStep().run(run, st, None)
    except Exception as ex:   # one child's crash is that child's failure, never the siblings' or the run's
        run.event("error", "step.crash", f"{type(ex).__name__}: {ex}", qid)
        _finish(run, qid, e, st, None, str(ex), t0)
        return
    _finish(run, qid, e, st, result, None, t0)


@register
class ParallelStep:
    kind = "parallel"

    @classmethod
    def matches(cls, st: Mapping[str, Any]) -> bool:
        return "parallel" in st

    def run(self, run: Any, st: Mapping[str, Any], loop: Mapping[str, Any] | None) -> StepResult:
        import engine as _engine
        pid, pe = st["id"], run.index[st["id"]]
        kids = st["parallel"]
        need = st.get("min_ok", len(kids))
        default_timeout = st.get("timeout", _engine.DEFAULT_TIMEOUT)
        redo = run.restart_from   # a resume keeps the children that passed, unless it restarts from this step or from before it
        if run.resumed and redo and not any(redo == f"{pid}.{k['id']}" for k in kids): keep_passed = False
        else: keep_passed = run.resumed
        todo = []
        for k in kids:
            qid = f"{pid}.{k['id']}"
            if keep_passed and run.index[qid]["status"] == "passed" and redo != qid:
                run.event("info", "step.skip", "already passed, kept", qid)
            else:
                todo.append(k)
        with ThreadPoolExecutor(max_workers=max(len(todo), 1)) as pool:
            for f in [pool.submit(_run_child, run, pid, k, default_timeout) for k in todo]: f.result()
        children = [run.index[f"{pid}.{k['id']}"] for k in kids]
        ok = [c for c in children if c["status"] == "passed"]
        failed = [c for c in children if c["status"] == "failed"]
        pe["failed_children"] = [c["id"].split(".", 1)[1] for c in failed]
        pe["cost_usd"] = round(sum(c.get("cost_usd", 0.0) for c in children), 6)
        pe["quota_usd"] = round(sum(c.get("quota_usd", 0.0) for c in children), 6)
        qp = [c["quota_pct"] for c in children if c.get("quota_pct") is not None]
        if qp: pe["quota_pct"] = round(sum(qp), 2)
        pe["tokens"] = sum(c.get("tokens", 0) for c in children)
        head = f"PARALLEL: {len(ok)}/{len(kids)} ok" + (f"; failed: {', '.join(pe['failed_children'])}" if failed else "")
        text = head + "".join(f"\n\n## {c['id'].split('.', 1)[1]} ({c['status']})\n{run.out.get(c['id'], '')}" for c in children)
        if run.stopping or run.skipping or len(ok) >= need:
            return StepResult("done", text=text, data={"code": 0})
        why = "; ".join(f"{c['id']}: {c.get('error') or 'failed'}" for c in failed) or "stopped"
        return StepResult("failed", text=text, data={"code": 1, "err": f"{len(ok)} of {len(kids)} children passed, {need} needed. {why}".replace("\n", " ")})
