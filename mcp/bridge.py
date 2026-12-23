#!/usr/bin/env python3
"""Native-messaging host between the Delegate Chrome extension and the plugin.

Chrome starts this process and speaks its native-messaging wire format on stdin/stdout: a 4-byte little-endian
length followed by that many bytes of UTF-8 JSON, in both directions. The host stays thin: it translates
extension messages (hello / stop / chat) into engine calls, and forwards host -> extension messages that other
plugin processes drop in the outbox ($DELEGATE_STATE/bridge/outbox.jsonl). A background thread tails the outbox
so a long run can push `agent_tab` / `run_ended` to the extension without the extension asking. Nothing but
protocol frames is ever written to stdout (engine logs go to a file), so the channel cannot be corrupted.

Reads engine.STATE at call time, so tests can point it at a temp dir."""
import json, os, struct, sys, threading

import engine

HOST_NAME = "com.delegate.bridge"
POLL = 0.2


def outbox_path():
    return os.path.join(engine.STATE, "bridge", "outbox.jsonl")


def notify(msg):
    """Queue one host -> extension message for the running host to forward. Appends one JSON line to the outbox;
    safe to call from any plugin process."""
    p = outbox_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a") as f:
        f.write(json.dumps(msg) + "\n")


def read_new(path, pos=0):
    """Read whole JSON lines appended to `path` since byte offset `pos`. Returns (messages, new_pos). A trailing
    partial line is left for next time; a missing file or a shrunk file reads from the start."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            if size < pos: pos = 0
            f.seek(pos)
            data = f.read()
    except OSError:
        return [], pos
    end = data.rfind(b"\n")
    if end < 0:
        return [], pos
    consumed = data[:end + 1]
    out = []
    for line in consumed.split(b"\n"):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line.decode("utf-8")))
        except ValueError:
            continue   # a junk line is skipped, never fatal
    return out, pos + len(consumed)


def read_message(stream):
    """Read one length-prefixed JSON message; None at end of stream or on a truncated frame."""
    head = stream.read(4)
    if len(head) < 4:
        return None
    n = struct.unpack("<I", head)[0]
    data = stream.read(n)
    if len(data) < n:
        return None
    return json.loads(data.decode("utf-8"))


def write_message(stream, obj):
    """Write one length-prefixed JSON message and flush, so Chrome sees it whole."""
    data = json.dumps(obj).encode("utf-8")
    stream.write(struct.pack("<I", len(data)))
    stream.write(data)
    stream.flush()


def handle(msg):
    """Translate one extension message into the reply it gets back. Pure apart from the engine calls."""
    typ = (msg or {}).get("type")
    if typ == "hello":
        return {"type": "hello", "host": HOST_NAME}
    if typ == "stop":
        return {"type": "stop", "run_id": msg.get("run_id"), **(engine.stop_run(msg.get("run_id")) or {})}
    if typ == "chat":
        return {"type": "chat", "run_id": msg.get("run_id"), **(engine.message_run(msg.get("run_id"), msg.get("text", "")) or {})}
    return {"type": "error", "error": f"unknown message type: {typ!r}"}


def _start_pos(path):
    """Where to start tailing: the end of an existing outbox, so old messages are not replayed on a fresh host."""
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def main():
    out, lock = sys.stdout.buffer, threading.Lock()

    def send(obj):
        with lock:
            write_message(out, obj)

    pos = _start_pos(outbox_path())
    stop = threading.Event()

    def tail():
        nonlocal pos
        while not stop.is_set():
            try:
                msgs, pos = read_new(outbox_path(), pos)
                for m in msgs: send(m)
            except Exception:
                pass
            stop.wait(POLL)

    threading.Thread(target=tail, daemon=True).start()
    try:
        while True:
            msg = read_message(sys.stdin.buffer)
            if msg is None:
                break
            try:
                reply = handle(msg)
            except Exception as e:
                reply = {"type": "error", "error": str(e)}
            send(reply)
    except Exception:
        pass
    finally:
        stop.set()


if __name__ == "__main__":
    main()
