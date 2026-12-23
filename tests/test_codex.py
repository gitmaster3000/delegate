"""The third engine, Codex, run through the engine command. Nothing starts a real engine: tests/fake_engine.py answers as the
real `runtime run codex` does (an empty result text, running token totals on resume)."""
import json, os, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder, never the real one)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, os.path.join(ROOT, "skills", "delegating-to-cheap-models"))
import engine  # noqa: E402
import engines  # noqa: E402
import native  # noqa: E402
import test_native as N  # noqa: E402

ASTRA = "gpt-6.3-astra"


def not_openai(m): return f'Codex only runs OpenAI models; "{m}" is not one. Pick a Codex model (for example {ASTRA}), or choose another engine.'


class Registry(unittest.TestCase):
    def test_codex_is_listed_in_plain_words_and_says_it_has_full_access(self):
        e = engines.ENGINES["codex"]
        self.assertEqual(e["label"], "Codex: OpenAI's coding agent, your own Codex sign-in (runs with full access)")
        self.assertIn("Codex runs with full access", e["note"])

    def test_any_openai_model_name_passes_and_other_engines_names_are_refused(self):
        for m in (ASTRA, "gpt-9-new", "o5", ""): self.assertEqual(engines.refusal("codex", m), "", m)
        for m in ("sonnet", "claude-opus-5-5", "flash", "opus-api", "openrouter/openai/gpt-5"):
            self.assertEqual(engines.refusal("codex", m), not_openai(m), m)

    def test_the_catalog_takes_the_codex_models_it_is_given(self):
        with mock.patch.dict(os.environ, {"DELEGATE_ENGINE_BIN": os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_engine.py")}):
            cat = {e["id"]: e for e in engines.catalog(["flash"], codex=[ASTRA])}
        self.assertEqual((cat["codex"]["models"], cat["codex"]["needs_model"], cat["opencode"]["needs_model"]), ([ASTRA], True, False))

    def test_a_codex_run_is_subscription_use_not_money(self):
        self.assertTrue(engine.subscription_model(ASTRA, "codex"))


class Codex(N.Fixture):
    def codex(self, prompt="hello", model=ASTRA, tier="rw", session="ses_c", agent=None, env=None):
        pf = os.path.join(self.tmp, "prompt.md"); open(pf, "w").write(prompt)
        a = ["run", "-E", "codex", "-m", model, "-t", tier, "-d", self.work, "-s", session, "-T", "a title"]
        return self.native(*a, *(["-a", agent] if agent else []), pf, env=env)

    def chat(self, session="ses_c"):
        return list(reversed(json.loads(self.native("messages", session).stdout)["data"]))

    def texts(self, session="ses_c"): return [p.get("text") for m in self.chat(session) for p in m["content"] if p["type"] == "text"]

    def turns(self):
        return [json.loads(l) for l in open(os.path.join(self.state, "native", "turns.jsonl"))]

    def test_it_runs_codex_with_only_what_codex_takes_and_shows_its_answer(self):
        self.add_agent("helper", "Be brief.", tier="ro"); self.add_connector()
        r = self.codex(agent="helper--on-notes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "answer to: hello")   # the result line carries no text for codex: it is read from the events
        (c,) = self.calls()
        self.assertEqual((c["provider"], c["opts"]["--model"], c["opts"]["--access"]), ("codex", ASTRA, "rw"))
        self.assertEqual((c["system"], sorted(c["mcp"] and json.loads(c["mcp"])["mcpServers"])), ("Be brief.", ["notes"]))
        self.assertEqual((c["deny"], c["engine_args"], "--mcp-strict" in c["opts"]), ([], [], False))
        self.assertIn(f"model=codex/{ASTRA}", self.agents_line(r))
        self.assertIn("answer to: hello", self.texts())

    def test_a_read_only_step_runs_with_full_access_and_says_so_once(self):
        self.assertEqual(self.codex(tier="ro").returncode, 0)
        self.assertEqual(self.codex("again", tier="sh").returncode, 0)
        self.assertEqual([c["opts"]["--access"] for c in self.calls()], ["rw", "rw"])
        said = [t for t in self.texts() if t and t.startswith("Codex runs with full access")]
        self.assertEqual(said, ["Codex runs with full access: this step asked for less, but Codex can edit files and run commands."])
        self.codex(tier="rw", session="ses_w")
        self.assertFalse([t for t in self.texts("ses_w") if t and t.startswith("Codex runs with full access")])

    def test_it_resumes_the_thread_and_counts_only_what_the_new_turn_used(self):
        self.codex(); self.codex("more")
        sid = json.load(open(os.path.join(self.state, "native", "ses_c", "state.json")))["session_id"]
        self.assertEqual([c["opts"].get("--resume") for c in self.calls()], [None, sid])
        self.assertEqual([(t["input"], t["output"], t["cost_usd"]) for t in self.turns()], [(10, 5, 0.0), (15, 4, 0.0)])
        totals = json.load(open(os.path.join(self.state, "native", "ses_c", "state.json")))["totals"]
        self.assertEqual((totals["input"], totals["output"]), (25, 9))

    def test_an_error_is_shown_without_the_engines_log_noise(self):
        r = self.codex(env={"FAKE_EXIT": "1", "FAKE_ERROR": "The model is not supported.\n\nReading additional input from stdin.\nERROR rmcp: AuthRequired"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("[agents] error: The model is not supported.", r.stderr.splitlines())
        self.assertNotIn("rmcp", r.stderr)

    def test_the_refusals_name_codex(self):
        for env, line in (({"DELEGATE_ENGINE_BIN": os.path.join(self.tmp, "absent")}, "Codex needs the absent command, and it was not found. Install it or set DELEGATE_ENGINE_BIN, or choose the OpenCode engine."),
                          ({"FAKE_NO_CODEX": "1"}, "Codex is not available: fake_engine.py is installed but does not offer Codex. Install or update Codex, or choose the OpenCode engine.")):
            r = self.codex(env=env, session="ses_r" + str(len(line)))
            self.assertEqual(r.returncode, 1, r.stderr); self.assertIn("[agents] " + line, r.stderr.splitlines())
        self.assertIn("[agents] " + not_openai("sonnet"), self.codex(model="sonnet", session="ses_m").stderr.splitlines())
        self.assertEqual(self.calls(), [])

    def test_a_chat_keeps_the_engine_it_started_on(self):
        self.codex(); self.run_turn(session="ses_cc")
        r = self.run_turn(session="ses_c")
        self.assertIn("[agents] This chat already runs on Codex, and its memory stays there. Start a new chat to use Claude Code.", r.stderr.splitlines())
        r = self.codex(session="ses_cc")
        self.assertIn("[agents] This chat already runs on Claude Code, and its memory stays there. Start a new chat to use Codex.", r.stderr.splitlines())
        self.assertEqual(len(self.calls()), 2)

    def test_codex_use_has_a_budget_of_its_own(self):
        budget = os.path.join(ROOT, "skills", "delegating-to-cheap-models", "budget.json")
        self.addCleanup(lambda: os.path.exists(budget) and os.remove(budget))
        self.codex(); self.run_turn(session="ses_k")
        json.dump({"claude": {"window_tokens": 1}}, open(budget, "w"))
        self.assertEqual(self.codex(session="ses_d").returncode, 0)   # Claude's limit does not stop Codex
        json.dump({"codex": {"window_tokens": 1}}, open(budget, "w"))
        r = self.codex(session="ses_e"); self.assertEqual(r.returncode, 1); self.assertIn("[budget] not started", r.stderr)
        self.assertEqual(self.run_turn(session="ses_f").returncode, 0)   # and Codex's does not stop Claude
        with mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state}):
            self.assertEqual({r["bucket"] for r in native.rows(0)}, {"claude", "codex"})
            self.assertEqual({r["id"]: (r["provider"], r["engine"], r["billed"]) for r in native.runs(0)}["ses_c"], ("codex", "codex", 0))

    def test_the_codex_models_come_from_the_commands_own_list_and_are_kept(self):
        with mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state, "DELEGATE_ENGINE_BIN": N.FAKE, "FAKE_ENGINE_LOG": self.log}):
            self.assertEqual(native.codex_models(), [ASTRA, "gpt-6-sol"])
            self.assertEqual(native.codex_models(), [ASTRA, "gpt-6-sol"])
        self.assertEqual(len(self.calls("list")), 1)
        with mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state, "DELEGATE_ENGINE_BIN": os.path.join(self.tmp, "absent")}):
            self.assertEqual(native.codex_models(), [])


if __name__ == "__main__":
    unittest.main()
