import json, os, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)
os.environ.setdefault("DELEGATE_SECRETS_BACKEND", "file")

SECRETS_PY = os.path.join(ROOT, "mcp", "vault.py")

caps = engine = secrets = None


def setUpModule():
    # imported here, not at module import: test_workflow sets DELEGATE_STATE before it imports engine
    global caps, engine, secrets
    import engine as e, capabilities as c, vault as v
    engine, caps, secrets = e, c, v


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        p = mock.patch.object(engine, "STATE", self.tmp); p.start(); self.addCleanup(p.stop)

    def conf(self, **over):
        c = caps.load()
        c["connectors"] = [{"name": "github", "command": ["gh-mcp"], "url": None, "env": {}, "available": True,
                            "secrets": ["GITHUB_TOKEN"]}]
        c.update(over)
        return c

    def exec_cli(self, args):
        env = {**os.environ, "DELEGATE_STATE": self.tmp, "DELEGATE_SECRETS_BACKEND": "file"}
        return subprocess.run([sys.executable, SECRETS_PY, *args], capture_output=True, text=True, env=env, timeout=30)


class Names(Base):
    def test_good_names(self):
        for good in ("TOK", "GITHUB_TOKEN", "A1", "A" * 64):
            self.assertTrue(secrets.valid(good), good)

    def test_bad_names_rejected(self):
        for bad in ("", "A", "github", "TOKEN-1", "1TOKEN", "A" * 65, "TO KEN", None):
            self.assertFalse(secrets.valid(bad), bad)
            with self.assertRaises(secrets.SecretsError):
                secrets.set_secret(bad, "x")


class Store(Base):
    def test_set_list_delete_round_trip(self):
        caps.save(self.conf())
        secrets.set_secret("GITHUB_TOKEN", "ghp_value", description="GitHub PAT")
        self.assertTrue(secrets.exists("GITHUB_TOKEN"))
        self.assertEqual(secrets.list_secrets(), [{"name": "GITHUB_TOKEN", "description": "GitHub PAT",
                                                    "set": True, "used_by": ["github"]}])
        secrets.delete_secret("GITHUB_TOKEN")
        self.assertFalse(secrets.exists("GITHUB_TOKEN"))
        self.assertEqual(secrets.list_secrets(), [])

    def test_index_entry_without_a_value_reports_not_set(self):
        caps.save(self.conf(secrets=[{"name": "GITHUB_TOKEN", "description": "PAT"}]))
        self.assertEqual(secrets.list_secrets(), [{"name": "GITHUB_TOKEN", "description": "PAT",
                                                    "set": False, "used_by": ["github"]}])

    def test_list_never_contains_the_value(self):
        caps.save(self.conf())
        secrets.set_secret("GITHUB_TOKEN", "s3cr3t-value")
        self.assertNotIn("s3cr3t-value", json.dumps(secrets.list_secrets()))
        self.assertNotIn("s3cr3t-value", open(os.path.join(self.tmp, "capabilities.json")).read())

    def test_file_backend_is_0600(self):
        secrets.set_secret("GITHUB_TOKEN", "v")
        self.assertEqual(os.stat(os.path.join(self.tmp, "secrets.json")).st_mode & 0o777, 0o600)


class Render(Base):
    def test_render_wraps_command_and_hides_value(self):
        caps.save(self.conf())
        secrets.set_secret("GITHUB_TOKEN", "s3cr3t-value")
        cfg = caps.render_opencode({}, caps.load(), [])
        cmd = cfg["mcp"]["github"]["command"]
        self.assertEqual(cmd[:4], [sys.executable, SECRETS_PY, "exec", "GITHUB_TOKEN"])
        self.assertEqual(cmd[cmd.index("--") + 1:], ["gh-mcp"])
        self.assertNotIn("s3cr3t-value", json.dumps(cfg))

    def test_url_connector_with_secrets_is_refused(self):
        c = caps.load()
        c["connectors"] = [{"name": "slack", "command": None, "url": "https://x.test/mcp", "env": {},
                            "available": True, "secrets": ["SLACK_TOKEN"]}]
        with self.assertRaisesRegex(caps.CapsError, "url connectors cannot use secrets yet"):
            caps.save(c)

    def test_connector_secret_name_is_validated(self):
        c = self.conf(); c["connectors"][0]["secrets"] = ["not-a-name"]
        with self.assertRaises(caps.CapsError):
            caps.save(c)


class Exec(Base):
    def test_exec_gives_child_the_value(self):
        caps.save(self.conf())
        secrets.set_secret("GITHUB_TOKEN", "hunter2")
        r = self.exec_cli(["exec", "GITHUB_TOKEN", "--", "sh", "-c", 'printf %s "$GITHUB_TOKEN"'])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "hunter2")

    def test_exec_missing_secret_exits_2(self):
        r = self.exec_cli(["exec", "GITHUB_TOKEN", "--", "sh", "-c", 'printf %s "$GITHUB_TOKEN"'])
        self.assertEqual(r.returncode, 2)
        self.assertIn("delegate: secret GITHUB_TOKEN is not set; add it on the dashboard", r.stderr)

    def test_list_cli_prints_the_index(self):
        caps.save(self.conf())
        secrets.set_secret("GITHUB_TOKEN", "hunter2", description="PAT")
        r = self.exec_cli(["list"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), [{"name": "GITHUB_TOKEN", "description": "PAT",
                                                 "set": True, "used_by": ["github"]}])


if __name__ == "__main__":
    unittest.main()
