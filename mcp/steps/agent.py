"""The `agent` step kind: runs one opencode agent turn through agents.sh, in the step's own session."""
import os
import re
from typing import Any, Mapping

from .base import StepResult
from .registry import register


def count_turn(run: Any, e: dict, sid: str, session: str, err: str, code: int) -> float:
    """Count one agent turn: its cost and fresh tokens are the session's delta (the report line carries the totals).
    Records them on the step's state `e` and the run, and returns the turn's cost. Shared by the agent and decision kinds."""
    m = re.findall(r"cost_usd=([0-9.]+)", err)
    c = float(m[-1]) if m else 0.0
    with run.lock:   # parallel children count their turns at the same time
        prev = run.sess_cost.get(session, 0.0)
        run.sess_cost[session] = max(c, prev)
        c = max(c - prev, 0.0)
    sl = [l for l in err.splitlines() if l.startswith("[agents] session=")]
    fresh = sum(int(v) for v in re.findall(r"\b(?:input|cache_write|output)=(\d+)", sl[-1])) if sl else 0
    with run.lock:
        pt = run.sess_tokens.get(session, 0)
        run.sess_tokens[session] = max(fresh, pt)
        e["tokens"] = e.get("tokens", 0) + max(fresh - pt, 0); run.tokens += max(fresh - pt, 0)
    oc = re.findall(r"\boutcome=([A-Za-z]+)", err)
    e["outcome"] = oc[-1] if oc else None   # the session's own verdict; the step's status still follows the exit code
    for line in err.strip().splitlines()[-6:]:
        if line.startswith("[agents]") or line.startswith("[budget]"): run.event("info" if code == 0 else "error", "agent.stderr", line, sid)
    return c


@register
class AgentStep:
    kind = "agent"

    @classmethod
    def matches(cls, st: Mapping[str, Any]) -> bool:
        return "agent" in st

    def run(self, run: Any, st: Mapping[str, Any], loop: Mapping[str, Any] | None) -> StepResult:
        import capabilities
        import engine as _engine

        sid, e = st["id"], run.index[st["id"]]
        n = e["runs"]
        cwd = run.render(st["dir"], loop) if st.get("dir") else run.workdir
        timeout = st.get("timeout", _engine.DEFAULT_TIMEOUT)
        a = st["agent"]
        model = run._step_model(a, loop)
        eng = run._step_engine(a, loop)   # "" is the default engine: the launcher is not told
        prompt = run.render(st["prompt_retry"] if loop and loop["i"] > 1 and st.get("prompt_retry") else st["prompt"], loop)
        asks = run.state.get("kind") == "workflow" or run.req.get("asks", True)
        if run.state.get("kind") == "workflow":
            prompt = _engine.TURN_CONTRACT + prompt
        elif asks and sid == "do": prompt += "\n\n" + _engine.NEEDS_YOU   # a task's first turn; its chat remembers it
        if os.path.realpath(run.workdir) != os.path.realpath(run.root_origin):
            prompt = _engine.WORKSPACE_NOTE.format(work=run.workdir, origin=run.root_origin) + prompt
        role = run.render(a.get("name", ""), loop) or None   # the opencode agent this step names, e.g. "reviewer"
        agent_def = _engine.load_agents().get(role) if role else None
        kit = _engine.agent_kit(agent_def, run.root_origin)
        if kit: prompt = kit + prompt
        note = run.step_notes.pop(sid, None)   # a controller's note: added once, to this turn only
        if note: prompt += f"\n\nNote from the controller of this run:\n{note}"
        pf = os.path.join(run.dir, "steps", f"{run.seq:03d}-{sid}.prompt.md")
        open(pf, "w").write(prompt)
        # one chat per agent step: an unnamed step uses its own id, so a later execution (another loop round, a
        # resumed run) continues that chat; two steps sharing a session name share one chat
        name = run.render(a.get("session", ""), loop) or sid
        session = run.sessions.setdefault(name, "ses_wf" + re.sub(r"\W", "", run.id)[-10:] + re.sub(r"\W", "", name)[:20])
        e["session"] = session; run.save()   # saved now so the dashboard can talk to this agent while it runs
        tier = run.render(a.get("tier", "ro"), loop)
        enabled = sorted(set(run.caps.get("enabled") or []) | set((agent_def or {}).get("tools") or []))   # the run's own plus this agent's own tools
        agent = capabilities.agent_name(tier, enabled, role=role) if (enabled or role) else None
        if "browser_use" in enabled:
            ok, fix = run._browser_ready(cwd)
            if not ok:
                e["status"] = "failed"; e["error"] = fix; run.status[sid] = "failed"
                run.event("error", "step.end", f"failed: {fix}", sid, run=n)
                run.save()
                raise _engine.StepFailed(sid, fix)
            run._notify({"type": "agent_tab", "run_id": run.id, "agent": name, "workflow": run.doc.get("name", ""), "model": model})
        before = run.snapshot() if loop and tier == "rw" and run.base_tree else None   # the tree to compare against: only a rw step in a loop can be nudged
        cmd = [_engine.AGENTS_SH, "run", "-m", model, "-t", tier, "-d", cwd, "-s", session, "-T", f"{run.doc.get('name','wf')}/{sid}" + (f"#{loop['i']}" if loop else "") + f"/{run.id}"]
        if agent: cmd += ["-a", agent]
        if eng: cmd += ["-E", eng]
        cmd.append(pf)
        run.event("debug", "agent.cmd", " ".join(cmd), sid)

        import questions
        title, cost = cmd[cmd.index("-T") + 1], 0.0

        def turn(path, mark=""):
            """One more turn in this step's session. A question it ends with goes to the caller, and the answer is the next turn."""
            nonlocal cost
            asked = 0
            while True:
                c = [*cmd[:-1], path]
                c[c.index("-T") + 1] = title.replace(f"/{run.id}", f"{mark}/{run.id}")
                if mark: run.event("debug", "agent.cmd", " ".join(c), sid)
                code, out, err = run.turn(c, cwd, timeout, sid)
                cost += count_turn(run, e, sid, session, err, code)
                question = questions.in_reply(out) if code == 0 and asks else ""
                if not question or asked > questions.MAX_PER_TURN or run.stopping or run.skipping: return code, out, err
                asked += 1
                reply = questions.ENOUGH if asked > questions.MAX_PER_TURN else questions.ask(run, sid, question)
                if reply is None: return code, out, err   # stopped while it waited
                path, mark = os.path.join(run.dir, "steps", f"{run.seq:03d}-{sid}.answer.md"), "#answer"
                with open(path, "w") as f: f.write(reply)

        code, out, err = turn(pf)
        after = run.snapshot() if before is not None else None
        if before is not None and code == 0 and after == before and not run.stopping and not run.skipping:
            e["nudged"] = True
            run.event("warn", "step.nudge", "the step ended without changing any file; asking once more in the same session", sid)
            npf = os.path.join(run.dir, "steps", f"{run.seq:03d}-{sid}.nudge.md")
            open(npf, "w").write(_engine.NUDGE_NO_CHANGES)
            code, out, err = turn(npf, "#nudge")          # one more turn, same session, model, tier and timeout
            after = run.snapshot()
        if before is not None: e["changed"] = after is not None and after != before

        return StepResult("done" if code == 0 else "failed", text=out,
                           data={"code": code, "err": err, "cost": cost, "session": session, "model": model})
