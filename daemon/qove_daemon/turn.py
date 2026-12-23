"""One turn: start the engine, pass its events on as they come, and end everything it started when asked to stop or when the
program that started us is gone."""
import json, os, queue, signal, subprocess, threading, time
from dataclasses import dataclass

from .engines import Outcome

GRACE = 3.0          # seconds between asking the engine to stop and ending it, and to wait for output after it has exited
LOST = "No conversation found with session ID"


@dataclass
class Turn:
    prompt: str
    folder: str
    model: str = ""
    resume: str = ""
    access: str = "rw"
    system: str = ""
    mcp_config: str = ""      # path of a JSON file {"mcpServers": {...}}
    mcp_strict: bool = False
    engine_args: tuple = ()
    deny_tools: tuple = ()


class Runner:
    def __init__(self, engine, path, on_event, raw_log=""):
        self.engine, self.path, self.on_event, self.raw_log = engine, path, on_event, raw_log
        self.child, self.stopped = None, False

    def _signal(self, sig):
        try: os.killpg(self.child.pid, sig)
        except (ProcessLookupError, PermissionError): pass

    def stop(self, *_):
        """Ask the engine and everything it started to end, and end what is left a little later."""
        first, self.stopped = not self.stopped, True
        if self.child and first:
            self._signal(signal.SIGTERM)
            t = threading.Timer(GRACE, self._signal, (signal.SIGKILL,)); t.daemon = True; t.start()

    def _watch_caller(self):
        caller = os.getppid()
        while os.getppid() == caller: time.sleep(1)
        self.stop()

    def run(self, turn):
        """(Outcome, whether the session to resume was gone and a new one was started)."""
        signal.signal(signal.SIGTERM, self.stop); signal.signal(signal.SIGINT, self.stop)
        threading.Thread(target=self._watch_caller, daemon=True).start()
        out = self._once(turn)
        if not (turn.resume and not out.ok and LOST in out.error) or self.stopped: return out, False
        turn.resume = ""
        return self._once(turn), True

    def _once(self, turn):
        out = Outcome()
        self.child = child = subprocess.Popen(
            [self.path, *self.engine.arguments(turn)], cwd=turn.folder, env={**os.environ, **self.engine.environment(turn)},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)   # its own group, so a stop reaches all of it
        if self.stopped: self._signal(signal.SIGTERM)       # a stop that came while it was starting
        lines, complaints = queue.Queue(), []
        for work in (lambda: self._give(turn), lambda: self._take(lines), lambda: complaints.extend(child.stderr)):
            threading.Thread(target=work, daemon=True).start()
        announced, raw = "", open(self.raw_log, "ab", buffering=0) if self.raw_log else None
        try:
            for line in self._until_done(lines):
                if raw: raw.write(line)
                try: said = json.loads(line)
                except ValueError: continue
                if not isinstance(said, dict): continue
                events = self.engine.read(said, out)
                if out.session and out.session != announced:
                    announced = out.session; self.on_event({"type": "session", "session_id": announced})
                for e in events: self.on_event(e)
        finally:
            if raw: raw.close()
        code = child.wait()
        if self.stopped: self._signal(signal.SIGKILL)       # whatever ignored the first request
        if out.finished and out.ok and code == 0: return out
        out.ok = False
        why = b"".join(complaints).decode("utf-8", "replace").strip()[-4000:]
        if self.stopped: out.error = "The turn was stopped."
        elif not out.error: out.error = why or f"{self.engine.name} ended without an answer (exit code {code})."
        elif why and why not in out.error: out.error += f"\n\n{why}"
        return out

    def _give(self, turn):
        try:
            self.child.stdin.write(self.engine.prompt(turn).encode()); self.child.stdin.close()
        except OSError: pass        # it exited before it read the prompt: its own message says why

    def _take(self, lines):
        for line in self.child.stdout: lines.put(line)
        lines.put(None)

    def _until_done(self, lines):
        """Lines until the output ends, or until the engine has exited and only something it left behind still holds the output open."""
        while True:
            try: line = lines.get(timeout=GRACE)
            except queue.Empty:
                if self.child.poll() is None: continue
                return
            if line is None: return
            yield line
