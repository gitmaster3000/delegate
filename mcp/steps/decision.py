"""The `decision` step kind: one read-only model call with no tools that answers a question by choosing exactly one
word from the step's `signals`. The chosen word is the step's signal, so `next:` routes on it; a reply that is not
one of the words fails the step. It is the "if" of a workflow for when the condition needs judgement, not a shell test."""
import os
import re
from typing import Any, Mapping

from .agent import count_turn
from .base import StepResult
from .registry import register


def _plain(word: str) -> str:
    """A reply or a signal as compared: no quotes, markdown marks or trailing full stop, spaces folded, lower case."""
    return re.sub(r"\s+", " ", word.strip().strip("\"'`*_#>").strip().rstrip(".").strip()).lower()


@register
class DecisionStep:
    kind = "decision"

    @classmethod
    def matches(cls, st: Mapping[str, Any]) -> bool:
        return "decide" in st

    def run(self, run: Any, st: Mapping[str, Any], loop: Mapping[str, Any] | None) -> StepResult:
        import engine as _engine

        sid, e = st["id"], run.index[st["id"]]
        words = list(st["signals"])
        model = run.render(st["model"], loop) if st.get("model") else _engine.default_task_model()
        eng = run.render(st["engine"], loop) if st.get("engine") else ""
        parts = ["Answer this question:", run.render(st["decide"], loop)]
        if st.get("given"): parts += ["", "The text to judge:", run.render(st["given"], loop)]
        parts += ["", "Reply with exactly one of these, and nothing else:", *words]
        pf = os.path.join(run.dir, "steps", f"{run.seq:03d}-{sid}.prompt.md")
        open(pf, "w").write("\n".join(parts))
        session = run.sessions.setdefault(sid, "ses_wf" + re.sub(r"\W", "", run.id)[-10:] + re.sub(r"\W", "", sid)[:20])
        e["session"] = session; run.save()
        cmd = [_engine.AGENTS_SH, "run", "-m", model, *(["-E", eng] if eng else []), "-t", "ro", "-d", run.workdir, "-s", session, "-T", f"{run.doc.get('name','wf')}/{sid}" + (f"#{loop['i']}" if loop else "") + f"/{run.id}", pf]
        run.event("debug", "agent.cmd", " ".join(cmd), sid)
        code, out, err = run.turn(cmd, run.workdir, st.get("timeout", _engine.DEFAULT_TIMEOUT), sid)
        cost = count_turn(run, e, sid, session, err, code)
        data = {"code": code, "err": err, "cost": cost, "session": session, "model": model}
        if code != 0: return StepResult("failed", text=out, data=data)
        hits = [w for w in words if _plain(w) == _plain(out)]
        if len(hits) == 1: return StepResult(hits[0], text=out, data=data)
        why = f"the reply was not one of: {', '.join(words)} ({' '.join(out.split())[:200]})"
        return StepResult("failed", text=out, data={**data, "err": why, "code": 1})
