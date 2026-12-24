import http.server, json, os, sys, threading, time, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401
import engine, questions, stats, cards  # noqa: E402,E401
from test_chain import run, save  # noqa: E402

ASKS = "I looked around.\n\nQUESTION FOR THE CALLER: Red or blue?\nBlue is cheaper."
WF = "steps:\n - id: paint\n   agent: {model: flash, tier: ro}\n   prompt: paint {{run.id}}\n"


def replies(**files):
    d = _env.tempfile.mkdtemp()
    for name, text in files.items():
        with open(os.path.join(d, name.replace("_", ".")), "w") as f: f.write(text)
    return d


def when_asked(do, found):
    """Wait in the background for the first open question of any run, keep it in `found`, then `do(question)`."""
    def look():
        for _ in range(400):
            for q in questions.everywhere():
                if q["kind"] == "agent" and q["question"] not in [f["question"] for f in found]:
                    found.append(q); do(q); return
            time.sleep(0.02)
    t = threading.Thread(target=look, daemon=True); t.start(); return t


class Base(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.environ.pop, "FAKE_REPLY_DIR", None)   # run() leaves what it was given in the environment
        for name, v in (("POLL", 0.02), ("WAIT_S", 8)):   # a test that goes wrong ends soon
            p = mock.patch.object(questions, name, v); p.start(); self.addCleanup(p.stop)


class Reading(unittest.TestCase):
    def test_only_a_marked_line_is_a_question(self):
        self.assertEqual(questions.in_reply(ASKS), "Red or blue?\nBlue is cheaper.")
        self.assertEqual(questions.in_reply("**QUESTION FOR THE CALLER:** Which one?"), "Which one?")
        self.assertEqual(questions.in_reply("QUESTION FOR THE CALLER: a?\nQUESTION FOR THE CALLER: b?"), "b?")
        for text in ("All done. Any questions?", "I had no QUESTION FOR THE CALLER: none", "", None): self.assertEqual(questions.in_reply(text), "")

    def test_the_contract_itself_is_not_a_question(self):
        self.assertIn(questions.MARK, engine.TURN_CONTRACT)
        self.assertEqual(questions.in_reply("I was told:\n" + engine.TURN_CONTRACT + "paint it"), "")
        self.assertNotIn("nobody answers", engine.TURN_CONTRACT)


class Asking(Base):
    def test_the_answer_is_the_next_turn_of_the_same_chat(self):
        found, seen = [], {}
        def reply(q):
            old = {"": {}, q["run_id"]: {"stamp": 0, "status": "running", "retries": 0, "again": 0, "asks": []}}; seen["watch"] = stats.changes(old)
            seen["wait"] = stats.wait(q["run_id"], 1); seen["card"] = cards.card(q["run_id"], "http://x/")
            seen["attention"] = [a["why"] for a in stats.attention() if a["run_id"] == q["run_id"]]
            seen["sent"] = engine.message_run(q["run_id"], "Blue"); seen["again"] = questions.answer(q["run_id"], "paint", 1, "Red")
        t = when_asked(reply, found)
        r, events, calls = run(WF, env={"FAKE_REPLY_DIR": replies(paint=ASKS, paint_2="Painted it blue.")}); t.join(5)
        self.assertEqual(r.state["status"], "passed"); self.assertEqual(r.out["paint"], "Painted it blue.")
        self.assertEqual(len(calls), 2); self.assertEqual(calls[0].split("|")[1], calls[1].split("|")[1])   # one session
        answers = [f for f in os.listdir(os.path.join(r.dir, "steps")) if f.endswith(".answer.md")]
        self.assertEqual(open(os.path.join(r.dir, "steps", answers[0])).read(), "Blue")
        self.assertEqual(seen["wait"]["questions"][0]["question"], "Red or blue?\nBlue is cheaper.")
        self.assertIn("workflow_message", seen["wait"]["questions"][0]["do"])
        self.assertEqual(seen["card"]["status"], "waiting"); self.assertEqual(len(seen["card"]["questions"]), 1)
        self.assertTrue(seen["attention"][0].startswith("an agent asks: Red or blue?"))
        self.assertTrue(any(l.startswith("an agent asks:") for l in seen["watch"]), seen["watch"])
        self.assertTrue(seen["sent"]["sent"]); self.assertFalse(seen["again"])                              # the first answer counts
        self.assertAlmostEqual(r.index["paint"]["cost_usd"], 0.01, places=4)                                # a session's total is counted once
        self.assertNotIn("asking", r.index["paint"]); self.assertEqual(questions.open_questions(r.id), [])

    def test_nobody_answers_the_agent_decides(self):
        with mock.patch.object(questions, "WAIT_S", 0.05):
            r, events, calls = run(WF, env={"FAKE_REPLY_DIR": replies(paint=ASKS, paint_2="Took red.")})
        self.assertEqual(r.out["paint"], "Took red.")
        self.assertTrue(any(e["event"] == "step.question.unanswered" for e in events))

    def test_an_agent_that_keeps_asking_is_ended(self):
        with mock.patch.object(questions, "WAIT_S", 0):
            r, events, calls = run(WF, env={"FAKE_REPLY_DIR": replies(paint=ASKS)})
        self.assertEqual(r.state["status"], "passed"); self.assertEqual(len(calls), questions.MAX_PER_TURN + 2)

    def test_a_stop_ends_the_wait(self):
        found, live = [], []
        real = questions.ask
        def ask(r, sid, q): live.append(r); return real(r, sid, q)
        with mock.patch.object(questions, "ask", ask):
            t = when_asked(lambda q: setattr(live[0], "stopping", True), found)
            r, events, calls = run(WF, env={"FAKE_REPLY_DIR": replies(paint=ASKS)}); t.join(5)
        self.assertEqual(r.state["status"], "stopped"); self.assertEqual(len(calls), 1)

    def test_a_question_in_a_child_run_shows_on_its_top_run(self):
        save("asks-child", WF); found, sent = [], []
        t = when_asked(lambda q: sent.append(engine.message_run(q["top"], "Blue")), found)
        with mock.patch.object(engine, "CHILD_POLL", 0.05):
            r, events, calls = run("steps:\n - id: kid\n   workflow: asks-child\n", env={"FAKE_REPLY_DIR": replies(paint=ASKS, paint_2="Painted.")}); t.join(5)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(found[0]["top"], r.id); self.assertNotEqual(found[0]["run_id"], r.id)
        self.assertTrue(sent[0]["sent"]); self.assertEqual(sent[0]["run_id"], found[0]["run_id"])


class NeedsYou(Base):
    """The skill every run's agents get, and what a question brings along."""
    def test_a_task_can_ask_too_unless_nobody_watches_it(self):
        for asks in (True, False):
            with mock.patch.object(engine, "_spawn", return_value=1): rid = engine.start_task("paint the garden fence please", workdir=_env.TMP, asks=asks)["run_id"]
            found, os.environ["FAKE_REPLY"] = [], ASKS
            t = when_asked(lambda q: (os.environ.update(FAKE_REPLY="Painted."), engine.message_run(q["run_id"], "Blue")), found) if asks else None
            try: r = engine.Run(rid); r.execute()
            finally: os.environ.pop("FAKE_REPLY", None)
            if t: t.join(5)
            self.assertEqual(r.state["status"], "passed"); self.assertEqual(bool(found), asks)
            shown = engine.step_prompts(rid)["do"]
            self.assertEqual(shown["text"], "paint the garden fence please"); self.assertEqual(shown["added"], engine.NEEDS_YOU if asks else "")
            if asks: self.assertEqual((found[0]["run_id"] == rid, found[0]["about"]), (True, "paint the garden fence please"))

    def test_the_rules_ask_for_one_message_with_background(self):
        for words in ("one message", "Background:", "If I hear nothing:", "recommend"): self.assertIn(words, engine.NEEDS_YOU)
        self.assertNotIn("\n\n", engine.NEEDS_YOU)   # one paragraph: that is how the page tells it from the prompt


class Callback(Base):
    def test_the_address_gets_the_question_and_may_answer_at_once(self):
        got = []
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200); self.end_headers(); self.wfile.write(b'{"answer": "Blue"}')
        srv = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        real = engine.new_run
        def new_run(*a, **k): return real(*a, **{**k, "extra": {**(k.get("extra") or {}), "callback": f"http://127.0.0.1:{srv.server_port}/q"}})
        with mock.patch.object(engine, "new_run", new_run):
            r, events, calls = run(WF, env={"FAKE_REPLY_DIR": replies(paint=ASKS, paint_2="Painted.")})
            self.assertEqual(r.out["paint"], "Painted."); self.assertEqual((got[0]["step"], got[0]["kind"]), ("paint", "agent"))
            r, events, calls = run("steps:\n - id: pick\n   person: Which?\n   signals: [a, b]\n")
        self.assertEqual(r.state["status"], "waiting"); self.assertEqual((got[1]["kind"], got[1]["signals"]), ("person", ["a", "b"]))
        self.assertEqual(questions.open_questions(r.id)[0]["signals"], ["a", "b"])

    def test_only_an_address_on_this_computer(self):
        for ok in ("http://127.0.0.1:8000/q", "http://localhost/q"): self.assertEqual(questions.callback_error(ok), "")
        for bad in ("https://example.com/q", "http://example.com/", "http://127.0.0.1.example.com/", "http://a@localhost/", "file:///etc/hosts", "x"): self.assertTrue(questions.callback_error(bad), bad)
        save("cb", WF); self.assertFalse(engine.start_run("cb", {}, _env.TMP, callback="http://example.com/")["started"])


class ThePage(Base):
    def test_a_step_shows_the_prompt_it_was_given(self):
        r, events, calls = run(WF)
        self.assertEqual(engine.step_prompts(r.id), {"paint": {"text": f"paint {r.id}", "added": engine.TURN_CONTRACT.strip()}})


if __name__ == "__main__": unittest.main()
