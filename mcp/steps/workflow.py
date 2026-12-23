"""The `workflow` step kind: starts (or resumes) a child workflow run and waits for it."""
from typing import Any, Mapping

from .base import StepResult
from .registry import register


@register
class WorkflowStep:
    kind = "workflow"

    @classmethod
    def matches(cls, st: Mapping[str, Any]) -> bool:
        return "workflow" in st

    def run(self, run: Any, st: Mapping[str, Any], loop: Mapping[str, Any] | None) -> StepResult:
        import engine as _engine
        sid, e = st["id"], run.index[st["id"]]
        cwd = run.render(st["dir"], loop) if st.get("dir") else run.workdir
        timeout = st.get("timeout", _engine.DEFAULT_TIMEOUT)
        cost = 0.0
        svars = {k: (run.render(v, loop) if isinstance(v, str) else v) for k, v in (st.get("vars") or {}).items()}
        child = run._resume_child(sid, e, loop)   # a resumed run picks up the child it recorded when that child failed, stopped or crashed
        if child is None:
            r = _engine.start_run(st["workflow"], svars, cwd, capabilities=run.req.get("capabilities"),
                                   title=f"{run.doc.get('name') or 'workflow'}/{sid}",
                                   parent={"run_id": run.id, "step": sid, "depth": run.depth, "origin": run.root_origin})
            if not r.get("started"):
                code, out, err = 1, "", "; ".join(r.get("errors") or ["could not start the child workflow"])
            else:
                child = r["run_id"]
        if child is not None:
            e["child_run"] = child; e["workflow"] = st["workflow"]; run.child_run = child; run.save()   # saved now, so the dashboard can link to the child while it runs
            cst, timed_out = run._wait_child(child, sid, timeout)
            run.child_run = None
            prev = run.child_counted.get(child) or {}   # a child resumed once already: fold in only what it added since
            cost = max(float(cst.get("cost_usd") or 0.0) - float(prev.get("cost_usd") or 0.0), 0.0)
            qv = max(float(cst.get("quota_usd") or 0.0) - float(prev.get("quota_usd") or 0.0), 0.0)
            if qv: e["quota_usd"] = round(e.get("quota_usd", 0.0) + qv, 6); run.quota += qv
            qp = cst.get("quota_pct")
            if qp is not None:
                d = round(qp - (prev.get("quota_pct") or 0), 2)
                e["quota_pct"] = round((e.get("quota_pct") or 0) + d, 2); run.quota_pct = round((run.quota_pct or 0) + d, 2)
            tv = max(int(cst.get("tokens") or 0) - int(prev.get("tokens") or 0), 0)
            e["tokens"] = e.get("tokens", 0) + tv; run.tokens += tv
            run.child_counted[child] = {"cost_usd": float(cst.get("cost_usd") or 0.0), "quota_usd": float(cst.get("quota_usd") or 0.0),
                                         "quota_pct": qp if qp is not None else prev.get("quota_pct"), "tokens": int(cst.get("tokens") or 0)}
            out = cst.get("output") or ""
            if timed_out: code, err = 1, f"timeout after {timeout}s"
            elif cst.get("status") == "passed": code, err = 0, ""
            else: code, err = 1, f"child run {child} {cst.get('status')}: {cst.get('error') or ''}"
        return StepResult("done" if code == 0 else "failed", text=out, data={"code": code, "err": err, "cost": cost})
