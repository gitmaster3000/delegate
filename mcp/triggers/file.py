"""The `file` trigger kind: a file that appears in a folder and matches a pattern starts one run, once, after its size
and change time have stopped changing between two looks."""
import fnmatch, os
from datetime import datetime
from typing import Mapping

from .base import RunRequest
from .registry import register

HOLD = 600   # seconds a file whose start was refused waits before it is asked for again


@register
class FileTrigger:
    kind = "file"
    at_once = 3

    @classmethod
    def matches(cls, spec: Mapping) -> bool:
        return "file" in spec

    @classmethod
    def problems(cls, spec: Mapping) -> list[str]:
        f = spec["file"]
        if not isinstance(f, dict): return ["`file` must be a mapping with `folder` (and optionally `pattern` and `var`)"]
        errs = [f"unknown key `{k}` in `file` (allowed: folder, pattern, var)" for k in f if k not in ("folder", "pattern", "var")]
        if not isinstance(f.get("folder"), str) or not f["folder"].strip(): errs.append("`file.folder` is required (the folder to watch)")
        if "pattern" in f and (not isinstance(f["pattern"], str) or not f["pattern"].strip()): errs.append("`file.pattern` must be a non-empty string, like `*.xlsx`")
        if "var" in f and (not isinstance(f["var"], str) or not f["var"].isidentifier()): errs.append("`file.var` must be a var name (letters, digits and _)")
        return errs

    def __init__(self, spec: Mapping) -> None:
        f = spec["file"]
        self.folder = f["folder"]
        self.pattern = f.get("pattern") or "*"
        self.var = f.get("var") or "file"

    def text(self) -> str:
        return f"When a file like {self.pattern} arrives in {self.folder}"

    def files(self) -> dict[str, tuple[int, int]]:
        """Path -> (size, change time in ns) of every plain, not hidden file in the folder that fits the pattern."""
        folder = os.path.expanduser(self.folder)
        out = {}
        for name in (os.listdir(folder) if os.path.isdir(folder) else []):
            path = os.path.join(folder, name)
            if name.startswith(".") or not os.path.isfile(path) or not fnmatch.fnmatch(name, self.pattern): continue
            try: st = os.stat(path)
            except OSError: continue   # gone since the listing
            out[path] = (st.st_size, st.st_mtime_ns)
        return out

    def due(self, now: datetime, memory: dict, room: int) -> list[RunRequest]:
        """`memory`: `taken` path -> [size, change time] when its run was asked for; `seen` the same for the files not
        taken, from the last look; `held` path -> time before which a refused file is not asked for again. Every map
        keeps only files that are in the folder now, so it does not grow forever."""
        files = self.files()
        if not memory.get("armed"):   # the first look: what is there stays there
            memory.update(armed=True, taken={p: list(s) for p, s in files.items()}, seen={}, held={})
            return []
        old = memory.get("taken") or {}
        if isinstance(old, list): old = {p: list(files[p]) for p in old if p in files}   # saved before taken kept the size
        # a name that left and came back, or a file replaced under the same name, is a new file
        taken = {p: s for p, s in old.items() if p in files and list(files[p]) == s}
        held = {p: t for p, t in (memory.get("held") or {}).items() if p in files and t > now.timestamp()}
        seen = memory.get("seen", {})
        ready = [p for p in files if p not in taken and p not in held and seen.get(p) == list(files[p])]
        ready = sorted(ready, key=lambda p: (files[p][1], p))
        go, over = ready[:max(0, room)], ready[max(0, room):]
        taken.update({p: list(files[p]) for p in go})
        memory.update(taken=taken, held=held, seen={p: list(files[p]) for p in files if p not in taken})
        return ([RunRequest({self.var: p}, f"file {os.path.basename(p)}") for p in go]
                + [RunRequest({self.var: p}, f"file {os.path.basename(p)}", skipped=True) for p in over])

    def refused(self, memory: dict, req: RunRequest, now: datetime) -> None:
        """A refused file is not taken: it is asked for again after ten minutes, if it is still there unchanged."""
        p = req.vars[self.var]
        stat = memory.get("taken", {}).pop(p, None)
        if stat is not None: memory.setdefault("seen", {})[p] = stat
        memory.setdefault("held", {})[p] = now.timestamp() + HOLD
