import http.client, json, os, sys, tempfile, threading, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "skills", "delegating-to-cheap-models"))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)

report = engine = caps = browser = recommend = None


def setUpModule():
    # imported here, not at module import: test_workflow sets DELEGATE_STATE before it imports engine
    global report, engine, caps, browser, recommend
    import engine as e, capabilities as c, browser as b, recommend as r, report as rep
    engine, caps, browser, recommend, report = e, c, b, r, rep


class Base(unittest.TestCase):
    def setUp(self):
        engine.app_log()   # bind the logger to the shared state before STATE is patched, so later tests find delegate.log
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, "state"); os.makedirs(self.state, exist_ok=True)
        for name, val in (("STATE", self.state), ("RUNS", os.path.join(self.state, "runs"))):
            p = mock.patch.object(engine, name, val); p.start(); self.addCleanup(p.stop)

    def api(self, method, path, body=None, query=None):
        raw = json.dumps(body).encode() if body is not None else None
        return report.api(method, path, query or {}, raw)

    def chrome(self, profiles=None):
        """A temp Chrome dir with a Local State file, so no test reads the real home folder."""
        d = os.path.join(self.tmp, "chrome"); os.makedirs(d, exist_ok=True)
        json.dump({"profile": {"info_cache": profiles or {}}}, open(os.path.join(d, "Local State"), "w"))
        p = mock.patch.object(browser, "CHROME_DIR", d); p.start(); self.addCleanup(p.stop)


class Caps(Base):
    def test_caps_get_returns_defaults(self):
        self.chrome()
        status, obj = self.api("GET", "/wf/caps")
        self.assertEqual(status, 200)
        self.assertEqual(obj["base"], {})
        self.assertFalse(obj["proposals_enabled"])
        self.assertIn("servers", obj)
        self.assertIn("profiles", obj)

    def test_caps_profiles_has_delegate_first(self):
        self.chrome({"Profile 1": {"name": "Work"}})
        status, obj = self.api("GET", "/wf/caps")
        self.assertEqual(status, 200)
        self.assertEqual(obj["profiles"][0]["id"], "delegate")
        self.assertIn("Profile 1", [p["id"] for p in obj["profiles"]])

    def test_caps_post_validates_and_saves(self):
        self.chrome()
        c = caps.load()
        c["connectors"] = [{"name": "github", "command": ["gh-mcp"], "url": None, "env": {}, "available": True}]
        status, obj = self.api("POST", "/wf/caps", c)
        self.assertEqual(status, 200)
        self.assertEqual(caps.load()["connectors"][0]["name"], "github")

    def test_caps_post_bad_connector_returns_400_with_reason(self):
        c = caps.load()
        c["connectors"] = [{"name": "bad", "command": ["x"], "url": "https://y", "env": {}, "available": True}]
        status, obj = self.api("POST", "/wf/caps", c)
        self.assertEqual(status, 400)
        self.assertIn("command or url", obj["error"])

    def test_bad_json_body_returns_400(self):
        status, obj = report.api("POST", "/wf/caps", {}, b"{not json")
        self.assertEqual(status, 400)
        self.assertIn("error", obj)


class Secrets(Base):
    def test_set_list_delete_round_trip(self):
        status, obj = self.api("POST", "/wf/secrets/set", {"name": "GITHUB_TOKEN", "value": "ghp_x", "description": "GitHub PAT"})
        self.assertEqual(status, 200)
        self.assertEqual(obj["secrets"], [{"name": "GITHUB_TOKEN", "description": "GitHub PAT", "set": True, "used_by": []}])
        status, obj = self.api("GET", "/wf/secrets")
        self.assertEqual(status, 200)
        self.assertEqual(obj["secrets"][0]["name"], "GITHUB_TOKEN")
        self.assertTrue(obj["secrets"][0]["set"])
        status, obj = self.api("POST", "/wf/secrets/delete", {"name": "GITHUB_TOKEN"})
        self.assertEqual(status, 200)
        self.assertEqual(obj["secrets"], [])
        self.assertEqual(self.api("GET", "/wf/secrets"), (200, {"secrets": []}))

    def test_set_response_and_get_never_contain_the_value(self):
        value = "s3cr3t-value-xyz"
        status, obj = self.api("POST", "/wf/secrets/set", {"name": "API_KEY", "value": value, "description": "d"})
        self.assertEqual(status, 200)
        self.assertNotIn(value, json.dumps(obj))
        status, got = self.api("GET", "/wf/secrets")
        self.assertEqual(status, 200)
        self.assertNotIn(value, json.dumps(got))

    def test_bad_name_returns_400(self):
        status, obj = self.api("POST", "/wf/secrets/set", {"name": "github", "value": "x"})
        self.assertEqual(status, 400)
        self.assertIn("capital letter", obj["error"])

    def test_empty_value_returns_400(self):
        status, obj = self.api("POST", "/wf/secrets/set", {"name": "API_KEY", "value": ""})
        self.assertEqual(status, 400)
        self.assertIn("non-empty", obj["error"])


class Connectors(Base):
    def conn(self, name="github", **over):
        c = {"name": name, "command": ["gh-mcp"], "url": None, "env": {}, "available": True, "secrets": []}
        c.update(over); return c

    def test_save_adds_a_connector(self):
        status, obj = self.api("POST", "/wf/connectors/save", {"connector": self.conn()})
        self.assertEqual(status, 200)
        self.assertEqual([c["name"] for c in obj["connectors"]], ["github"])
        self.assertEqual(caps.load()["connectors"][0]["name"], "github")

    def test_save_replaces_a_connector_by_name(self):
        self.api("POST", "/wf/connectors/save", {"connector": self.conn()})
        status, obj = self.api("POST", "/wf/connectors/save", {"connector": self.conn(command=["other-mcp"])})
        self.assertEqual(status, 200)
        self.assertEqual(len(obj["connectors"]), 1)
        self.assertEqual(obj["connectors"][0]["command"], ["other-mcp"])

    def test_delete_removes_the_connector_and_its_base_entry(self):
        self.api("POST", "/wf/connectors/save", {"connector": self.conn()})
        c = caps.load(); c["base"] = {"github": "enabled"}; caps.save(c)
        status, obj = self.api("POST", "/wf/connectors/delete", {"name": "github"})
        self.assertEqual(status, 200)
        self.assertEqual(obj["connectors"], [])
        self.assertNotIn("github", caps.load()["base"])

    def test_url_connector_with_secrets_returns_400(self):
        status, obj = self.api("POST", "/wf/connectors/save",
                               {"connector": self.conn(name="slack", command=None, url="https://x.test/mcp", secrets=["SLACK_TOKEN"])})
        self.assertEqual(status, 400)
        self.assertIn("url connectors cannot use secrets", obj["error"])
        self.assertEqual(caps.load()["connectors"], [])

    def test_bad_connector_shape_returns_400(self):
        status, obj = self.api("POST", "/wf/connectors/save", {"connector": {"name": "bad", "command": ["x"], "url": "https://y"}})
        self.assertEqual(status, 400)
        self.assertIn("command or url", obj["error"])


class Prefs(Base):
    def test_use_git_defaults_on_and_toggles_off(self):
        self.assertTrue(engine.use_git())
        status, obj = self.api("POST", "/wf/prefs", {"use_git": False})
        self.assertEqual((status, obj), (200, {"use_git": False}))
        self.assertFalse(engine.use_git())
        self.assertIs(caps.load()["preferences"]["use_git"], False)

    def test_use_git_must_be_bool(self):
        status, obj = self.api("POST", "/wf/prefs", {"use_git": "off"})
        self.assertEqual(status, 400); self.assertIn("use_git", obj["error"])

    def test_configure_shows_use_git_toggle(self):
        self.api("POST", "/wf/prefs", {"use_git": False})
        with mock.patch.object(engine.subprocess, "run", side_effect=OSError):
            row = engine.settings()[0]["rows"][0]
        self.assertEqual((row["kind"], row["key"], row["value"]), ("toggle", "use_git", False))

    def test_each_pref_saved_and_read_back(self):
        for key, val in (("use_git", False), ("task_model", "sonnet"), ("reviewer", "opus"),
                         ("proposals_enabled", True), ("ui_port", 51000), ("ui_host", "127.0.0.1")):
            status, obj = self.api("POST", "/wf/prefs", {key: val})
            self.assertEqual((status, obj), (200, {key: val}), key)
        c = caps.load()
        self.assertIs(c["preferences"]["use_git"], False)
        self.assertEqual(c["preferences"]["defaults"], {"task_model": "sonnet", "reviewer": "opus"})
        self.assertTrue(c["proposals_enabled"])
        self.assertEqual(c["preferences"]["ui"], {"port": 51000, "host": "127.0.0.1"})

    def test_bad_pref_values_return_400(self):
        for key, val in (("use_git", "off"), ("task_model", ""), ("reviewer", 3), ("proposals_enabled", "yes"),
                         ("ui_port", 80), ("ui_port", "x"), ("ui_host", "example.com"), ("ui_host", "0.0.0.0"), ("nope", True)):
            status, obj = self.api("POST", "/wf/prefs", {key: val})
            self.assertEqual(status, 400, key)
            self.assertIn("error", obj)

    def test_config_honours_preferences_ui_port(self):
        saved = os.environ.pop("DELEGATE_UI_PORT", None)
        if saved is not None: self.addCleanup(lambda: os.environ.update(DELEGATE_UI_PORT=saved))
        self.api("POST", "/wf/prefs", {"ui_port": 51234})
        self.assertEqual(engine.config()["port"], 51234)

    def test_an_address_other_computers_could_reach_is_never_used(self):
        for host in ("0.0.0.0", "192.168.1.5", "::"):   # saved by an earlier version, or set by hand
            with mock.patch.dict(os.environ, {"DELEGATE_UI_HOST": host}): self.assertEqual(engine.config()["host"], "localhost", host)
        json.dump({"preferences": {"ui": {"host": "0.0.0.0"}}}, open(os.path.join(self.state, "capabilities.json"), "w"))
        self.assertEqual(engine.config()["host"], "localhost")

    def test_configure_shows_a_row_per_pref(self):
        self.chrome()
        self.api("POST", "/wf/prefs", {"ui_port": 51234, "ui_host": "127.0.0.1", "task_model": "sonnet"})
        with mock.patch.object(engine.subprocess, "run", side_effect=OSError):
            rows = engine.settings()[0]["rows"]
        by = {r.get("key"): r for r in rows}
        self.assertEqual(set(by), {"use_git", "task_model", "task_engine", "reviewer", "proposals_enabled", "ui_port", "ui_host"})
        self.assertEqual(by["task_engine"]["kind"], "select")   # the engine next to the task model, in plain words
        self.assertEqual([o["label"] for o in by["task_engine"]["options"]][0], "OpenCode: light start")
        self.assertEqual(by["task_engine"]["value"], "opencode")
        self.assertEqual(by["ui_port"]["kind"], "number")
        self.assertEqual(by["ui_host"]["kind"], "select")
        self.assertEqual(by["task_model"]["kind"], "select")
        self.assertIn("sonnet", by["task_model"]["options"])

    def test_configure_lists_kept_logins(self):
        self.chrome()
        d = os.path.join(self.state, "chrome-profile"); os.makedirs(d)
        open(os.path.join(d, "Cookies"), "w").write("x")
        with mock.patch.object(engine.subprocess, "run", side_effect=OSError):
            sections = engine.settings()
        logins = next(s for s in sections if s["title"] == "Website logins")
        self.assertIn("action", [r["kind"] for r in logins["rows"]])
        self.assertTrue(any(r.get("id") == "delegate" for r in logins["rows"]))

    def test_logins_clear_refuses_a_profile_outside_state(self):
        self.chrome({"Profile 1": {"name": "Work"}})
        outside = os.path.join(browser.CHROME_DIR, "Profile 1"); os.makedirs(outside)
        status, obj = self.api("POST", "/wf/logins/clear", {"id": "Profile 1"})
        self.assertEqual(status, 400)
        self.assertIn("state folder", obj["error"])
        self.assertTrue(os.path.isdir(outside))

    def test_logins_clear_deletes_a_kept_profile_under_state(self):
        self.chrome()
        d = os.path.join(self.state, "chrome-profile"); os.makedirs(d)
        open(os.path.join(d, "Cookies"), "w").write("x")
        status, obj = self.api("POST", "/wf/logins/clear", {"id": "delegate"})
        self.assertEqual(status, 200)
        self.assertFalse(os.path.exists(d))


class Health(Base):
    def test_health_get_returns_rows(self):
        rows = [{"id": "key", "ok": True, "what": "OpenRouter key", "fix": ""}]
        with mock.patch.object(engine, "health", return_value=rows) as m:
            status, obj = self.api("GET", "/wf/health")
        self.assertEqual(status, 200)
        self.assertEqual(obj["rows"], rows)
        self.assertTrue(m.called)

    def test_selftest_post_returns_the_result(self):
        res = {"ok": False, "steps": [{"name": "read title", "ok": False, "detail": "no browser"}]}
        with mock.patch.object(engine, "self_test", return_value=res) as m:
            status, obj = self.api("POST", "/wf/selftest")
        self.assertEqual((status, obj), (200, res))
        self.assertTrue(m.called)

    def test_key_post_never_returns_the_key(self):
        key = "sk-or-v1-abcdefghijklmnopqrstuvwx"
        p = mock.patch.object(engine, "PLUGIN", self.tmp); p.start(); self.addCleanup(p.stop)
        status, obj = self.api("POST", "/wf/key", {"key": key})
        self.assertEqual(status, 200)
        self.assertTrue(obj["ok"])
        self.assertIn("masked", obj)
        self.assertNotIn("key", obj)
        self.assertNotIn(key, json.dumps(obj))


class StepModels(Base):
    def test_stepmodel_post_stores_and_returns_the_picks(self):
        status, obj = self.api("POST", "/wf/stepmodel", {"workflow": "write-review", "step": "build", "model": "sonnet"})
        self.assertEqual(status, 200)
        self.assertEqual(obj["step_models"], {"build": "sonnet"})
        self.assertEqual(caps.step_models("write-review"), {"build": "sonnet"})

    def test_stepmodel_post_bad_name_returns_400(self):
        status, obj = self.api("POST", "/wf/stepmodel", {"workflow": "write-review", "step": "build", "model": "two words"})
        self.assertEqual(status, 400)
        self.assertIn("model", obj["error"])


class Task(Base):
    def test_task_post_starts_a_task(self):
        out = {"started": True, "run_id": "r1"}
        with mock.patch.object(engine, "start_task", return_value=out) as m:
            status, obj = self.api("POST", "/wf/task", {"task": "do x", "model": "flash", "tier": "ro", "capabilities": {}, "dir": "/tmp"})
        self.assertEqual((status, obj), (200, out))
        m.assert_called_once_with("do x", "flash", "ro", {}, "/tmp", engine=None)   # no engine named: the default

    def test_task_unknown_capability_returns_400_with_reason(self):
        status, obj = self.api("POST", "/wf/task", {"task": "x", "tier": "ro", "capabilities": {"nope": "enabled"}})
        self.assertEqual(status, 400)
        self.assertIn("unknown capability", obj["error"])

    def test_task_continue_post(self):
        out = {"continued": True, "run_id": "r1", "step": "do-2"}
        with mock.patch.object(engine, "continue_task", return_value=out) as m:
            status, obj = self.api("POST", "/wf/task/continue", {"run_id": "r1", "text": "more"})
        self.assertEqual((status, obj), (200, out))
        m.assert_called_once_with("r1", "more", None, engine=None)

    def test_task_save_as_workflow_post(self):
        with mock.patch.object(engine, "task_to_proposal", return_value="/tmp/proposals/my-task.yaml") as m:
            status, obj = self.api("POST", "/wf/task/save-as-workflow", {"run_id": "r1", "name": "my-task"})
        self.assertEqual(status, 200)
        self.assertEqual(obj["path"], "/tmp/proposals/my-task.yaml")
        m.assert_called_once_with("r1", "my-task")


class Proposals(Base):
    def prop(self, name, text):
        d = os.path.join(self.state, "proposals"); os.makedirs(d, exist_ok=True)
        p = os.path.join(d, name + ".yaml"); open(p, "w").write(engine.PROPOSAL_MARK + "\n" + text); return p

    def test_proposals_get_lists_user_started(self):
        self.prop("ghost", "name: ghost\nsteps:\n - id: a\n   shell: 'true'\n")
        status, obj = self.api("GET", "/wf/proposals")
        self.assertEqual(status, 200)
        self.assertEqual([p["name"] for p in obj["proposals"]], ["ghost"])

    def test_proposal_save_post(self):
        with mock.patch.object(engine, "save_proposal", return_value="/tmp/wf/x.yaml") as m:
            status, obj = self.api("POST", "/wf/proposal/save", {"name": "x"})
        self.assertEqual(status, 200)
        self.assertEqual(obj["path"], "/tmp/wf/x.yaml")
        m.assert_called_once_with("x")

    def test_proposal_reject_post(self):
        with mock.patch.object(engine, "reject_proposal") as m:
            status, obj = self.api("POST", "/wf/proposal/reject", {"name": "x"})
        self.assertEqual(status, 200)
        self.assertTrue(obj["ok"])
        m.assert_called_once_with("x")

    def test_save_proposal_bad_name_returns_400(self):
        with mock.patch.object(engine, "save_proposal", side_effect=ValueError("proposal name must be a-z, 0-9 and -")):
            status, obj = self.api("POST", "/wf/proposal/save", {"name": "../x"})
        self.assertEqual(status, 400)
        self.assertIn("proposal name", obj["error"])


class Recommend(Base):
    def test_recommend_get_returns_one_entry_per_job(self):
        status, obj = self.api("GET", "/wf/recommend")
        self.assertEqual(status, 200)
        self.assertIn("code", obj)
        self.assertIn("model", obj["code"])

    def test_recommend_post_saves_prefs_and_returns(self):
        prefs = {"priority": "cheap", "jobs": ["code"], "daily_budget_usd": 0.2, "private": False}
        status, obj = self.api("POST", "/wf/recommend", {"prefs": prefs, "overrides": {}})
        self.assertEqual(status, 200)
        self.assertEqual(obj["code"]["model"], "flash")
        self.assertEqual(caps.load()["preferences"]["priority"], "cheap")

    def test_recommend_override_wins_and_is_saved(self):
        status, obj = self.api("POST", "/wf/recommend", {"prefs": {"jobs": ["code"]}, "overrides": {"code": "sonnet"}})
        self.assertEqual(status, 200)
        self.assertEqual(obj["code"]["model"], "sonnet")
        status, again = self.api("GET", "/wf/recommend")
        self.assertEqual(again["code"]["model"], "sonnet")


class Bridge(Base):
    def run_state(self, **over):
        st = {"run_id": "r1", "status": "running", "name": "My run", "capabilities": {"enabled": ["browser_use"], "profile": "delegate", "source": {"browser_use": "run"}},
              "steps": [{"id": "do", "type": "agent", "model": "flash", "capabilities": ["browser_use"]}]}
        st.update(over); return st

    def test_bridge_session_shape(self):
        with mock.patch.object(engine, "run_state", return_value=self.run_state()), \
             mock.patch.object(engine, "transcript", return_value={"messages": [{"role": "assistant", "text": "hi", "tools": ["search"]}]}):
            status, obj = self.api("GET", "/bridge/session", query={"run_id": "r1"})
        self.assertEqual(status, 200)
        self.assertEqual(obj["run_id"], "r1")
        self.assertEqual(obj["status"], "running")
        self.assertEqual(obj["title"], "My run")
        self.assertEqual(obj["model"], "flash")
        self.assertEqual(obj["can_use"], ["Browser: on (Delegate profile)"])
        self.assertIsNone(obj["opencode_url"])
        self.assertEqual(obj["messages"][0]["role"], "assistant")
        self.assertEqual(obj["messages"][0]["text"], "hi")
        self.assertEqual(obj["messages"][0]["tools"], [{"name": "search", "summary": ""}])
        self.assertIn("at", obj["messages"][0])

    def test_bridge_session_unknown_run_returns_400(self):
        with mock.patch.object(engine, "run_state", side_effect=ValueError("unknown run_id 'x'")):
            status, obj = self.api("GET", "/bridge/session", query={"run_id": "x"})
        self.assertEqual(status, 400)
        self.assertIn("unknown run_id", obj["error"])


class RunBar(Base):
    """The bar on top of a run's own Chrome window: its data and its two links."""

    def run_st(self, **over):
        st = {"run_id": "20261112-093039-024a", "status": "running", "name": "quick-task", "current": "do", "started": 1000.0, "ended": None,
              "cost_usd": 0.0123, "steps": [{"id": "do", "type": "agent", "model": "flash", "session": "ses_wf1do1", "status": "running"}]}
        st.update(over); return st

    def bar(self, st, now=1125.0):
        with mock.patch.object(engine, "run_state", return_value=st), mock.patch.object(engine.time, "time", return_value=now), \
             mock.patch.object(engine, "config", return_value={"host": "localhost", "port": 51234}):
            return self.api("GET", "/bridge/bar", query={"run_id": st["run_id"]})

    def test_bar_of_a_running_run(self):
        status, obj = self.bar(self.run_st())
        self.assertEqual(status, 200)
        self.assertEqual(obj, {"run_id": "20261112-093039-024a", "short": "024a", "workflow": "quick-task", "step": "do", "model": "flash",
                               "status": "running", "live": True, "elapsed_s": 125, "cost_usd": 0.0123,
                               "run_url": "http://localhost:51234/#workflows/20261112-093039-024a",
                               "chat_url": "http://localhost:51234/#workflows/20261112-093039-024a/do"})

    def test_bar_of_a_finished_run_stops_the_clock(self):
        status, obj = self.bar(self.run_st(status="passed", current=None, ended=1060.0), now=9999.0)
        self.assertEqual((obj["status"], obj["live"], obj["elapsed_s"]), ("passed", False, 60))
        self.assertEqual(obj["step"], "do")                      # the last agent step that ran
        self.assertTrue(obj["chat_url"].endswith("#workflows/20261112-093039-024a/do"))

    def test_bar_before_any_agent_step_links_to_the_run(self):
        status, obj = self.bar(self.run_st(current=None, steps=[{"id": "do", "type": "agent", "model": "flash", "status": "pending"}]))
        self.assertEqual(obj["chat_url"], "http://localhost:51234/#workflows/20261112-093039-024a")
        self.assertEqual(obj["step"], "")

    def test_bar_unknown_run_returns_400(self):
        with mock.patch.object(engine, "run_state", side_effect=ValueError("unknown run_id 'x'")):
            status, obj = self.api("GET", "/bridge/bar", query={"run_id": "x"})
        self.assertEqual(status, 400)

    def test_open_sends_the_users_browser_to_the_run_or_the_chat(self):
        opened = []
        with mock.patch.object(engine, "run_state", return_value=self.run_st()), mock.patch.object(report.webbrowser, "open", side_effect=opened.append), \
             mock.patch.object(engine, "config", return_value={"host": "localhost", "port": 51234}):
            s1, o1 = self.api("POST", "/bridge/open", {"run_id": "20261112-093039-024a", "view": "run"})
            s2, o2 = self.api("POST", "/bridge/open", {"run_id": "20261112-093039-024a", "view": "chat"})
            s3, o3 = self.api("POST", "/bridge/open", {"run_id": "20261112-093039-024a", "view": "https://evil.test"})
        self.assertEqual((s1, s2, s3), (200, 200, 400))
        self.assertEqual(opened, ["http://localhost:51234/#workflows/20261112-093039-024a", "http://localhost:51234/#workflows/20261112-093039-024a/do"])


class ReadPath(Base):
    """The one read path the pane uses: the dashboard answers the run cards and a chat, each kept for a second."""

    def setUp(self):
        super().setUp()
        report._CACHE.clear()

    def test_cards_returns_them_and_keeps_the_answer_for_a_second(self):
        with mock.patch.object(report.cards, "cards", return_value=[{"id": "r1"}]) as m:
            self.assertEqual(self.api("GET", "/wf/cards"), (200, [{"id": "r1"}]))
            self.assertEqual(self.api("GET", "/wf/cards"), (200, [{"id": "r1"}]))
            self.assertEqual(m.call_count, 1)                                      # the second call within the second uses what is kept
            self.assertEqual(self.api("GET", "/wf/cards", query={"fresh": "1"}), (200, [{"id": "r1"}]))
            self.assertEqual(m.call_count, 2)                                      # fresh=1 asks the cards again

    def test_chat_passes_the_id_and_step_through(self):
        with mock.patch.object(report.cards, "chat", return_value=[{"role": "assistant", "text": "hi"}]) as m:
            self.assertEqual(self.api("GET", "/wf/chat", query={"id": "r1", "step": "do-2"}), (200, [{"role": "assistant", "text": "hi"}]))
            m.assert_called_once_with("r1", "do-2")

    def test_whole_chat_comes_from_the_agent_session(self):
        whole = {"step": "do", "session": "s1", "messages": [{"role": "user", "parts": [{"type": "text", "text": "hi"}]}]}
        with mock.patch.object(engine, "conversation", return_value=whole) as m, mock.patch.object(report.cards, "chat") as short:
            self.assertEqual(self.api("GET", "/wf/chat", query={"id": "r1", "step": "do", "full": "1"}), (200, whole))
            m.assert_called_once_with("r1", "do")
        self.assertFalse(short.called)

    def test_chat_without_a_step_asks_for_the_current_one(self):
        with mock.patch.object(report.cards, "chat", return_value=[]) as m:
            self.assertEqual(self.api("GET", "/wf/chat", query={"id": "r1"}), (200, []))
            m.assert_called_once_with("r1", None)

    def test_chat_with_a_bad_id_is_400_and_asks_nothing(self):
        with mock.patch.object(report.cards, "chat") as m:
            status, obj = self.api("GET", "/wf/chat", query={"id": "bad id"})
        self.assertEqual(status, 400)
        self.assertIn("run id", obj["error"])
        self.assertFalse(m.called)


class Accounts(Base):
    def test_accounts_get(self):
        import accounts
        with mock.patch.object(accounts, "cards", return_value=[{"id": "a"}]):
            self.assertEqual(self.api("GET", "/accounts"), (200, {"accounts": [{"id": "a"}], "quota": False}))

    def test_accounts_rename_bad(self):
        status, body = self.api("POST", "/accounts/rename", {"id": "a", "name": ""})
        self.assertEqual(status, 400)
        self.assertIn("name", body["error"])

    def test_accounts_add(self):
        import accounts
        with mock.patch.object(accounts, "add_folder", return_value={"folder": "f", "login": "l", "alias": "x"}) as add:
            self.assertEqual(self.api("POST", "/accounts/add", {"name": "Work"}), (200, {"folder": "f", "login": "l", "alias": "x"}))
            add.assert_called_once_with("Work")


class CanUse(unittest.TestCase):
    def labels(self, caps_, profile=None):
        return report.can_use_labels(caps_, profile)

    def test_nothing_extra(self):
        self.assertEqual(self.labels([]), ["Nothing extra"])
        self.assertEqual(self.labels({"enabled": [], "profile": "delegate"}), ["Nothing extra"])

    def test_browser_delegate_profile(self):
        self.assertEqual(self.labels({"enabled": ["browser_use"], "profile": "delegate"}), ["Browser: on (Delegate profile)"])

    def test_browser_own_profile(self):
        self.assertEqual(self.labels({"enabled": ["browser_use"], "profile": "Profile 1"}), ["Browser: on (your Chrome profile Profile 1)"])

    def test_connector_and_mixed_order(self):
        self.assertEqual(self.labels(["github"], "delegate"), ["github: on"])
        self.assertEqual(self.labels({"enabled": ["browser_use", "github"], "profile": "delegate"}),
                         ["Browser: on (Delegate profile)", "github: on"])


if __name__ == "__main__":
    unittest.main()


class Origin(Base):
    """Asked over a real socket: who may read the dashboard and who may post to it."""
    EXT = "chrome-extension://pjagaehlcpjghbcjhiaebakkpcojagfh"

    def setUp(self):
        super().setUp()
        self.srv = report.ThreadingHTTPServer(("127.0.0.1", 0), report.Handler)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close); self.addCleanup(self.srv.shutdown)

    def ask(self, method, path, host=None, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)
        c.request(method, path, body=body, headers={"Host": host or f"localhost:{self.port}", **{k.replace("_", "-"): v for k, v in headers.items()}})
        r = c.getresponse()
        return r.status, r.read().decode()

    def post(self, host=None, **headers):   # an action the server does not know: 400 once it is let in, and nothing happens
        return self.ask("POST", "/wf/nothing-here", host, b"{}", **headers)[0]

    def test_a_foreign_host_name_reads_nothing(self):   # a website that points its own name at this computer
        for path in ("/", "/accounts", "/config", "/wf/runs", "/wfmap.js"):
            self.assertEqual(self.ask("GET", path, f"evil.example:{self.port}")[0], 403, path)
        self.assertEqual(self.ask("GET", "/", "localhost.evil.example")[0], 403)
        self.assertEqual(self.ask("GET", "/", "0.0.0.0")[0], 403)

    def test_this_computers_own_names_read(self):
        for host in ("localhost", "127.0.0.1", "[::1]"):
            self.assertEqual(self.ask("GET", "/", f"{host}:{self.port}")[0], 200, host)

    def test_a_foreign_host_name_cannot_post_even_with_its_own_origin_and_the_token(self):
        evil = f"evil.example:{self.port}"
        self.assertEqual(self.post(evil, Origin=f"http://{evil}", X_Delegate_Token=report._token()), 403)

    def test_another_website_cannot_post(self):
        for origin in ("http://evil.example", "http://localhost:3000", "null", "chrome-extension://abcdef"):
            self.assertEqual(self.post(Origin=origin, X_Delegate_Token=report._token()), 403, origin)

    def test_a_post_needs_the_token(self):
        own = f"http://localhost:{self.port}"
        self.assertEqual(self.post(Origin=own), 403)
        self.assertEqual(self.post(), 403)
        self.assertEqual(self.post(X_Delegate_Token="wrong"), 403)
        self.assertEqual(self.post(X_Delegate_Token="\xe9"), 403)
        self.assertEqual(self.post(Origin=own, X_Delegate_Token=report._token()), 400)
        self.assertEqual(self.post(X_Delegate_Token=report._token()), 400)

    def test_the_delegate_extension_posts_without_it(self):
        self.assertEqual(self.post(Origin=self.EXT), 400)

    def test_the_page_carries_the_token_and_the_file_is_private(self):
        self.assertIn(f'<meta name="delegate-token" content="{report._token()}">', self.ask("GET", "/")[1])
        self.assertEqual(os.stat(os.path.join(engine.STATE, "dashboard.token")).st_mode & 0o777, 0o600)
        self.assertEqual(report._token(), report._token())

    def test_editing_a_connector_keeps_its_env(self):
        self.api("POST", "/wf/connectors/save", {"connector": {"name": "gh", "command": ["gh-mcp"], "env": {"A": "1"}, "available": True}})
        status, obj = self.api("POST", "/wf/connectors/save", {"connector": {"name": "gh", "command": ["gh-mcp", "--x"], "available": True}})
        self.assertEqual(status, 200, obj)
        self.assertEqual(next(c for c in obj["connectors"] if c["name"] == "gh")["env"], {"A": "1"})
