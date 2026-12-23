import json, os, sys, tempfile, types, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)

caps = engine = None


def setUpModule():
    # imported here, not at module import: test_workflow sets DELEGATE_STATE before it imports engine
    global caps, engine
    import engine as e, capabilities as c
    engine, caps = e, c


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        p = mock.patch.object(engine, "STATE", self.tmp); p.start(); self.addCleanup(p.stop)

    def conf(self, **over):
        c = caps.load()
        c["connectors"] = [{"name": "github", "command": ["gh-mcp"], "url": None, "env": {}, "available": True},
                           {"name": "slack", "command": None, "url": "https://x.test/mcp", "env": {}, "available": False}]
        c.update(over)
        return c


class Store(Base):
    def test_defaults_when_no_file(self):
        self.assertEqual(caps.load(), caps.DEFAULTS)
        self.assertEqual(caps.load()["base"], {})
        self.assertFalse(caps.load()["proposals_enabled"])

    def test_corrupt_file_gives_defaults(self):
        open(os.path.join(self.tmp, "capabilities.json"), "w").write("{not json")
        self.assertEqual(caps.load(), caps.DEFAULTS)

    def test_save_then_load(self):
        c = self.conf(base={"browser_use": "enabled"}); caps.save(c)
        self.assertEqual(caps.load()["base"], {"browser_use": "enabled"})
        self.assertEqual(caps.load()["connectors"][0]["name"], "github")

    def test_save_rejects_connector_with_both_command_and_url(self):
        c = self.conf(); c["connectors"][0]["url"] = "https://y.test"
        with self.assertRaises(caps.CapsError): caps.save(c)

    def test_save_rejects_connector_named_browser_use(self):
        c = self.conf(); c["connectors"][0]["name"] = "browser_use"
        with self.assertRaises(caps.CapsError): caps.save(c)

    def test_save_rejects_bad_connector_name(self):
        c = self.conf(); c["connectors"][0]["name"] = "../x"
        with self.assertRaises(caps.CapsError): caps.save(c)

    def test_servers_order(self):
        self.assertEqual(caps.servers(self.conf()), ["browser_use", "github"])   # slack is not available


class StepModels(Base):
    def test_a_pick_is_stored_then_removed(self):
        self.assertEqual(caps.set_step_model("write-review", "build", "sonnet"), {"build": "sonnet"})
        self.assertEqual(caps.step_models("write-review"), {"build": "sonnet"})
        self.assertEqual(caps.set_step_model("write-review", "build", ""), {})   # empty: back to the workflow file
        self.assertEqual(caps.step_models("write-review"), {})

    def test_bad_names_raise(self):
        for wf, step, model in (("bad name", "build", "sonnet"), ("write-review", "bad step", "sonnet"), ("write-review", "build", "two words")):
            with self.assertRaises(caps.CapsError): caps.set_step_model(wf, step, model)


class Resolve(Base):
    def test_default_everything_disabled(self):
        self.assertEqual(caps.resolve(None, None, self.conf()), {"enabled": [], "profile": "delegate", "source": {}})

    def test_source_names_the_layer(self):
        c = self.conf(base={"github": "enabled"})
        self.assertEqual(caps.resolve(None, None, c)["source"], {"github": "defaults"})
        self.assertEqual(caps.resolve(None, {"github": "enabled"}, c)["source"], {"github": "workflow"})
        self.assertEqual(caps.resolve({"github": "enabled"}, {"github": "disabled"}, c)["source"], {"github": "run"})

    def test_base_enables_for_every_run(self):
        self.assertEqual(caps.resolve(None, None, self.conf(base={"github": "enabled"}))["enabled"], ["github"])

    def test_run_param_beats_workflow_beats_base(self):
        c = self.conf(base={"github": "enabled"})
        self.assertEqual(caps.resolve(None, {"github": "disabled", "browser_use": "enabled"}, c)["enabled"], ["browser_use"])
        self.assertEqual(caps.resolve({"browser_use": "disabled", "github": "enabled"}, {"github": "disabled", "browser_use": "enabled"}, c)["enabled"], ["github"])

    def test_profile_from_run_then_workflow(self):
        c = self.conf()
        self.assertEqual(caps.resolve(None, {"profile": "Profile 1"}, c)["profile"], "Profile 1")
        self.assertEqual(caps.resolve({"profile": "Default"}, {"profile": "Profile 1"}, c)["profile"], "Default")

    def test_enable_not_set_up_raises(self):
        with self.assertRaisesRegex(caps.CapsError, "slack is not set up"): caps.resolve({"slack": "enabled"}, None, self.conf())

    def test_unknown_capability_raises(self):
        with self.assertRaisesRegex(caps.CapsError, "nope"): caps.resolve({"nope": "enabled"}, None, self.conf())

    def test_disabling_unknown_is_also_refused(self):
        with self.assertRaisesRegex(caps.CapsError, "nope"): caps.resolve({"nope": "disabled"}, None, self.conf())

    def test_bad_value_raises(self):
        with self.assertRaisesRegex(caps.CapsError, "enabled or disabled"): caps.resolve({"browser_use": "maybe"}, None, self.conf())

    def test_booleans_accepted(self):
        self.assertEqual(caps.resolve({"browser_use": True, "github": False}, None, self.conf())["enabled"], ["browser_use"])

    def test_not_a_mapping_raises(self):
        with self.assertRaises(caps.CapsError): caps.resolve(["browser_use"], None, self.conf())


class Render(Base):
    def test_agent_name_variants(self):
        self.assertEqual(caps.agent_name("ro", []), "ro")
        self.assertEqual(caps.agent_name("rw", ["browser_use"]), "rw--on-browser_use")
        self.assertEqual(caps.agent_name("sh", ["github", "browser_use"]), "sh--on-browser_use+github")

    def test_render_denies_servers_for_plain_tiers(self):
        cfg = caps.render_opencode({}, self.conf(), [])
        for tier in ("ro", "sh", "rw"):
            perm = cfg["agent"][tier]["permission"]
            self.assertEqual(perm["browser_use_*"], "deny", tier)
            self.assertEqual(perm["github_*"], "deny", tier)
        # every available server has an mcp entry; unavailable ones do not
        self.assertIn("browser_use", cfg["mcp"]); self.assertIn("github", cfg["mcp"]); self.assertNotIn("slack", cfg["mcp"])

    def test_render_variant_allows_only_enabled(self):
        base = {"agent": {"ro": {"permission": {"edit": "deny"}}}}
        cfg = caps.render_opencode(base, self.conf(), [["browser_use"]])
        perm = cfg["agent"]["ro--on-browser_use"]["permission"]
        self.assertNotIn("browser_use_*", perm)          # allowed in this variant
        self.assertEqual(perm["github_*"], "deny")        # still denied
        self.assertEqual(perm["edit"], "deny")            # the tier's own rule is kept
        self.assertEqual(cfg["agent"]["ro"]["permission"]["browser_use_*"], "deny")  # the plain tier is untouched

    def test_claude_gets_the_same_servers_through_its_own_bridge(self):
        # Claude Code runs its own tools and never sees opencode's: the provider is handed each server in Claude
        # Code's own form, and which agent may use which
        base = {"provider": {"claude-code": {"options": {"defaultSettings": {"settingSources": []}}}}}
        roles = {"reviewer": {"tier": "ro", "instructions": "review", "description": ""}}
        conf = self.conf(connectors=[{"name": "github", "command": ["gh-mcp", "--stdio"], "url": None, "env": {"GH_HOST": "x"}, "available": True},
                                     {"name": "docs", "command": None, "url": "https://x.test/mcp", "env": {}, "available": True}])
        cfg = caps.render_opencode(base, conf, [["github"], ["docs", "github"]], roles)
        bridge = cfg["provider"]["claude-code"]["options"]["bridge"]
        self.assertEqual(bridge["servers"]["github"], {"type": "stdio", "command": "gh-mcp", "args": ["--stdio"], "env": {"GH_HOST": "x"}})
        self.assertEqual(bridge["servers"]["docs"], {"type": "http", "url": "https://x.test/mcp"})
        self.assertEqual(sorted(bridge["servers"]), sorted(cfg["mcp"]))
        self.assertEqual(bridge["agents"]["ro--on-github"], ["github"])
        self.assertEqual(bridge["agents"]["rw--on-docs+github"], ["docs", "github"])
        self.assertEqual(bridge["agents"]["reviewer--on-github"], ["github"])
        for plain in ("ro", "sh", "rw", "reviewer"): self.assertNotIn(plain, bridge["agents"])   # a plain agent gets no server
        self.assertEqual(bridge["sessions"], os.path.join(engine.STATE, "claude-sessions"))
        self.assertEqual(cfg["provider"]["claude-code"]["options"]["defaultSettings"], {"settingSources": []})

    def test_no_claude_provider_means_no_bridge(self):
        cfg = caps.render_opencode({"provider": {"openrouter": {}}}, self.conf(), [["github"]])
        self.assertEqual(cfg["provider"], {"openrouter": {}})

    def test_browser_runs_are_told_to_use_real_input_only(self):
        cfg = caps.render_opencode(caps._base_config(), self.conf(), [["browser_use"]])
        self.assertIn("ro--on-browser_use", cfg["agent"])
        self.assertTrue(any(os.path.basename(p) == "agent-rules.md" for p in cfg["instructions"]))   # every agent reads the rules file
        rules = open(os.path.join(engine.PLUGIN, "skills", "delegating-to-cheap-models", "agent-rules.md")).read()
        section = rules.split("## Driving a browser", 1)[1]
        for needle in ("real input only", "click_at_xy", "drag(", "hover_at_xy", "only for reading", "`.click()`", "`dispatchEvent`",
                       "`.play()`", "`.value`", "report that"):
            self.assertIn(needle, section, needle)

    def test_render_has_no_api_key(self):
        key = "sk-or-v1-abcdefghijklmnopqrstuvwx"
        os.environ["OPENROUTER_API_KEY"] = key
        try:
            path = caps.write_generated()
            text = open(path).read()
        finally:
            os.environ.pop("OPENROUTER_API_KEY", None)
        self.assertNotIn(key, text)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(path, os.path.join(engine.STATE, "opencode.generated.json"))

    def test_save_writes_generated(self):
        caps.save(self.conf(base={"browser_use": "enabled"}))
        path = caps.generated_path()
        self.assertEqual(path, os.path.join(engine.STATE, "opencode.generated.json"))
        self.assertTrue(os.path.isfile(path))
        cfg = json.load(open(path))
        self.assertIn("ro--on-browser_use", cfg["agent"])

    def test_write_generated_same_content_not_rewritten(self):
        calls = []
        orig = engine._atomic
        engine._atomic = lambda p, d: (calls.append(p), orig(p, d))[1]
        try:
            caps.write_generated(); caps.write_generated()
        finally:
            engine._atomic = orig
        self.assertEqual(len(calls), 1)

    def test_variant_sets_power_set_up_to_five(self):
        # conf() has browser_use + github (slack is not available): three servers or fewer means every combination
        self.assertEqual(caps.variant_sets(self.conf()), [["browser_use"], ["github"], ["browser_use", "github"]])

    def test_variant_sets_limited_above_five(self):
        c = self.conf(connectors=[{"name": f"c{i}", "command": ["x"], "url": None, "env": {}, "available": True} for i in range(1, 7)])
        c["base"] = {"c1": "enabled", "c2": "enabled"}
        wd = tempfile.mkdtemp()
        open(os.path.join(wd, "wf.yaml"), "w").write(
            "name: wf\nsteps:\n - id: a\n   agent: {model: flash}\n   prompt: hi\ncapabilities: {c3: enabled, c4: enabled}\n")
        p = mock.patch.object(engine, "USER_WORKFLOWS", wd); p.start(); self.addCleanup(p.stop)
        v = caps.variant_sets(c)
        self.assertIn(["c1"], v); self.assertIn(["c6"], v)          # each single server
        self.assertIn(sorted(caps.servers(c)), v)                  # all of them together
        self.assertIn(["c1", "c2"], v)                             # the base's enabled set
        self.assertIn(["c1", "c2", "c3", "c4"], v)                 # a workflow's capabilities set (over the base)
        self.assertNotIn(["c4", "c5"], v)                          # not the full power set above five

    def test_resolve_refuses_combination_without_variant(self):
        c = self.conf(connectors=[{"name": f"c{i}", "command": ["x"], "url": None, "env": {}, "available": True} for i in range(1, 7)])
        with self.assertRaises(caps.CapsError) as ctx:
            caps.resolve({"c4": "enabled", "c5": "enabled"}, None, c)
        msg = str(ctx.exception)
        self.assertIn("c4", msg); self.assertIn("c5", msg); self.assertIn("available combinations", msg)


class Variants(Base):
    def test_variant_loaded_skips_without_ui(self):
        saved = os.environ.get("DELEGATE_NO_UI")
        os.environ["DELEGATE_NO_UI"] = "1"
        called = []
        orig = caps.subprocess.run
        caps.subprocess.run = lambda *a, **k: called.append(a)
        try: self.assertTrue(caps.variant_loaded("ro--on-browser_use"))
        finally:
            caps.subprocess.run = orig
            if saved is None: os.environ.pop("DELEGATE_NO_UI", None)
            else: os.environ["DELEGATE_NO_UI"] = saved
        self.assertEqual(called, [])

    def test_variant_loaded_reads_opencode(self):
        saved = os.environ.get("DELEGATE_NO_UI")
        os.environ.pop("DELEGATE_NO_UI", None)
        class R: stdout = "ro\nsh--on-browser_use\n"
        orig = caps.subprocess.run
        caps.subprocess.run = lambda *a, **k: R()
        try:
            self.assertTrue(caps.variant_loaded("sh--on-browser_use"))
            self.assertFalse(caps.variant_loaded("rw--on-github"))
        finally:
            caps.subprocess.run = orig
            if saved is not None: os.environ["DELEGATE_NO_UI"] = saved


if __name__ == "__main__":
    unittest.main()


class StepModels(Base):
    def test_workflow_default_is_stored_and_cleared(self):
        self.assertEqual(caps.set_step_model("wf", "*", "gemini"), {"*": "gemini"})
        caps.set_step_model("wf", "write", "flash")
        self.assertEqual(caps.step_models("wf"), {"*": "gemini", "write": "flash"})
        self.assertEqual(caps.set_step_model("wf", "*", ""), {"write": "flash"})

    def test_star_only_allowed_as_step(self):
        with self.assertRaises(caps.CapsError): caps.set_step_model("*", "write", "flash")
        with self.assertRaises(caps.CapsError): caps.set_step_model("wf", "a*", "flash")


class ApplyStepModels(unittest.TestCase):
    DOC = {"vars": {"writer": "flash"}, "steps": [
        {"id": "write", "agent": {"model": "{{vars.writer}}"}},
        {"id": "loop", "loop": {}, "steps": [{"id": "review", "agent": {"model": "gemini"}}]},
        {"id": "sh", "shell": "true"}]}

    def doc(self): return json.loads(json.dumps(self.DOC))

    def test_default_fills_steps_without_own_pick(self):
        d = self.doc()
        self.assertEqual(engine.apply_step_models(d, {"*": "kimi", "review": "glm"}), 2)
        self.assertEqual(d["steps"][0]["agent"]["model"], "kimi")
        self.assertEqual(d["steps"][1]["steps"][0]["agent"]["model"], "glm")
        self.assertNotIn("agent", d["steps"][2])

    def test_var_given_for_run_beats_default(self):
        d = self.doc()
        engine.apply_step_models(d, {"*": "kimi"}, {"writer": "flash"})
        self.assertEqual(d["steps"][0]["agent"]["model"], "{{vars.writer}}")
        self.assertEqual(d["steps"][1]["steps"][0]["agent"]["model"], "kimi")
