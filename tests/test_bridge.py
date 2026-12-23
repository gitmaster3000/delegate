import io, json, os, struct, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)

bridge = engine = bridge_install = None


def setUpModule():
    # imported here, not at module import: engine reads DELEGATE_STATE when it is imported
    global bridge, engine, bridge_install
    import engine as e, bridge as b, bridge_install as bi
    engine, bridge, bridge_install = e, b, bi


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        p = mock.patch.object(engine, "STATE", self.tmp); p.start(); self.addCleanup(p.stop)


class Wire(Base):
    def test_read_write_roundtrip_length_prefix(self):
        buf = io.BytesIO()
        obj = {"type": "hello", "n": 3, "text": "hi \u2713"}
        bridge.write_message(buf, obj)
        raw = buf.getvalue()
        self.assertEqual(struct.unpack("<I", raw[:4])[0], len(raw) - 4)   # 4-byte little-endian length
        self.assertEqual(bridge.read_message(io.BytesIO(raw)), obj)
        # a second message follows the first on the same stream
        bridge.write_message(buf, {"type": "x"})
        buf.seek(0)
        self.assertEqual(bridge.read_message(buf), obj)
        self.assertEqual(bridge.read_message(buf), {"type": "x"})
        self.assertIsNone(bridge.read_message(buf))                       # end of stream

    def test_read_message_returns_none_on_short_input(self):
        self.assertIsNone(bridge.read_message(io.BytesIO(b"\x05\x00")))                    # fewer than 4 header bytes
        self.assertIsNone(bridge.read_message(io.BytesIO(struct.pack("<I", 10) + b"abc")))  # short body


class Handle(Base):
    def test_handle_hello(self):
        self.assertEqual(bridge.handle({"type": "hello"}).get("type"), "hello")

    def test_handle_stop_calls_stop_run(self):
        with mock.patch.object(engine, "stop_run", return_value={"stopped": True}) as m:
            r = bridge.handle({"type": "stop", "run_id": "r1"})
        m.assert_called_once_with("r1")
        self.assertTrue(r.get("stopped")); self.assertEqual(r.get("run_id"), "r1")

    def test_handle_chat_calls_message_run(self):
        with mock.patch.object(engine, "message_run", return_value={"sent": True}) as m:
            r = bridge.handle({"type": "chat", "run_id": "r2", "text": "hello agent"})
        m.assert_called_once_with("r2", "hello agent")
        self.assertTrue(r.get("sent")); self.assertEqual(r.get("run_id"), "r2")

    def test_handle_unknown_type_returns_error_not_crash(self):
        for msg in ({"type": "nope"}, {}, None):
            r = bridge.handle(msg)
            self.assertEqual(r.get("type"), "error", msg)
            self.assertIsInstance(r.get("error"), str)


class Outbox(Base):
    def test_notify_appends_json_lines(self):
        bridge.notify({"type": "agent_tab", "run_id": "r1"})
        bridge.notify({"type": "run_ended", "run_id": "r1"})
        p = bridge.outbox_path()
        self.assertEqual(p, os.path.join(self.tmp, "bridge", "outbox.jsonl"))
        lines = open(p).read().splitlines()
        self.assertEqual([json.loads(x) for x in lines],
                         [{"type": "agent_tab", "run_id": "r1"}, {"type": "run_ended", "run_id": "r1"}])

    def test_read_new_tails_only_new_lines(self):
        bridge.notify({"n": 1})
        p = bridge.outbox_path()
        msgs, pos = bridge.read_new(p, 0)
        self.assertEqual(msgs, [{"n": 1}])
        bridge.notify({"n": 2})
        more, pos = bridge.read_new(p, pos)
        self.assertEqual(more, [{"n": 2}])
        self.assertEqual(bridge.read_new(p, pos), ([], pos))

    def test_read_new_ignores_partial_line(self):
        p = bridge.outbox_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write('{"n": 1}\n{"n":')
        msgs, pos = bridge.read_new(p)
        self.assertEqual(msgs, [{"n": 1}])
        open(p, "a").write("2}\n")
        more, _ = bridge.read_new(p, pos)
        self.assertEqual(more, [{"n": 2}])

    def test_read_new_missing_file_is_empty(self):
        self.assertEqual(bridge.read_new(os.path.join(self.tmp, "nope.jsonl")), ([], 0))


class Install(unittest.TestCase):
    def test_install_writes_manifest_with_extension_id(self):
        home = tempfile.mkdtemp()
        path = bridge_install.install(home=home)
        self.assertEqual(path, os.path.join(home, "Library", "Application Support", "Google", "Chrome",
                                            "NativeMessagingHosts", "com.delegate.bridge.json"))
        man = json.load(open(path))
        self.assertEqual(man["name"], bridge_install.HOST_NAME)
        self.assertEqual(man["type"], "stdio")
        self.assertEqual(man["allowed_origins"], ["chrome-extension://" + bridge_install.EXTENSION_ID + "/"])
        # the host path is an executable launcher that runs the bridge
        self.assertTrue(os.path.isfile(man["path"]))
        self.assertTrue(os.access(man["path"], os.X_OK))
        self.assertIn("bridge.py", open(man["path"]).read())
        # the whitelisted id is the one the extension documents (extension/README.md)
        self.assertIn(bridge_install.EXTENSION_ID, open(os.path.join(os.path.dirname(HERE), "extension", "README.md")).read())

    def test_install_is_idempotent(self):
        home = tempfile.mkdtemp()
        first = bridge_install.install(home=home)
        second = bridge_install.install(home=home)
        self.assertEqual(first, second)
        self.assertEqual(json.load(open(second))["name"], bridge_install.HOST_NAME)


if __name__ == "__main__":
    unittest.main()
