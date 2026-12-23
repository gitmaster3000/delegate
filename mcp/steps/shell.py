"""The `shell` step kind: runs a command in the run's workdir."""
import re
from typing import Any, Mapping

from .base import StepResult
from .registry import register

SIGNAL_LINE = re.compile(r"^SIGNAL:\s*(.+?)\s*$")


@register
class ShellStep:
    kind = "shell"

    @classmethod
    def matches(cls, st: Mapping[str, Any]) -> bool:
        return "shell" in st

    def run(self, run: Any, st: Mapping[str, Any], loop: Mapping[str, Any] | None) -> StepResult:
        import engine as _engine
        sid = st["id"]
        cwd = run.render(st["dir"], loop) if st.get("dir") else run.workdir
        timeout = st.get("timeout", _engine.DEFAULT_TIMEOUT)
        cmdline = run.render(st["shell"], loop)
        run.event("debug", "shell.cmd", cmdline, sid)
        code, out, err = run.sh(["/bin/bash", "-c", cmdline], cwd, timeout)
        lines = out.splitlines()
        m = SIGNAL_LINE.match(lines[-1]) if lines else None
        if not m:
            return StepResult("done" if code == 0 else "failed", text=out, data={"code": code, "err": err})
        word, out = m.group(1), "\n".join(lines[:-1])
        allowed = st.get("signals") or ["done", "failed"]
        if word not in allowed:
            msg = f"signal '{word}' is not one of this step's signals ({', '.join(allowed)})"
            return StepResult("failed", text=out, data={"code": code, "err": (err + "\n" if err.strip() else "") + msg})
        return StepResult(word, text=out, data={"code": code, "err": err})
