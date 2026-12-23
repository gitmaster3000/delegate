/* Brief A: the map's logic, `skills/delegating-to-cheap-models/wfgraph.js`, under `node:test`.
   Run from the repo root: `node --test tests/wfgraph.test.js`. */
const test = require("node:test");
const assert = require("node:assert/strict");
const WFGraph = require("../skills/delegating-to-cheap-models/wfgraph.js");

// Mirrors workflows/write-review-docs.yaml: a loop `build` (write, diff, checks, review), then `docs`.
const DOC = {
  name: "write-review-docs",
  description: "The writer writes, the checks run, the reviewer reviews, then the writer writes the docs.",
  vars: { brief: null, writer: "", reviewer: "", verify: "" },
  steps: [
    {
      id: "build",
      loop: {},
      max: 3,
      until: { step: "review", matches: "^[#*_ >]*VERDICT:[*_ ]*\\s*PASS" },
      steps: [
        {
          id: "write",
          agent: { name: "writer", model: "{{vars.writer}}", session: "writer" },
          prompt: "{{vars.brief}}\n\nDo not commit. Finish with a short summary of what changed.",
          prompt_retry: "Fix the problems the reviewer found:\n{{steps.review.output}}"
        },
        { id: "diff", diff: true },
        {
          id: "checks",
          timeout: 900,
          shell: "if [ -z \"$VAR_verify\" ]; then echo none; exit 0; fi\n"
               + "printf '%s\\n' \"$STEP_write_OUTPUT\" | tail -n 5\n"
               + "echo \"$VAR_nope\"\n",
          description: "Runs the verify commands."
        },
        {
          id: "review",
          agent: { name: "reviewer", model: "{{vars.reviewer}}", session: "reviewer-{{loop.i}}" },
          prompt: "You review a change. The task:\n{{vars.brief}}\n\nThe checks said:\n{{steps.checks.output}}\n\n"
                + "The previous review, if there was one:\n{{steps.review.output}}"
        }
      ]
    },
    {
      id: "docs",
      agent: { name: "writer", model: "{{vars.writer}}" },
      prompt: "Update the docs. The build said:\n{{steps.build.output}}\nIgnore {{vars.nope}}."
    }
  ],
  output: "Result: {{steps.build.output}}\n\n{{steps.docs.output}}"
};

// A shell reference to a step whose id is not a valid shell name, plus `{{vars.nope}}` above.
const PICKDOC = {
  vars: {},
  steps: [
    { id: "pick-one", shell: "echo hi" },
    { id: "use", shell: "p=$(printf '%s\\n' \"$STEP_pick_one_OUTPUT\" | head -n 1)" }
  ]
};

// A very long first line, and an agent named by a plain string.
const LONGDOC = {
  vars: {},
  steps: [
    { id: "long", agent: { name: "writer", model: "flash" }, prompt: "A".repeat(200) + "\nthe second line" },
    { id: "scout-step", agent: "scout" }
  ]
};

function has(list, from, name) {
  return list.some(r => r.from === from && r.name === name);
}

test("refs finds vars, step outputs and shell variables", () => {
  const review = DOC.steps[0].steps[3];
  const reads = WFGraph.refs(review, DOC);
  assert.ok(has(reads, "@inputs", "brief"), "review reads the brief");
  assert.ok(has(reads, "checks", "output"), "review reads the checks output");
  assert.ok(has(reads, "review", "output"), "review reads the previous review");

  const checks = DOC.steps[0].steps[2];
  const checkReads = WFGraph.refs(checks, DOC);
  assert.ok(has(checkReads, "@inputs", "verify"), "the shell step reads the verify input");
  assert.ok(has(checkReads, "write", "output"), "the shell step reads the writer's output");

  // nothing at all is read that is not declared, or names no step
  assert.ok(!has(checkReads, "@inputs", "nope"), "$VAR_nope is not a declared input");
  assert.ok(!has(WFGraph.refs(DOC.steps[1], DOC), "@inputs", "nope"), "{{vars.nope}} is not a declared input");

  const use = WFGraph.refs(PICKDOC.steps[1], PICKDOC);
  assert.ok(has(use, "pick-one", "output"), "$STEP_pick_one_OUTPUT finds the step `pick-one`");
});

test("build lists items in order with the loop as one item", () => {
  const g = WFGraph.build(DOC, {});
  assert.deepEqual(g.items.map(i => i.type), ["node", "loop", "node", "node"]);
  assert.deepEqual(g.items.map(i => i.id), ["@inputs", "build", "docs", "@result"]);
  const loop = g.items[1];
  assert.deepEqual(loop.ids, ["write", "diff", "checks", "review"]);
  assert.equal(loop.max, 3);
  assert.equal(loop.on_exhausted, "fail");
  assert.equal(loop.until.step, "review");
});

test("build resolves the model", () => {
  const agents = { writer: { model: "flash" } };
  const fileWinsNothing = WFGraph.build(DOC, { agents });
  assert.equal(fileWinsNothing.nodes.write.model, "flash", "the named agent's model when the file's is empty");
  assert.equal(WFGraph.build(DOC, { agents, picks: { "*": "haiku" } }).nodes.write.model, "haiku");
  assert.equal(WFGraph.build(DOC, { agents, picks: { write: "sonnet", "*": "haiku" } }).nodes.write.model, "sonnet");
});

test("build resolves the engine next to the model", () => {
  const agents = { writer: { model: "flash", engine: "" }, deep: { model: "opus", engine: "claude-code" } };
  assert.equal(WFGraph.build(DOC, { agents }).nodes.write.engine, "", "nothing named: the default engine, left empty");
  const named = { steps: [{ id: "a", agent: "deep", prompt: "x" }, { id: "b", agent: { model: "opus", engine: "claude-code" }, prompt: "x" }, { id: "c", decide: "q", engine: "claude-code", model: "opus", signals: ["y", "n"] }] };
  const g = WFGraph.build(named, { agents });
  assert.equal(g.nodes.a.engine, "claude-code", "the named agent's engine");
  assert.equal(g.nodes.b.engine, "claude-code");
  assert.equal(g.nodes.c.engine, "claude-code", "a decision step names its own");
  assert.equal(WFGraph.build(DOC, { agents, enginePicks: { "*": "claude-code" } }).nodes.write.engine, "claude-code");
  assert.equal(WFGraph.build(DOC, { agents, enginePicks: { write: "opencode", "*": "claude-code" } }).nodes.write.engine, "opencode");
});

test("a run's overlay carries the engine, and an edit sets or clears it", () => {
  assert.equal(WFGraph.overlay({ steps: [{ id: "a", engine: "claude-code", model: "opus" }] }).a.engine, "claude-code");
  const doc = { steps: [{ id: "d", decide: "q", signals: ["y", "n"], model: "opus" }] };
  assert.equal(WFGraph.edit(doc, "d", { engine: "claude-code" }).steps[0].engine, "claude-code");
  assert.equal("engine" in WFGraph.edit(WFGraph.edit(doc, "d", { engine: "claude-code" }), "d", { engine: "" }).steps[0], false);
  const changed = WFGraph.edit({ steps: [{ id: "d", decide: "q", engine: "claude-code", signals: ["y", "n"] }] }, "d", { kind: "shell" });
  assert.equal("engine" in changed.steps[0], false, "an engine belongs to the step types that run a model");
});

test("build makes flow, again and data wires", () => {
  const g = WFGraph.build(DOC, {});
  const flow = g.wires.filter(w => w.kind === "flow");
  const nodeIds = Object.keys(g.nodes);
  assert.equal(flow.length, nodeIds.length - 1, "one flow wire between every neighbouring pair");
  assert.deepEqual(flow.map(w => w.from + "->" + w.to), [
    "@inputs->write", "write->diff", "diff->checks", "checks->review", "review->docs", "docs->@result"
  ]);

  const again = g.wires.filter(w => w.kind === "again");
  assert.equal(again.length, 1);
  assert.equal(again[0].from, "review");
  assert.equal(again[0].to, "write");
  assert.equal(again[0].loop, "build");

  const data = g.wires.filter(w => w.kind === "data");
  assert.ok(!data.some(w => w.from === w.to), "no step reads itself");
  const back = data.find(w => w.from === "review" && w.to === "write");
  assert.ok(back, "the writer reads the review");
  assert.equal(back.back, true, "the review comes after the writer");
  assert.deepEqual(back.names, ["output"]);
  // {{steps.build.output}} names the loop: the read comes from the loop's last step
  const fromLoop = data.find(w => w.from === "review" && w.to === "docs");
  assert.ok(fromLoop, "a read of the loop comes from its last step");
  assert.deepEqual(fromLoop.names, ["output"]);
});

test("build marks the steps that work in the run's own workspace", () => {
  const g = WFGraph.build(DOC, {});
  assert.equal(g.nodes.write.workspace, true, "an agent step needs the workspace");
  assert.equal(g.nodes.diff.workspace, true, "a diff step needs the workspace");
  assert.equal(g.nodes.checks.workspace, false, "a shell step does not");
  assert.equal(g.nodes.review.workspace, true);
  assert.equal(g.nodes.docs.workspace, true, "an agent step outside the loop too");
});

test("build cuts long text and handles a string agent", () => {
  const g = WFGraph.build(LONGDOC, {});
  assert.equal(g.nodes.long.text.length, 90);
  assert.ok(g.nodes.long.text.endsWith("\u2026"), "the cut ends in an ellipsis");
  assert.equal(g.nodes["scout-step"].agent, "scout");
  assert.equal(g.nodes["scout-step"].kind, "agent");
  assert.equal(g.nodes["scout-step"].tier, "ro");
});

test("build gives every node a tags list, the step's own or empty", () => {
  const doc = {
    vars: {},
    steps: [
      { id: "send", shell: "true", tags: ["outward"] },
      { id: "plain", shell: "true" }
    ]
  };
  const g = WFGraph.build(doc, {});
  assert.deepEqual(g.nodes.send.tags, ["outward"]);
  assert.deepEqual(g.nodes.plain.tags, []);
  // the loop's own inner steps get one too, same as a top-level step
  assert.deepEqual(WFGraph.build(DOC, {}).nodes.write.tags, []);
});

test("markPath marks the boxes and arrows a breaking run visits", () => {
  const g = WFGraph.build(BRANCHDOC, {});
  const marked = WFGraph.markPath(g, ["route", "route.b", "step_b", "step_b.done", "end"]);
  assert.deepEqual(marked.nodes, { route: true, step_b: true, "@end": true });
  const want = branchEdges(g).find(w => w.from === "route" && w.to === "step_b");
  const wireAt = i => g.wires[i];
  assert.ok(marked.wires.map(wireAt).includes(want));
  // the other branches (to step_a, step_c) and the step_b -> @end one it did not take are not marked
  assert.equal(marked.wires.length, 2);
});

test("markPath drops the round number of a loop and ignores a step the graph does not have", () => {
  const g = WFGraph.build(DOC, {});
  const marked = WFGraph.markPath(g, ["write@1", "write@1.done", "review@1", "review@1.done", "write@2"]);
  assert.deepEqual(marked.nodes, { write: true, review: true });
  const again = g.wires.find(w => w.kind === "again" && w.from === "review" && w.to === "write");
  assert.ok(marked.wires.map(i => g.wires[i]).includes(again), "the loop's own way back is marked");

  const closed = WFGraph.markPath(g, ["ghost/inner", "ghost/inner.done"]);
  assert.deepEqual(closed.nodes, {}, "a step no box here stands for marks nothing");
  assert.deepEqual(closed.wires, []);
});

test("markPath marks only a single box when the break happens at its start", () => {
  const g = WFGraph.build(BRANCHDOC, {});
  const marked = WFGraph.markPath(g, ["route"]);
  assert.deepEqual(marked.nodes, { route: true });
  assert.deepEqual(marked.wires, []);
});

test("overlay flattens loop steps", () => {
  const state = {
    steps: [
      {
        id: "build", type: "loop", status: "passed", iteration: 2, max: 3,
        steps: [
          { id: "write", status: "passed", duration_s: 12.5, cost_usd: 0.031, tokens: 900, runs: 2, output_preview: "done" },
          { id: "diff", status: "passed" }
        ]
      },
      { id: "docs", status: "pending", error: "not yet" }
    ]
  };
  const o = WFGraph.overlay(state);
  assert.equal(o.write.status, "passed");
  assert.equal(o.write.duration_s, 12.5);
  assert.equal(o.write.output_preview, "done");
  assert.equal(o.diff.status, "passed");
  assert.equal(o.build.iteration, 2);
  assert.equal(o.build.max, 3);
  assert.equal(o.docs.error, "not yet");
  assert.equal(o.docs.status, "pending");
});

test("overlay of nothing is empty", () => {
  assert.deepEqual(WFGraph.overlay(null), {});
  assert.deepEqual(WFGraph.overlay({}), {});
  assert.deepEqual(WFGraph.overlay({ steps: undefined }), {});
});

// Mirrors the three fixtures in tests/test_signals.py (ThreeWayBranch, WayBack, EndsTheRun): the branches
// and arrows wfgraph.build must draw for a step's `signals:` and `next:`.
const BRANCHDOC = {
  vars: {},
  steps: [
    { id: "route", shell: "echo deciding\necho \"SIGNAL: b\"", signals: ["a", "b", "c"],
      next: { a: "step_a", b: "step_b", c: "step_c" } },
    { id: "step_a", shell: "echo A", next: { done: "end" } },
    { id: "step_b", agent: { model: "flash", tier: "ro" }, prompt: "hi", next: { done: "end" } },
    { id: "step_c", shell: "echo C", next: { done: "end" } }
  ]
};

const WAYBACKDOC = {
  vars: {},
  steps: [
    { id: "a", shell: "...", signals: ["again", "stop"], next: { again: "a", stop: "end" } },
    { id: "never", shell: "echo should_not_run; exit 1" }
  ]
};

const ENDDOC = {
  vars: {},
  steps: [
    { id: "a", shell: "echo \"SIGNAL: x\"", signals: ["x"], next: { x: "end" } },
    { id: "b", shell: "echo should_not_run; exit 1" }
  ]
};

function branchEdges(g) { return g.wires.filter(w => w.kind === "branch"); }

test("build draws one branch edge per next entry, for a three-way branch", () => {
  const g = WFGraph.build(BRANCHDOC, {});
  assert.equal(g.nodes["@end"].kind, "end", "an end node is added once an arrow needs it");

  const branches = branchEdges(g);
  const want = [
    ["route", "step_a", "a"], ["route", "step_b", "b"], ["route", "step_c", "c"],
    ["step_a", "@end", "done"], ["step_b", "@end", "done"], ["step_c", "@end", "done"]
  ];
  want.forEach(([from, to, label]) => {
    const e = branches.find(w => w.from === from && w.to === to && w.label === label);
    assert.ok(e, `expected a branch edge ${from} -> ${to} (${label})`);
    assert.equal(e.back, false, `${from} -> ${to} is forward`);
  });
  assert.equal(branches.length, want.length);

  // route declares its own `signals` and routes all three, but `done` has no entry: the plain edge to the
  // following step in the file stays, labelled with that one fallen-through word - never `failed`, which
  // fails the run instead of falling through
  const flow = g.wires.filter(w => w.kind === "flow");
  const routeFlow = flow.find(w => w.from === "route" && w.to === "step_a");
  assert.ok(routeFlow, "route still falls through to step_a on done");
  assert.equal(routeFlow.label, "done");

  // step_a has no `signals` of its own and its only signal, `done`, already has a `next` entry: nothing
  // falls through, so there is no flow wire from it at all
  const stepAFlow = flow.find(w => w.from === "step_a" && w.to === "step_b");
  assert.equal(stepAFlow, undefined, "nothing falls through from step_a: done is routed, failed never falls through");
});

test("build marks a way back as back, and a self-jump too", () => {
  const g = WFGraph.build(WAYBACKDOC, {});
  const branches = branchEdges(g);
  const again = branches.find(w => w.from === "a" && w.to === "a" && w.label === "again");
  assert.ok(again, "a jumps back to itself on 'again'");
  assert.equal(again.back, true);
  const stop = branches.find(w => w.from === "a" && w.to === "@end" && w.label === "stop");
  assert.ok(stop);
  assert.equal(stop.back, false, "a jump to the end node is never back");

  // both of a's own signals are routed, but done falls through to the following step, "never" (failed never does)
  const flow = g.wires.filter(w => w.kind === "flow");
  const fall = flow.find(w => w.from === "a" && w.to === "never");
  assert.ok(fall);
  assert.equal(fall.label, "done");
});

test("build sends a next: end target to one shared end node", () => {
  const g = WFGraph.build(ENDDOC, {});
  assert.equal(g.nodes["@end"].kind, "end");
  const branches = branchEdges(g);
  assert.equal(branches.length, 1);
  assert.deepEqual(branches[0], { from: "a", to: "@end", kind: "branch", label: "x", back: false });
  const flow = g.wires.filter(w => w.kind === "flow");
  const fall = flow.find(w => w.from === "a" && w.to === "b");
  assert.ok(fall, "a still falls through to b on done");
  assert.equal(fall.label, "done");
});

test("build drops the plain edge once every signal has a next entry", () => {
  const doc = {
    vars: {},
    steps: [
      { id: "only", shell: "echo hi", next: { done: "end", failed: "end" } },
      { id: "after", shell: "echo after" }
    ]
  };
  const g = WFGraph.build(doc, {});
  const flow = g.wires.filter(w => w.kind === "flow");
  assert.ok(!flow.some(w => w.from === "only"), "nothing falls through: no plain edge from 'only'");
  const branches = branchEdges(g);
  assert.equal(branches.length, 2);
  assert.ok(branches.every(w => w.to === "@end"));
});

test("build without next draws no end node and no branch edges", () => {
  const g = WFGraph.build(DOC, {});
  assert.ok(!("@end" in g.nodes));
  assert.equal(branchEdges(g).length, 0);
});

test("build labels a fall-through with done, never failed", () => {
  // a step with two signals, both routed by `next`: only `done` has no entry, so only `done` falls through
  // to the following step - `failed` never does, since it fails the run instead (mcp/engine.py)
  const doc = {
    vars: {},
    steps: [
      { id: "s", shell: "echo s", signals: ["fit", "urgent"], next: { fit: "a", urgent: "b" } },
      { id: "a", shell: "echo a" },
      { id: "b", shell: "echo b" }
    ]
  };
  const g = WFGraph.build(doc, {});
  const flow = g.wires.find(w => w.kind === "flow" && w.from === "s" && w.to === "a");
  assert.ok(flow, "s falls through to the following step, a");
  assert.equal(flow.label, "done");
});

test("build draws no flow wire once a step's only signal, done, has a next entry", () => {
  const doc = {
    vars: {},
    steps: [
      { id: "only2", shell: "echo hi", next: { done: "end" } },
      { id: "after2", shell: "echo after" }
    ]
  };
  const g = WFGraph.build(doc, {});
  assert.ok(!g.wires.some(w => w.kind === "flow" && w.from === "only2"), "nothing falls through from only2");
});

test("build keeps a step without next unchanged", () => {
  const doc = {
    vars: {},
    steps: [
      { id: "a", shell: "echo a" },
      { id: "b", shell: "echo b" }
    ]
  };
  const g = WFGraph.build(doc, {});
  const flow = g.wires.find(w => w.kind === "flow" && w.from === "a" && w.to === "b");
  assert.ok(flow, "a step without next keeps its plain flow wire");
  assert.equal(flow.label, undefined);
});

// Mirrors the task's own example: sort routes to draft/decline/ask, ask loops back to sort, check routes
// to send/draft, send ends the run. ids in file order: sort, ask, draft, check, send, decline.
const LEVELDOC = {
  vars: {},
  steps: [
    { id: "sort", shell: "echo sort", signals: ["fit", "not a fit", "unclear"],
      next: { fit: "draft", "not a fit": "decline", unclear: "ask" } },
    { id: "ask", shell: "echo ask", next: { done: "sort" } },
    { id: "draft", shell: "echo draft" },
    { id: "check", shell: "echo check", signals: ["good", "redo"], next: { good: "send", redo: "draft" } },
    { id: "send", shell: "echo send", next: { done: "end" } },
    { id: "decline", shell: "echo decline" }
  ]
};

function flatten(byLevel) { return byLevel.reduce((all, lv) => all.concat(lv), []); }

test("levels places each step to the right of every forward predecessor", () => {
  const g = WFGraph.build(LEVELDOC, {});
  const byLevel = WFGraph.levels(g);
  assert.deepEqual(byLevel, [["@inputs"], ["sort"], ["ask", "draft", "decline"], ["check"], ["send"], ["@result", "@end"]]);
  assert.deepEqual(flatten(byLevel).sort(), Object.keys(g.nodes).sort(), "every item appears exactly once");
});

test("levels gives one item per level for a plain workflow with no branch wire", () => {
  const doc = {
    vars: {},
    steps: [
      { id: "a", shell: "echo a" },
      { id: "b", shell: "echo b" },
      { id: "c", shell: "echo c" }
    ]
  };
  const g = WFGraph.build(doc, {});
  const byLevel = WFGraph.levels(g);
  assert.deepEqual(byLevel, [["@inputs"], ["a"], ["b"], ["c"], ["@result"]]);
  assert.deepEqual(flatten(byLevel).sort(), Object.keys(g.nodes).sort(), "every item appears exactly once");
});

test("levels treats a loop a next jumps into as one item, the loop id", () => {
  const doc = {
    vars: {},
    steps: [
      { id: "a", shell: "echo a", signals: ["x"], next: { x: "build" } },
      { id: "build", loop: {}, steps: [{ id: "p", shell: "echo p" }, { id: "q", shell: "echo q" }] },
      { id: "c", shell: "echo c" }
    ]
  };
  const g = WFGraph.build(doc, {});
  const byLevel = WFGraph.levels(g);
  assert.deepEqual(byLevel, [["@inputs"], ["a"], ["build"], ["c"], ["@result"]]);
  assert.deepEqual(flatten(byLevel).sort(), g.items.map(i => i.id).sort(), "every top-level item appears exactly once");
});

test("branches is true only once the graph has a next: arrow", () => {
  assert.equal(WFGraph.branches(WFGraph.build(DOC, {})), false, "DOC has no next: anywhere");
  assert.equal(WFGraph.branches(WFGraph.build(BRANCHDOC, {})), true);
  assert.equal(WFGraph.branches(WFGraph.build(LEVELDOC, {})), true);
});

test("overlay carries the signal a step ended with, for the map to mark the arrow a run took", () => {
  const state = { steps: [{ id: "route", status: "passed", signal: "b" }, { id: "step_b", status: "passed", signal: "done" }] };
  const o = WFGraph.overlay(state);
  assert.equal(o.route.signal, "b");
  assert.equal(o.step_b.signal, "done");
});

test("edit changes one step and leaves the original", () => {
  const changed = WFGraph.edit(DOC, "review", { prompt: "a new prompt" });
  assert.equal(changed.steps[0].steps[3].prompt, "a new prompt");
  assert.notEqual(DOC.steps[0].steps[3].prompt, "a new prompt", "the original doc is untouched");

  const noRetry = WFGraph.edit(DOC, "write", { prompt_retry: "" });
  assert.ok(!("prompt_retry" in noRetry.steps[0].steps[0]), "an empty string removes the key");
  assert.ok("prompt_retry" in DOC.steps[0].steps[0]);

  assert.equal(WFGraph.edit(DOC, "build", { max: 2 }).steps[0].max, 2);

  const renamed = WFGraph.edit(DOC, "write", { agent: "scout" });
  assert.equal(renamed.steps[0].steps[0].agent.name, "scout");
  assert.equal(renamed.steps[0].steps[0].agent.model, "{{vars.writer}}", "the other keys are left alone");

  const replaced = WFGraph.edit(LONGDOC, "scout-step", { agent: "other" });
  assert.equal(replaced.steps[1].agent, "other", "a string agent is replaced");

  assert.throws(() => WFGraph.edit(DOC, "nope", {}), /no step named nope/);
});

// ADR 0011: the person step, triggers, and the arrow of a step whose failure the run goes on after.
test("a person step is a person box with its signals, or the one button done", () => {
  const g = WFGraph.build({
    vars: {},
    steps: [
      { id: "draft", shell: "echo draft" },
      { id: "approve", person: "Send this?\nMore words", show: "{{steps.draft.output}}", signals: ["send", "redo"], next: { send: "end", redo: "draft" } },
      { id: "ok", person: "Seen it?" }
    ]
  }, {});
  assert.equal(g.nodes.approve.kind, "person");
  assert.equal(g.nodes.approve.text, "Send this?");
  assert.deepEqual(g.nodes.approve.signals, ["send", "redo"]);
  assert.equal(g.nodes.ok.kind, "person");
  assert.deepEqual(g.nodes.ok.signals, ["done"]);
  assert.ok(!("signals" in g.nodes.draft), "other kinds get no signals field");
  assert.ok(g.wires.some(w => w.kind === "data" && w.from === "draft" && w.to === "approve"), "show: is read like a prompt");
});

test("two triggers are two boxes before the inputs, each wired to them, on the first level", () => {
  const g = WFGraph.build({
    vars: {},
    triggers: [{ every: "weekdays 08:00", dir: "~/a" }, { file: { folder: "~/inbox", pattern: "*.xlsx", var: "sheet" }, dir: "~/b" }],
    steps: [{ id: "s", shell: "echo s" }]
  }, {});
  assert.deepEqual(g.items.map(i => i.id), ["@trigger1", "@trigger2", "@inputs", "s", "@result"]);
  assert.equal(g.nodes["@trigger1"].kind, "trigger");
  assert.equal(g.nodes["@trigger1"].index, 1);
  assert.equal(g.nodes["@trigger1"].text, "Every weekdays 08:00");
  assert.equal(g.nodes["@trigger2"].text, "File *.xlsx in ~/inbox");
  ["@trigger1", "@trigger2"].forEach(t =>
    assert.ok(g.wires.some(w => w.kind === "flow" && w.from === t && w.to === "@inputs"), t + " is wired to the inputs"));
  const lv = WFGraph.levels(g);
  assert.deepEqual(lv[0], ["@trigger1", "@trigger2"]);
  assert.deepEqual(lv[1], ["@inputs"]);
});

test("a file trigger with no pattern reads File * in the folder; no triggers adds nothing", () => {
  const g = WFGraph.build({ vars: {}, triggers: [{ file: { folder: "~/in", var: "f" } }], steps: [] }, {});
  assert.equal(g.nodes["@trigger1"].text, "File * in ~/in");
  const plain = WFGraph.build(PICKDOC, {});
  assert.ok(!Object.keys(plain.nodes).some(id => id.indexOf("@trigger") === 0));
  assert.equal(plain.items[0].id, "@inputs");
  assert.deepEqual(WFGraph.levels(plain)[0], ["@inputs"]);
});

test("a step with on_error: continue lets failed fall through to the next step, by default it does not", () => {
  const mk = onError => ({
    vars: {},
    steps: [
      Object.assign({ id: "s", shell: "echo s", signals: ["fit", "urgent"], next: { fit: "a", urgent: "b" } }, onError ? { on_error: onError } : {}),
      { id: "a", shell: "echo a" },
      { id: "b", shell: "echo b" }
    ]
  });
  const fall = doc => WFGraph.build(doc, {}).wires.find(w => w.kind === "flow" && w.from === "s" && w.to === "a");
  assert.equal(fall(mk(null)).label, "done");
  assert.equal(fall(mk("stop")).label, "done");
  assert.equal(fall(mk("continue")).label, "done, failed");
});

test("a person step falls through only on the buttons it has, never on done", () => {
  const doc = {
    vars: {},
    steps: [
      { id: "p", person: "ok?", signals: ["send", "redo"], next: { send: "b" } },
      { id: "a", shell: "echo a" },
      { id: "b", shell: "echo b" }
    ]
  };
  const flow = WFGraph.build(doc, {}).wires.find(w => w.kind === "flow" && w.from === "p");
  assert.equal(flow.label, "redo");
});

test("a decision step is a decision box: its question's first line, its words as signals, read like a person step", () => {
  const doc = {
    vars: { lead: null },
    steps: [
      { id: "d", decide: "\nIs this lead a fit?\nSay yes or no.", given: "{{vars.lead}}", signals: ["yes", "no"], next: { yes: "b" } },
      { id: "a", shell: "echo a" },
      { id: "b", shell: "echo b" }
    ]
  };
  const g = WFGraph.build(doc, {});
  assert.equal(g.nodes.d.kind, "decision");
  assert.equal(g.nodes.d.text, "Is this lead a fit?");
  assert.deepEqual(g.nodes.d.signals, ["yes", "no"]);
  assert.deepEqual(g.nodes.d.reads, [{ from: "@inputs", name: "lead" }]);
  assert.equal(g.wires.find(w => w.kind === "flow" && w.from === "d").label, "no");
});

const KDOC = {
  vars: {},
  steps: [
    { id: "w", agent: { name: "writer", model: "m" }, prompt: "Is it good?", prompt_retry: "again", signals: ["ok", "bad"],
      next: { ok: "s", bad: "end" }, on_error: "continue", timeout: 60, description: "the writer" },
    { id: "s", shell: "echo hi" },
    { id: "p", person: "Send it?", show: "the draft" },
    { id: "lp", loop: {}, max: 2, steps: [{ id: "in", shell: "echo in" }] }
  ]
};

test("edit changes a step's type, carrying its text and the keys every type has", () => {
  const d = WFGraph.edit(KDOC, "w", { kind: "decision" }).steps[0];
  assert.deepEqual(d, { id: "w", decide: "Is it good?", signals: ["ok", "bad"], next: { ok: "s", bad: "end" },
                        on_error: "continue", timeout: 60, description: "the writer" });
  const a = WFGraph.edit(KDOC, "s", { kind: "agent" }).steps[1];
  assert.deepEqual(a, { id: "s", agent: "writer", prompt: "echo hi" });
  assert.equal(WFGraph.edit(KDOC, "s", { kind: "agent", agent: "scout" }).steps[1].agent, "scout");
  assert.deepEqual(WFGraph.edit(KDOC, "p", { kind: "shell" }).steps[2], { id: "p", shell: "Send it?" });
  assert.deepEqual(WFGraph.edit(KDOC, "p", { kind: "diff" }).steps[2], { id: "p", diff: true });
  assert.deepEqual(WFGraph.edit(KDOC, "s", { kind: "workflow", workflow: "lead-quote" }).steps[1], { id: "s", workflow: "lead-quote" });
  assert.deepEqual(WFGraph.edit(KDOC, "s", { kind: "person" }).steps[1], { id: "s", person: "echo hi" });
  // the same type is no change; the new type's own fields apply after the change
  assert.deepEqual(WFGraph.edit(KDOC, "s", { kind: "shell" }).steps[1], KDOC.steps[1]);
  assert.equal(WFGraph.edit(KDOC, "w", { kind: "decision", decide: "Fit?" }).steps[0].decide, "Fit?");
  assert.throws(() => WFGraph.edit(KDOC, "lp", { kind: "agent" }), /a loop cannot change type/);
  assert.equal(KDOC.steps[0].prompt, "Is it good?");   // the original is untouched
});

test("edit sets and clears a decision's, a person's and any step's own fields", () => {
  const dec = WFGraph.edit(KDOC, "w", { kind: "decision", given: "{{steps.s.output}}", model: "m2" }).steps[0];
  assert.equal(dec.given, "{{steps.s.output}}");
  assert.equal(dec.model, "m2");
  const cleared = WFGraph.edit({ steps: [dec] }, "w", { given: "", model: "", on_error: "" }).steps[0];
  assert.ok(!("given" in cleared) && !("model" in cleared) && !("on_error" in cleared));
  const p = WFGraph.edit(KDOC, "p", { person: "Ship it?", show: "" }).steps[2];
  assert.deepEqual(p, { id: "p", person: "Ship it?" });
  assert.equal(WFGraph.edit(KDOC, "s", { on_error: "continue", description: "says hi" }).steps[1].on_error, "continue");
});

test("edit sets signals and next; a removed signal leaves next, an empty value or list removes the key", () => {
  const w = WFGraph.edit(KDOC, "w", { signals: ["ok", "maybe"] }).steps[0];
  assert.deepEqual(w.signals, ["ok", "maybe"]);
  assert.deepEqual(w.next, { ok: "s" });
  const n = WFGraph.edit(KDOC, "w", { next: { ok: "", maybe: "p", failed: "end" } }).steps[0];
  assert.deepEqual(n.next, { bad: "end", maybe: "p", failed: "end" });
  const none = WFGraph.edit(KDOC, "w", { signals: [], next: {} }).steps[0];
  assert.ok(!("signals" in none) && !("next" in none));
  assert.ok(!("next" in WFGraph.edit(KDOC, "w", { next: { ok: "", bad: "" } }).steps[0]));
  assert.deepEqual(WFGraph.edit(KDOC, "s", { signals: ["a", ""], next: { a: "p" } }).steps[1], { id: "s", shell: "echo hi", signals: ["a"], next: { a: "p" } });
});

test("around lists what leads to a step and where each of its words goes, as the map draws it", () => {
  const doc = {
    vars: {},
    steps: [
      { id: "r", shell: "echo r", signals: ["pass", "fail"], next: { fail: "w" } },
      { id: "w", agent: "writer", prompt: "fix", next: { done: "r" } },
      { id: "d", decide: "Ship?", signals: ["yes", "no"], next: { no: "end" } },
      { id: "p", person: "ok?" }
    ]
  };
  const r = WFGraph.around(doc, "r");
  assert.equal(r.first, true);
  assert.deepEqual(r.before, [{ id: "w", signal: "done" }]);
  assert.deepEqual(r.after, [{ signal: "pass", to: null }, { signal: "fail", to: "w" }, { signal: "done", to: null }, { signal: "failed", to: null }]);
  assert.equal(r.fallsTo, "w");
  const w = WFGraph.around(doc, "w");
  assert.equal(w.first, false);
  assert.deepEqual(w.before, [{ id: "r", signal: "pass, done" }, { id: "r", signal: "fail" }]);
  assert.deepEqual(WFGraph.around(doc, "d").after, [{ signal: "yes", to: null }, { signal: "no", to: "end" }, { signal: "failed", to: null }]);
  const p = WFGraph.around(doc, "p");
  assert.deepEqual(p.after, [{ signal: "done", to: null }]);
  assert.equal(p.fallsTo, null);
  assert.deepEqual(p.before, [{ id: "d", signal: "yes" }]);
  const inner = WFGraph.around(KDOC, "in");
  assert.equal(inner.inLoop, "lp");
  assert.deepEqual(inner.before, [{ id: "p", signal: "" }, { id: "in", signal: "next round" }]);
});

// Mirrors workflows/game-asset.yaml: a property on look.export, a person step, a loop whose until is review.
const GDOC = {
  name: "game-asset",
  properties: [{ name: "nothing goes to Blender or Unreal before you approve the look", only_after: { what: "export", first: "look.export" } }],
  steps: [
    { id: "choose", person: "Which picture?", signals: ["first", "new pictures"], next: { first: "chosen", "new pictures": "choose" } },
    { id: "chosen", shell: "case \"{{steps.choose.signal}}\" in first) n=1;; esac" },
    { id: "build", loop: {}, max: 3, until: { step: "review", matches: "PASS" }, steps: [
      { id: "write", agent: { name: "writer", session: "writer" }, prompt: "Build.", prompt_retry: "Fix:\n{{steps.review.output}}" },
      { id: "review", agent: { name: "reviewer", session: "reviewer-{{loop.i}}" }, prompt: "Review {{ steps.chosen.output }}." }
    ] },
    { id: "look", person: "Approve?", show: "{{steps.review.output}}", signals: ["export", "change"], next: { export: "export", change: "build" } },
    { id: "export", shell: "echo $STEP_review_OUTPUT ${STEP_review_STATUS}" }
  ],
  output: "{{steps.review.output}} and {{steps.export}}"
};

test("renameStep rewrites every reference: texts, nested steps, commands, next, until, properties, output", () => {
  const r = WFGraph.renameStep(GDOC, "review", "judge");
  const w = r.steps[2].steps;
  assert.equal(w[1].id, "judge");
  assert.equal(w[0].prompt_retry, "Fix:\n{{steps.judge.output}}");
  assert.equal(r.steps[2].until.step, "judge");
  assert.equal(r.steps[3].show, "{{steps.judge.output}}");
  assert.equal(r.steps[4].shell, "echo $STEP_judge_OUTPUT ${STEP_judge_STATUS}");
  assert.equal(r.output, "{{steps.judge.output}} and {{steps.export}}");
  const l = WFGraph.renameStep(GDOC, "look", "approve-look");
  assert.deepEqual(l.properties[0], { name: GDOC.properties[0].name, only_after: { what: "export", first: "approve-look.export" } });
  assert.equal(l.steps[3].id, "approve-look");
  const c = WFGraph.renameStep(GDOC, "choose", "pick");
  assert.deepEqual(c.steps[0].next, { first: "chosen", "new pictures": "pick" });
  assert.equal(c.steps[1].shell, "case \"{{steps.pick.signal}}\" in first) n=1;; esac");
  assert.equal(GDOC.steps[0].id, "choose", "the doc itself is not changed");
  const e = WFGraph.renameStep(GDOC, "export", "ship");
  assert.deepEqual(e.properties[0].only_after, { what: "ship", first: "look.export" });
  assert.equal(e.output, "{{steps.review.output}} and {{steps.ship}}");
  assert.deepEqual(Object.keys(e), Object.keys(GDOC), "the doc's keys keep their order");
  assert.throws(() => WFGraph.renameStep(GDOC, "review", "write"), /already a step named write/);
  assert.throws(() => WFGraph.renameStep(GDOC, "review", "a b"), /only letters, digits/);
  assert.throws(() => WFGraph.renameStep(GDOC, "review", ""), /Give the step a name/);
});

test("addStep puts a starter step right after another in the same list, or first; freeId finds a free name", () => {
  const a = WFGraph.addStep(GDOC, "write", "decision", "gate");
  assert.deepEqual(a.steps[2].steps[1], { id: "gate", decide: "Ask the question here.", signals: ["yes", "no"] });
  const b = WFGraph.addStep(GDOC, null, "shell", "first");
  assert.deepEqual(b.steps[0], { id: "first", shell: "echo \"say what this step should run\"" });
  assert.equal(WFGraph.addStep(GDOC, "build", "agent", "n").steps[3].id, "n");
  assert.deepEqual(WFGraph.addStep(GDOC, "look", "person", "p").steps[4], { id: "p", person: "Ask the question here." });
  assert.throws(() => WFGraph.addStep(GDOC, "look", "agent", "review"), /already a step named review/);
  assert.throws(() => WFGraph.addStep(GDOC, "look", "agent", "x.y"), /only letters/);
  assert.throws(() => WFGraph.addStep(GDOC, "nope", "agent", "x"), /no step named nope/);
  assert.equal(WFGraph.freeId(GDOC, "step"), "step");
  const two = WFGraph.addStep(WFGraph.addStep(GDOC, null, "shell", "step"), null, "shell", "step-2");
  assert.equal(WFGraph.freeId(two, "step"), "step-3");
});

test("removeStep drops the step and the arrows to it, and refuses a step something else uses", () => {
  assert.throws(() => WFGraph.removeStep(GDOC, "chosen"), /^Error: review reads this step's output\. Change review first\.$/);
  const g = JSON.parse(JSON.stringify(GDOC)); g.steps[2].steps[1].prompt = "Review.";
  const r = WFGraph.removeStep(g, "chosen");
  assert.deepEqual(r.steps.map(s => s.id), ["choose", "build", "look", "export"]);
  assert.deepEqual(r.steps[0].next, { "new pictures": "choose" });
  const only = { steps: [{ id: "a", shell: "x", next: { done: "b" } }, { id: "b", shell: "y" }] };
  assert.equal(WFGraph.removeStep(only, "b").steps[0].next, undefined, "an emptied next is deleted");
  assert.throws(() => WFGraph.removeStep(only, "a") && WFGraph.removeStep(WFGraph.removeStep(only, "a"), "b"), /only step of the workflow/);
  assert.throws(() => WFGraph.removeStep(GDOC, "choose"), /chosen reads this step's output\. Change chosen first\./);
  assert.throws(() => WFGraph.removeStep(GDOC, "export"), /The workflow's result reads this step's output/);
  assert.throws(() => WFGraph.removeStep(GDOC, "look"), /^Error: The property “nothing goes to Blender or Unreal before you approve the look” names this step\. Change it first\.$/);
  assert.throws(() => WFGraph.removeStep(GDOC, "build"), /look reads review's output/);
  const noOut = Object.assign({}, GDOC, { output: undefined, properties: [] });
  noOut.steps = JSON.parse(JSON.stringify(GDOC.steps.filter(s => s.id !== "look" && s.id !== "export")));
  noOut.steps[2].until.step = "write";
  assert.throws(() => WFGraph.removeStep(noOut, "review"), /write reads this step's output/);
  const inLoop = { steps: [{ id: "lp", loop: {}, until: { step: "r" }, steps: [{ id: "w", shell: "x" }, { id: "r", shell: "y" }] }, { id: "z", shell: "z" }] };
  assert.throws(() => WFGraph.removeStep(inLoop, "r"), /The loop lp waits for this step to approve/);
  assert.deepEqual(WFGraph.removeStep(inLoop, "lp").steps.map(s => s.id), ["z"], "a loop goes with its inner steps");
  assert.throws(() => WFGraph.removeStep({ steps: [{ id: "a", shell: "x" }], output: "{{steps.a.output}}" }, "a"), /only step/);
  assert.throws(() => WFGraph.removeStep({ steps: [{ id: "a", shell: "x" }, { id: "b", shell: "y" }], output: "{{steps.a.output}}" }, "a"), /workflow's result reads/);
  assert.throws(() => WFGraph.removeStep({ steps: [{ id: "a", shell: "x" }, { id: "b", shell: "echo $STEP_a_OUTPUT" }] }, "a"), /b reads this step's output/);
});

test("moveStep swaps a step with its neighbour in the same list and refuses at the ends", () => {
  assert.deepEqual(WFGraph.moveStep(GDOC, "chosen", -1).steps.map(s => s.id), ["chosen", "choose", "build", "look", "export"]);
  assert.deepEqual(WFGraph.moveStep(GDOC, "write", 1).steps[2].steps.map(s => s.id), ["review", "write"]);
  assert.throws(() => WFGraph.moveStep(GDOC, "choose", -1), /choose is already the first step\./);
  assert.throws(() => WFGraph.moveStep(GDOC, "review", 1), /already the last step in the loop build/);
});

test("a parallel step is one box that lists its agents, and can be edited", () => {
  const doc = {steps: [{id: "panel", parallel: [{id: "ux", agent: {model: "flash"}, prompt: "{{steps.first.output}}"}, {id: "code", agent: "scout", prompt: "b"}], min_ok: 1}, {id: "end-it", shell: "true"}]};
  doc.steps.unshift({id: "first", shell: "true"});
  const n = WFGraph.build(doc, {agents: {scout: {model: "haiku", tier: "ro"}}, picks: {"panel.ux": "pro"}}).nodes.panel;
  assert.deepEqual(n.children.map(c => [c.id, c.name, c.model]), [["panel.ux", "ux", "pro"], ["panel.code", "code", "haiku"]]);
  assert.deepEqual(n.reads, [{from: "first", name: "output"}]);
  const more = WFGraph.edit(doc, "panel", {parallel: [...doc.steps[1].parallel, {id: "x", agent: "scout", prompt: "c"}], min_ok: 2}).steps[1];
  assert.equal(more.parallel.length, 3); assert.equal(more.min_ok, 2);
  assert.equal("min_ok" in WFGraph.edit(doc, "panel", {min_ok: 2}).steps[1], false);   // all of them is the default
  const turned = WFGraph.edit(doc, "first", {kind: "parallel"}).steps[0];
  assert.equal(turned.parallel.length, 2); assert.equal("shell" in turned, false);
  assert.equal(WFGraph.kindOf(WFGraph.edit(doc, "panel", {kind: "agent"}).steps[1]), "agent");
  assert.equal(WFGraph.addStep(doc, "panel", "parallel", "again").steps[2].parallel.length, 2);
  assert.throws(() => WFGraph.addStep({steps: [{id: "l", loop: {}, steps: [{id: "a", shell: "x"}]}]}, "a", "parallel", "p"), /inside a loop/);
});
