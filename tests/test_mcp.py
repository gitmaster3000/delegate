"""End to end: start the MCP server over stdio, as Claude Code would, and drive a workflow with the fake agents.sh."""
import asyncio, json, os, sys, tempfile, unittest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)


def call_result(r):
    return json.loads(r.content[0].text) if r.content else r.structuredContent


class MCP(unittest.TestCase):
    def test_flow(self):
        tmp = tempfile.mkdtemp(); fake = os.path.join(tmp, "fake"); os.makedirs(fake)
        env = {**os.environ, "DELEGATE_STATE": os.path.join(tmp, "state"), "AGENTS_SH": os.path.join(HERE, "fake_agents.sh"), "FAKE_DIR": fake, "DELEGATE_NO_UI": "1"}
        async def go():
            params = StdioServerParameters(command=sys.executable, args=[os.path.join(ROOT, "mcp", "server.py")], env=env)
            async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
                await s.initialize()
                tools = {t.name for t in (await s.list_tools()).tools}
                # the model can run and watch workflows, never create or change them
                self.assertEqual(tools, {"workflow_wait", "workflow_scorecard", "workflow_stats", "workflow_attention", "task_run", "workflow_run", "workflow_status", "workflow_logs", "workflow_output", "workflow_stop", "workflow_runs", "workflow_list", "workflow_get", "workflow_resume", "workflow_message", "workflow_transcript", "workflow_title", "workflow_group", "workflow_pause", "workflow_restart", "workflow_accept", "workflow_answer", "trigger_list", "trigger_set", "agent_list", "agent_get", "agent_remember"})
                names = [json.loads(c.text)["name"] for c in (await s.call_tool("workflow_list", {})).content]
                self.assertIn("write-review-docs", names)
                bad = call_result(await s.call_tool("workflow_run", {"workflow": "name: x\nsteps:\n - id: a\n   shell: 'true'\n"}))
                self.assertFalse(bad["started"]); self.assertIn("inline YAML", bad["errors"][0])
                miss = call_result(await s.call_tool("workflow_run", {"workflow": "write-review", "dir": tmp}))
                self.assertIn("missing required vars: brief", miss["errors"][0])
                extra = call_result(await s.call_tool("workflow_run", {"workflow": "write-review", "vars": {"brief": "b", "bogus": 1}, "dir": tmp}))
                self.assertIn("unknown vars: bogus", extra["errors"][0])
                started = call_result(await s.call_tool("workflow_run", {"workflow": "draft-feedback", "vars": {"task": "say hi"}, "dir": tmp}))
                self.assertTrue(started["started"], started)
                rid = started["run_id"]
                for _ in range(60):
                    st = call_result(await s.call_tool("workflow_status", {"run_id": rid}))
                    if st["status"] not in ("running", "starting"): break
                    await asyncio.sleep(0.5)
                self.assertEqual(st["status"], "passed", st)
                self.assertTrue(st["ui"].endswith("#workflows/" + rid), st["ui"])
                self.assertIn("draft#2/" + rid, st["output"]); self.assertEqual(st["steps"][0]["iteration"], 2)
                logs = call_result(await s.call_tool("workflow_logs", {"run_id": rid}))
                self.assertEqual(logs["events"][-1]["event"], "run.end")
                again = call_result(await s.call_tool("workflow_logs", {"run_id": rid, "since": logs["next_since"]}))
                self.assertEqual(again["events"], [])
                out = call_result(await s.call_tool("workflow_output", {"run_id": rid, "step": "critique"}))
                self.assertIn("VERDICT", out["output"])
        asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
