import glob, os, subprocess, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh, shared by every test file)
import engine  # noqa: E402
from test_chain import run, save  # noqa: E402


def git(d, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=d, capture_output=True, text=True).stdout


def repo():
    """A git repo with one committed file, one committed-then-ignored rule, and a folder state a person really has:
    an edited file, a new file that was never added, a deleted file and an ignored build output."""
    d = os.path.realpath(tempfile.mkdtemp())
    for name, text in (("kept.txt", "old\n"), ("gone.txt", "bye\n"), (".gitignore", "build/\n")):
        open(os.path.join(d, name), "w").write(text)
    git(d, "init", "-q"); git(d, "add", "-A"); git(d, "commit", "-q", "-m", "init")
    open(os.path.join(d, "kept.txt"), "w").write("edited\n")
    open(os.path.join(d, "rules.md"), "w").write("the rules\n")
    os.remove(os.path.join(d, "gone.txt"))
    os.makedirs(os.path.join(d, "build")); open(os.path.join(d, "build", "big.bin"), "w").write("x")
    return d


def in_worktree(d, shell, **kw):
    """A run with a `diff` step first (so the workspace exists before `a` runs, as it always did when every run
    got a worktree) and the shell step `a` after it."""
    with mock.patch.object(engine, "use_git", return_value=True):
        return run("steps:\n - id: pre\n   diff: true\n - id: a\n   shell: '%s'\n" % shell, workdir=d, **kw)[0]


class TheRunSeesTheFolderAsItIs(unittest.TestCase):
    """A run's worktree starts as the folder it was started from, not as the last commit: a brief can name any file
    the person sees, and no agent has a reason to go and work in the person's own folder."""

    def test_edited_new_and_deleted_files_are_carried_over(self):
        d = repo()
        r = in_worktree(d, "cat kept.txt rules.md > seen.txt; ls gone.txt build 2>/dev/null | wc -l >> seen.txt")
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(git(d, "show", r.state["branch"] + ":seen.txt").split(), ["edited", "the", "rules", "0"])

    def test_the_last_commit_holds_only_what_the_run_did(self):
        d = repo()
        r = in_worktree(d, "echo hi > made.txt")
        self.assertEqual(git(d, "show", "--name-only", "--format=", r.state["branch"]).split(), ["made.txt"])
        subjects = git(d, "log", "--format=%s", r.state["branch"]).splitlines()
        self.assertEqual(len(subjects), 3)                      # init, the folder's uncommitted files, the run's work
        self.assertIn("uncommitted", subjects[1])

    def test_a_clean_folder_gets_no_extra_commit(self):
        d = repo()
        git(d, "add", "-A"); git(d, "commit", "-q", "-m", "all in")
        r = in_worktree(d, "echo hi > made.txt")
        self.assertEqual(len(git(d, "log", "--format=%s", r.state["branch"]).splitlines()), 3)   # init, all in, the run's work

    def test_the_folder_itself_is_left_alone(self):
        d = repo()
        before = git(d, "status", "--porcelain")
        in_worktree(d, "echo hi > made.txt")
        self.assertEqual(git(d, "status", "--porcelain"), before)
        self.assertFalse(os.path.exists(os.path.join(d, "made.txt")))

    def test_a_branch_that_already_has_work_is_not_reset_to_the_folder(self):
        d = repo()
        wf = "branch: 'wave/one'\nsteps:\n - id: a\n   shell: '%s'\n"
        with mock.patch.object(engine, "use_git", return_value=True):
            run(wf % "echo a > a.txt", workdir=d)
            open(os.path.join(d, "later.md"), "w").write("written between the runs\n")
            run(wf % "echo b > b.txt", workdir=d)
        self.assertEqual(git(d, "show", "wave/one:a.txt").strip(), "a")
        self.assertEqual(git(d, "show", "wave/one:b.txt").strip(), "b")


class TheAgentIsToldWhereItWorks(unittest.TestCase):
    WF = "steps:\n - id: w\n   agent: {model: flash, tier: rw}\n   prompt: do the work\n"

    def prompt(self, r):
        return open(glob.glob(os.path.join(r.dir, "steps", "*-w.prompt.md"))[0]).read()

    def test_a_worktree_run_names_its_folder_and_forbids_the_start_folder(self):
        d = repo()
        with mock.patch.object(engine, "use_git", return_value=True):
            r = run(self.WF, workdir=d)[0]
        text = self.prompt(r)
        self.assertIn(r.workdir, text); self.assertIn(d, text)
        self.assertIn("Never write under " + d, text)
        self.assertTrue(text.rstrip().endswith("do the work"))      # the workflow's own prompt follows, unchanged

    def test_a_run_in_the_folder_itself_gets_no_note(self):
        d = repo()
        with mock.patch.object(engine, "use_git", return_value=False):
            r = run(self.WF, workdir=d)[0]
        self.assertEqual(self.prompt(r), engine.TURN_CONTRACT + "do the work")   # no workspace note, but every workflow step gets the turn contract

    def test_a_child_run_in_its_parents_worktree_is_told_too(self):
        d = repo()
        save("ws_kid", self.WF)
        # a `diff` step first, so the parent's own workspace exists (distinct from `d`) before it starts the child
        with mock.patch.object(engine, "use_git", return_value=True):
            r = run("steps:\n - id: pre\n   diff: true\n - id: c\n   workflow: ws_kid\n", workdir=d)[0]
        self.assertEqual(r.state["status"], "passed")
        kid_dir = os.path.join(engine.RUNS, r.index["c"]["child_run"])
        text = open(glob.glob(os.path.join(kid_dir, "steps", "*-w.prompt.md"))[0]).read()
        self.assertIn("Never write under " + d, text)


class NoWorkspaceNeeded(unittest.TestCase):
    """A workflow of shell steps only never needs a workspace: no worktree, no branch, no generated config."""

    TWO_SHELLS = "steps:\n - id: a\n   shell: 'echo one'\n - id: b\n   shell: 'echo two'\n"

    def test_in_a_plain_folder_it_passes_and_makes_nothing(self):
        d = tempfile.mkdtemp()   # not a git repository at all
        import capabilities
        with mock.patch.object(capabilities, "write_generated") as wg:
            r, _, _ = run(self.TWO_SHELLS, workdir=d)
        self.assertEqual(r.state["status"], "passed")
        self.assertIsNone(r.state.get("branch"))
        self.assertIsNone(r.state.get("worktree"))
        wg.assert_not_called()

    def test_in_a_git_repo_it_leaves_worktrees_and_branches_as_they_were(self):
        d = repo()
        before_worktrees, before_branches = git(d, "worktree", "list"), git(d, "branch")
        r, _, _ = run(self.TWO_SHELLS, workdir=d)
        self.assertEqual(r.state["status"], "passed")
        self.assertIsNone(r.state.get("branch"))
        self.assertEqual(git(d, "worktree", "list"), before_worktrees)
        self.assertEqual(git(d, "branch"), before_branches)


class WorkspaceMadeWhenFirstNeeded(unittest.TestCase):
    """`shell, agent, shell`: the first shell step runs in the start folder, the workspace is made right before
    the agent step, and the last shell step runs in that workspace."""

    WF = ("steps:\n"
          " - id: first\n   shell: 'echo start > first.txt; pwd > first.pwd'\n"
          " - id: mid\n   agent: {model: flash, tier: ro}\n   prompt: hi\n"
          " - id: last\n   shell: 'pwd > last.pwd'\n")

    def test_the_workspace_appears_between_the_shell_steps(self):
        d = repo()
        with mock.patch.object(engine, "use_git", return_value=True):
            r, events, _ = run(self.WF, workdir=d)
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(r.index["mid"]["status"], "passed")
        self.assertNotEqual(os.path.realpath(r.workdir), os.path.realpath(d))
        branch = r.state["branch"]
        # the first shell step ran before the workspace existed: in the start folder
        self.assertEqual(os.path.realpath(open(os.path.join(d, "first.pwd")).read().strip()), os.path.realpath(d))
        # its file was carried into the workspace, the way the folder's own uncommitted files are
        self.assertEqual(git(d, "show", f"{branch}:first.txt").strip(), "start")
        # the last shell step ran after: in the workspace, not the start folder (the worktree is gone by now;
        # its last state is read from the branch that kept the work)
        self.assertEqual(os.path.realpath(git(d, "show", f"{branch}:last.pwd").strip()), os.path.realpath(r.workdir))
        workspace_events = [e for e in events if e["event"] == "workspace"]
        self.assertEqual(len(workspace_events), 1, "the workspace is announced once")


class DiffBaseIsTheStartFolderWhenMadeLater(unittest.TestCase):
    """When the workspace is made later than the first step (no `branch:`, no child worktree), a `diff` step's
    base is still the start folder as it was when the run started: the diff also shows what the run's own
    earlier steps wrote there, not only what happened once the workspace existed."""

    def test_diff_shows_what_an_earlier_shell_step_wrote(self):
        d = repo()
        wf = "steps:\n - id: early\n   shell: 'echo made > early.txt'\n - id: look\n   diff: true\n"
        with mock.patch.object(engine, "use_git", return_value=True):
            r, _, _ = run(wf, workdir=d)
        self.assertEqual(r.state["status"], "passed")
        self.assertNotEqual(os.path.realpath(r.workdir), os.path.realpath(d))
        patch = open(os.path.join(r.dir, "diff.patch")).read()
        self.assertIn("early.txt", patch)


class ResumeReusesTheWorkspace(unittest.TestCase):
    def test_a_resumed_run_uses_its_workspace_again(self):
        d = repo()
        marker = os.path.join(d, "go")
        wf = ("steps:\n"
              " - id: mid\n   agent: {model: flash, tier: ro}\n   prompt: hi\n"
              " - id: blocked\n   shell: 'test -f \"%s\"'\n"
              " - id: after\n   shell: 'pwd > after.pwd'\n" % marker)
        with mock.patch.object(engine, "use_git", return_value=True):
            r, _, _ = run(wf, workdir=d)
        self.assertEqual(r.state["status"], "failed")
        self.assertEqual(r.index["mid"]["status"], "passed")
        first_workdir = r.workdir
        open(marker, "w").write("go\n")
        with mock.patch.object(engine, "use_git", return_value=True):
            r2 = engine.Run(r.id, resume=True); r2.execute()
        self.assertEqual(r2.state["status"], "passed")
        self.assertEqual(r2.workdir, first_workdir)   # the same workspace, not a new one
        self.assertEqual(os.path.realpath(git(d, "show", f"{r2.state['branch']}:after.pwd").strip()), os.path.realpath(r2.workdir))


class NamedBranchStillEager(unittest.TestCase):
    """A workflow that names `branch:` keeps today's behaviour exactly: its workspace is made before the first
    step, so an unusable branch name fails the run before that step ever runs."""

    def test_a_bad_branch_name_fails_before_the_first_step(self):
        d = repo()
        wf = "branch: 'not a safe branch'\nsteps:\n - id: a\n   shell: 'echo hi > made.txt'\n"
        with mock.patch.object(engine, "use_git", return_value=True):
            r, _, _ = run(wf, workdir=d)
        self.assertEqual(r.state["status"], "failed")
        self.assertEqual(r.index["a"]["status"], "skipped")   # never ran: the branch could not be had
        self.assertFalse(os.path.exists(os.path.join(d, "made.txt")))


if __name__ == "__main__":
    unittest.main()
