"""Imported first by every test file. All tests share one temp state folder and the fake agents.sh, however they are
started (the whole suite or one file), so a test can never create runs in the real state folder or call real agents."""
import os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if "DELEGATE_TEST_TMP" not in os.environ:
    _t = tempfile.mkdtemp()
    os.environ.update(DELEGATE_TEST_TMP=_t, DELEGATE_NO_UI="1", DELEGATE_STATE=os.path.join(_t, "state"),
                      DELEGATE_SECRETS_BACKEND="file",
                      AGENTS_SH=os.path.join(HERE, "fake_agents.sh"), FAKE_DIR=os.path.join(_t, "fake"))
    os.makedirs(os.environ["FAKE_DIR"])
    os.environ["DELEGATE_ENGINE_BIN"] = os.path.join(_t, "no-engine-command")   # the real qove-daemon is never reached
    # a stand-in `browser-use` on PATH, so rendering the browser MCP entry never installs anything
    _bin = os.path.join(_t, "bin"); os.makedirs(_bin)
    with open(os.path.join(_bin, "browser-use"), "w") as _f: _f.write("#!/bin/sh\nexit 0\n")
    os.chmod(os.path.join(_bin, "browser-use"), 0o755)
    # a stand-in `opencode`, so listing the models never asks the real one
    with open(os.path.join(_bin, "opencode"), "w") as _f: _f.write("#!/bin/sh\nexit 0\n")
    os.chmod(os.path.join(_bin, "opencode"), 0o755)
    # and a stand-in Chrome, for machines that have none
    with open(os.path.join(_bin, "google-chrome"), "w") as _f: _f.write("#!/bin/sh\nexit 0\n")
    os.chmod(os.path.join(_bin, "google-chrome"), 0o755)
    os.environ["PATH"] = _bin + os.pathsep + os.environ.get("PATH", "")
TMP = os.environ["DELEGATE_TEST_TMP"]
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
# no test may start a real Chrome: tests that exercise launch_chrome patch _spawn themselves, the rest get this stand-in
import browser  # noqa: E402
browser._spawn = lambda cmd, extension=None: 0
