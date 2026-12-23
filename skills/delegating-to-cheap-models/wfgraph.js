/* The map's logic: what each step reads, the boxes and wires of a workflow, a run's state on top of it,
   and one small edit. No DOM is touched here: the page loads this with <script src>, node with require.
   A `doc` is a parsed workflow (see workflows/write-review-docs.yaml). */
(function (root) {
  "use strict";

  // a reference inside a string: {{vars.X}}, {{steps.ID.output}}, {{steps.ID.status}} (spaces inside the braces allowed)
  var VAR_RE = /\{\{\s*vars\.([A-Za-z0-9_-]+)\s*\}\}/g;
  var STEP_RE = /\{\{\s*steps\.([A-Za-z0-9_-]+)(?:\.(?!output\b|status\b)[A-Za-z0-9_-]+)?\.(output|status)\s*\}\}/g;
  // the same, in a shell command: $VAR_X / ${VAR_X} and $STEP_K_OUTPUT / ${STEP_K_STATUS}
  var SHELL_VAR_RE = /\$\{?VAR_([A-Za-z0-9_-]+)\}?/g;
  var SHELL_STEP_RE = /\$\{?STEP_([A-Za-z0-9_-]+)_(OUTPUT|STATUS)\}?/g;

  // the keys of a run's step entry that the map carries (brief A). `signal` is the word the step ended with
  // (see skills/delegate-workflows/SKILL.md "Branches"): the overlay uses it to mark the arrow a run took.
  var OVERLAY_KEYS = ["status", "duration_s", "cost_usd", "tokens", "runs", "iteration", "max",
                      "model", "engine", "agent", "child_run", "error", "output_preview", "signal"];
  var EDIT_TEXT_KEYS = ["prompt", "shell", "description", "decide", "person"];
  // a step's type: the key that makes it that type, the key that holds its main text, and every key that
  // belongs to one type only (dropped when the type changes; signals, next, on_error, timeout, ... stay)
  var KIND_KEY = { agent: "agent", shell: "shell", diff: "diff", workflow: "workflow", person: "person", decision: "decide", parallel: "parallel" };
  var MAIN_KEY = { agent: "prompt", shell: "shell", person: "person", decision: "decide" };
  var KIND_OWN_KEYS = ["agent", "prompt", "prompt_retry", "shell", "diff", "workflow", "vars", "person", "show", "decide", "given", "model", "engine", "parallel", "min_ok"];
  var MAX_PARALLEL = 8;   // the engine's own limit (MAX_PARALLEL in mcp/engine.py); the least is 2

  function has(o, k) { return !!o && Object.prototype.hasOwnProperty.call(o, k); }

  function isLoop(s) { return !!s && typeof s === "object" && has(s, "loop"); }

  // a step's type, by the key that makes it that type (the same order `build` asks in), or "loop", or ""
  function kindOf(s) {
    if (isLoop(s)) return "loop";
    if (has(s, "parallel")) return "parallel";   // drawn as one box that lists its agents
    var ks = ["agent", "shell", "diff", "workflow", "person", "decision"];
    for (var i = 0; i < ks.length; i++) if (has(s, KIND_KEY[ks[i]])) return ks[i];
    return "";
  }

  function eachStep(steps, fn) {
    (Array.isArray(steps) ? steps : []).forEach(function (s) {
      if (!s || typeof s !== "object") return;
      fn(s);
      if (isLoop(s)) eachStep(s.steps, fn);
    });
  }

  function scan(re, text, fn) {
    var m; re.lastIndex = 0;
    while ((m = re.exec(text)) !== null) {
      fn(m);
      if (m.index === re.lastIndex) re.lastIndex++;
    }
  }

  // the first line that is not blank, trimmed; longer than 90 characters is cut to 89 plus an ellipsis
  function firstLine(s) {
    if (typeof s !== "string") return "";
    var lines = s.split("\n");
    for (var i = 0; i < lines.length; i++) {
      var t = lines[i].trim();
      if (!t) continue;
      return t.length > 90 ? t.slice(0, 89) + "\u2026" : t;
    }
    return "";
  }

  function agentNameOf(agent) {
    if (typeof agent === "string") return agent;
    if (agent && typeof agent === "object" && typeof agent.name === "string") return agent.name;
    return "";
  }

  function firstNonEmpty(vals) {
    for (var i = 0; i < vals.length; i++) {
      var v = vals[i];
      if (v !== undefined && v !== null && v !== "") return String(v);
    }
    return "";
  }

  // agent.model, with one whole {{vars.X}} replaced by its default (null and missing count as empty)
  function fileModel(step, doc) {
    if (!step.agent || typeof step.agent !== "object" || typeof step.agent.model !== "string") return "";
    var m = step.agent.model.match(/^\s*\{\{\s*vars\.([A-Za-z0-9_-]+)\s*\}\}\s*$/);
    if (!m) return step.agent.model;
    var v = (doc.vars && typeof doc.vars === "object") ? doc.vars[m[1]] : undefined;
    return v === undefined || v === null ? "" : String(v);
  }

  // agent.engine (a decision step's own `engine`), with one whole {{vars.X}} replaced by its default; "" is the default engine
  function fileEngine(step, doc) {
    var e = step.agent && typeof step.agent === "object" ? step.agent.engine : step.engine;
    if (typeof e !== "string") return "";
    var m = e.match(/^\s*\{\{\s*vars\.([A-Za-z0-9_-]+)\s*\}\}\s*$/);
    if (!m) return e;
    var v = (doc.vars && typeof doc.vars === "object") ? doc.vars[m[1]] : undefined;
    return v === undefined || v === null ? "" : String(v);
  }

  // -- refs: what a step reads -------------------------------------------------
  function refs(step, doc) {
    step = step || {};
    doc = doc || {};
    var declared = (doc.vars && typeof doc.vars === "object") ? doc.vars : {};
    var sanitized = {};
    eachStep(doc.steps, function (s) {
      if (s.id === undefined) return;
      sanitized[String(s.id).replace(/[^A-Za-z0-9_]/g, "_")] = s.id;
    });

    var out = [], seen = {};
    // a parallel step reads what its agents read
    if (Array.isArray(step.parallel)) step.parallel.forEach(function (c) { refs(c, doc).forEach(function (r) { push(r.from, r.name); }); });
    function push(from, name) {
      var key = from + "\u0000" + name;
      if (seen[key]) return;
      seen[key] = true;
      out.push({ from: from, name: name });
    }

    function scanString(text, isShell) {
      var found = [];
      scan(VAR_RE, text, function (m) {
        if (has(declared, m[1])) found.push({ at: m.index, from: "@inputs", name: m[1] });
      });
      scan(STEP_RE, text, function (m) { found.push({ at: m.index, from: m[1], name: m[2] }); });
      if (isShell) {
        scan(SHELL_VAR_RE, text, function (m) {
          if (has(declared, m[1])) found.push({ at: m.index, from: "@inputs", name: m[1] });
        });
        scan(SHELL_STEP_RE, text, function (m) {
          if (has(sanitized, m[1])) found.push({ at: m.index, from: sanitized[m[1]], name: m[2].toLowerCase() });
        });
      }
      found.sort(function (a, b) { return a.at - b.at; });
      found.forEach(function (r) { push(r.from, r.name); });
    }

    ["prompt", "prompt_retry", "shell", "dir", "person", "show", "decide", "given"].forEach(function (k) {
      if (typeof step[k] === "string") scanString(step[k], k === "shell");
    });
    if (step.agent && typeof step.agent === "object") {
      ["model", "session", "tier", "engine"].forEach(function (k) {
        if (typeof step.agent[k] === "string") scanString(step.agent[k], false);
      });
    }
    if (step.vars && typeof step.vars === "object") {
      Object.keys(step.vars).forEach(function (k) {
        if (typeof step.vars[k] === "string") scanString(step.vars[k], false);
      });
    }
    return out;
  }

  // a trigger in words: `every: "weekdays 08:00"` -> "Every weekdays 08:00"; `file: {folder, pattern}` -> "File *.xlsx in ~/inbox"
  function triggerText(t) {
    if (has(t, "every")) return "Every " + String(t.every);
    if (has(t, "file")) {
      var f = t.file && typeof t.file === "object" ? t.file : {};
      return "File " + (f.pattern ? String(f.pattern) : "*") + " in " + (f.folder ? String(f.folder) : "");
    }
    return "";
  }

  // -- build: the boxes, the items in run order and the wires ------------------
  function build(doc, opts) {
    doc = doc || {};
    opts = opts || {};
    var agents = opts.agents || {};
    var picks = opts.picks || {}, enginePicks = opts.enginePicks || {};
    var nodes = {}, items = [], runOrder = [], loopIds = [], loopInfo = {}, nodeFor = {};
    var topOrder = [], topSteps = {};   // top-level step ids in file order, and the raw step each one is (brief B: arrows)

    var inputVars = [];
    if (doc.vars && typeof doc.vars === "object") {
      Object.keys(doc.vars).forEach(function (name) {
        var d = doc.vars[name];
        inputVars.push({ name: name, required: d === null, default: d === undefined ? null : d });
      });
    }
    // the triggers of a workflow (ADR 0011 decision 5): one box each, before `@inputs`, each wired to it. `index`
    // counts from 1, as the server's `GET /wf/triggers` does. A workflow without `triggers:` gets nothing here.
    var triggerIds = [];
    (Array.isArray(doc.triggers) ? doc.triggers : []).forEach(function (t, i) {
      if (!t || typeof t !== "object") return;
      var tid = "@trigger" + (i + 1);
      nodes[tid] = { id: tid, kind: "trigger", index: i + 1, text: triggerText(t) };
      items.push({ type: "node", id: tid });
      triggerIds.push(tid);
    });
    nodes["@inputs"] = { id: "@inputs", kind: "inputs", vars: inputVars };
    items.push({ type: "node", id: "@inputs" });
    runOrder.push("@inputs");

    function addNode(step, loopId) {
      var kind = has(step, "agent") ? "agent" : has(step, "shell") ? "shell"
               : has(step, "diff") ? "diff" : has(step, "workflow") ? "workflow" : has(step, "person") ? "person"
               : has(step, "decide") ? "decision" : has(step, "parallel") ? "parallel" : "";
      // what an agent step runs on: the pick made on the page, else the file, else its named agent's own
      function runsOn(st, id) {
        var name = agentNameOf(st.agent), named = has(agents, name) ? agents[name] : null;
        return { id: id, name: st.id, agent: name,
                 model: firstNonEmpty([picks[id], picks["*"], fileModel(st, doc), named ? named.model : ""]),
                 tier: firstNonEmpty([(st.agent && typeof st.agent === "object") ? st.agent.tier : "", named ? named.tier : ""]) || "ro",
                 engine: firstNonEmpty([enginePicks[id], enginePicks["*"], fileEngine(st, doc), named ? named.engine : ""]) };
      }
      var on = kind === "agent" ? runsOn(step, step.id) : { agent: "", model: "", tier: "", engine: kind === "decision" ? fileEngine(step, doc) : "" };
      nodes[step.id] = {
        id: step.id,
        kind: kind,
        agent: on.agent,
        model: on.model,
        engine: on.engine,
        tier: on.tier,
        workflow: kind === "workflow" && typeof step.workflow === "string" ? step.workflow : "",
        text: kind === "agent" ? firstLine(step.prompt) : kind === "shell" ? firstLine(step.shell)
            : kind === "person" ? firstLine(step.person) : kind === "decision" ? firstLine(step.decide) : "",
        description: typeof step.description === "string" ? step.description : "",
        reads: refs(step, doc),
        loop: loopId || null,
        // an agent or diff step runs in the run's own workspace; every other step runs wherever the run already is
        workspace: kind === "agent" || kind === "diff" || kind === "parallel",
        // a step's own `tags:` (ADR 0010 decision 2), or an empty list - the names a property can talk about
        tags: Array.isArray(step.tags) ? step.tags.filter(function (t) { return typeof t === "string"; }) : []
      };
      // a parallel step's agents, each named "<step>.<agent>" as in a run
      if (kind === "parallel") nodes[step.id].children = (Array.isArray(step.parallel) ? step.parallel : [])
        .filter(function (c) { return c && typeof c === "object"; }).map(function (c) { return runsOn(c, step.id + "." + c.id); });
      // a person step's buttons are its `signals:`, or the one button `done` (ADR 0011 decision 2); a decision's
      // outcomes are its `signals:` too (the one word its model call answers with)
      if (kind === "person" || kind === "decision") {
        var sig = Array.isArray(step.signals) ? step.signals.filter(function (w) { return typeof w === "string"; }) : [];
        nodes[step.id].signals = sig.length ? sig : ["done"];
      }
      runOrder.push(step.id);
      nodeFor[step.id] = step.id;
    }

    (Array.isArray(doc.steps) ? doc.steps : []).forEach(function (step) {
      if (!step || typeof step !== "object") return;
      topOrder.push(step.id);
      topSteps[step.id] = step;
      if (isLoop(step)) {
        var inner = Array.isArray(step.steps) ? step.steps : [];
        var ids = inner.map(function (s) { return s.id; });
        var max = step.max === undefined || step.max === null ? 3 : step.max;
        var until = step.until && typeof step.until === "object" ? step.until : {};
        var onExhausted = step.on_exhausted || "fail";
        loopInfo[step.id] = { max: max, until: until, on_exhausted: onExhausted, ids: ids };
        loopIds.push(step.id);
        inner.forEach(function (s) { addNode(s, step.id); });
        nodeFor[step.id] = ids.length ? ids[ids.length - 1] : undefined;
        items.push({ type: "loop", id: step.id, max: max, until: until, on_exhausted: onExhausted, ids: ids });
      } else {
        addNode(step, null);
        items.push({ type: "node", id: step.id });
      }
    });

    var output = typeof doc.output === "string" ? doc.output : "";
    nodes["@result"] = { id: "@result", kind: "result", text: firstLine(output), reads: refs({ prompt: output }, doc) };
    items.push({ type: "node", id: "@result" });
    runOrder.push("@result");

    // a box id for a top-level id: a plain step is its own box, a loop is the box of its last inner step
    // (the same stand-in `nodeFor` already uses for "what a box reads")
    function boxId(id) { return has(nodeFor, id) && nodeFor[id] !== undefined ? nodeFor[id] : id; }

    var topPos = {};
    topOrder.forEach(function (id, i) { topPos[id] = i; });

    // an end node is only added when some step's `next:` actually targets `end`
    var needsEnd = topOrder.some(function (id) {
      var nxt = topSteps[id] && topSteps[id].next;
      return !!nxt && typeof nxt === "object" && Object.keys(nxt).some(function (k) { return nxt[k] === "end"; });
    });
    if (needsEnd) {
      nodes["@end"] = { id: "@end", kind: "end", text: "" };
      items.push({ type: "node", id: "@end" });
      topPos["@end"] = topOrder.length;   // after every step: a jump to `end` always leaves, never loops back
    }

    var wires = [];
    triggerIds.forEach(function (tid) { wires.push({ from: tid, to: "@inputs", kind: "flow" }); });
    // the plain edge to the following item: as before for a step with no `next`. A step with `next` keeps it
    // only when one of its signals (its own `signals`, plus the always-possible `done`) has no entry in
    // `next` - the word(s) that would otherwise fall through to this same next step. `failed` falls through
    // only when the step has `on_error: continue` (the engine carries on after a failed step then); otherwise
    // a step that ends `failed` with no entry for it in `next` fails the run (`_run_branches` in mcp/engine.py),
    // so it is not part of this label. The fallen-through words are carried as the label when the step
    // declares `signals` of its own or when `failed` falls through; a bare `next` (no `signals`) draws the
    // same unlabeled edge as always.
    for (var i = 0; i < runOrder.length - 1; i++) {
      var fromId = runOrder[i], toId = runOrder[i + 1], fromStep = topSteps[fromId];
      var nxt = fromStep && fromStep.next;
      if (fromStep && nxt && typeof nxt === "object") {
        var declared = Array.isArray(fromStep.signals) ? fromStep.signals.filter(function (w) { return typeof w === "string"; }) : [];
        // a person step's words are its buttons only (no `done` unless that is the one button it has); a decision's the same
        var allSignals = fromStep.person !== undefined || fromStep.decide !== undefined ? (declared.length ? declared.slice() : ["done"])
                       : declared.concat(declared.indexOf("done") === -1 ? ["done"] : []);
        var failedFalls = fromStep.on_error === "continue";
        if (failedFalls && allSignals.indexOf("failed") === -1) allSignals.push("failed");
        var missing = allSignals.filter(function (w) { return (w !== "failed" || failedFalls) && !has(nxt, w); });
        if (missing.length) {
          var flow = { from: fromId, to: toId, kind: "flow" };
          if (declared.length || missing.indexOf("failed") !== -1) flow.label = missing.join(", ");
          wires.push(flow);
        }
      } else {
        wires.push({ from: fromId, to: toId, kind: "flow" });
      }
    }
    // the arrows of `next:` themselves, one per entry, in file order
    topOrder.forEach(function (sid) {
      var nxt = topSteps[sid].next;
      if (!nxt || typeof nxt !== "object") return;
      var fromBox = boxId(sid);
      Object.keys(nxt).forEach(function (sig) {
        var target = nxt[sig], toBox = target === "end" ? "@end" : boxId(target);
        var toPos = target === "end" ? topPos["@end"] : topPos[target];
        wires.push({ from: fromBox, to: toBox, kind: "branch", label: sig, back: toPos !== undefined && toPos <= topPos[sid] });
      });
    });
    loopIds.forEach(function (lid) {
      var ids = loopInfo[lid].ids;
      if (ids.length) wires.push({ from: ids[ids.length - 1], to: ids[0], kind: "again", loop: lid });
    });

    var pos = {};
    runOrder.forEach(function (id, i) { pos[id] = i; });
    runOrder.forEach(function (reader) {
      if (reader === "@inputs") return;
      var node = nodes[reader];
      if (!node || !node.reads) return;
      var bySource = {}, sourceOrder = [];
      node.reads.forEach(function (r) {
        var src;
        if (r.from === "@inputs") src = "@inputs";
        else if (has(nodes, r.from)) src = r.from;
        else if (has(nodeFor, r.from) && nodeFor[r.from] !== undefined) src = nodeFor[r.from];
        else return;
        if (src === reader) return;   // a step reading itself
        if (!bySource[src]) { bySource[src] = { names: [], seen: {} }; sourceOrder.push(src); }
        if (!bySource[src].seen[r.name]) { bySource[src].seen[r.name] = true; bySource[src].names.push(r.name); }
      });
      sourceOrder.forEach(function (src) {
        wires.push({ from: src, to: reader, kind: "data", names: bySource[src].names, back: pos[src] > pos[reader] });
      });
    });

    return { items: items, nodes: nodes, wires: wires };
  }

  // A level is a column of top-level items. A loop counts as one item. The longest path of
  // flow and forward branch wires puts each item to the right of all its predecessors.
  // Result and any End box share the last column, regardless of where a branch finishes.
  function levels(graph) {
    graph = graph || {};
    var gitems = Array.isArray(graph.items) ? graph.items : [];
    var gnodes = graph.nodes || {};
    var gwires = Array.isArray(graph.wires) ? graph.wires : [];

    // a node id stands for its loop when it is inside one, else for itself
    function topIdOf(id) {
      var n = gnodes[id];
      return n && n.loop ? n.loop : id;
    }

    var order = gitems.map(function (it) { return it.id; });
    var indexOf = {};
    order.forEach(function (id, i) { indexOf[id] = i; });

    var preds = {};
    order.forEach(function (id) { preds[id] = []; });
    gwires.forEach(function (w) {
      var counts = w.kind === "flow" || (w.kind === "branch" && w.back === false);
      if (!counts) return;
      var from = topIdOf(w.from), to = topIdOf(w.to);
      if (from === to || !has(indexOf, from) || !has(indexOf, to)) return;
      preds[to].push(from);
    });

    var level = {};
    order.forEach(function (id, i) {
      if (id === "@result" || id === "@end") return;   // placed below, after every other item is settled
      if (gnodes[id] && gnodes[id].kind === "trigger") { level[id] = 0; return; }   // triggers precede "@inputs"
      if (i === 0) { level[id] = 0; return; }           // "@inputs"
      var ps = preds[id];
      if (ps.length) {
        var best = -1;
        ps.forEach(function (p) { if (has(level, p) && level[p] > best) best = level[p]; });
        level[id] = best + 1;
      } else {
        level[id] = level[order[i - 1]] + 1;
      }
    });
    if (has(indexOf, "@result")) {
      var last = -1;
      order.forEach(function (id) { if (has(level, id) && level[id] > last) last = level[id]; });
      level["@result"] = last + 1;
      if (has(indexOf, "@end")) level["@end"] = level["@result"];
    }

    var byLevel = [];
    order.forEach(function (id) {
      var lv = level[id];
      while (byLevel.length <= lv) byLevel.push([]);
      byLevel[lv].push(id);
    });
    return byLevel;
  }

  // -- branches: true once the graph has at least one `next:` arrow -----------
  function branches(graph) {
    return !!(graph && Array.isArray(graph.wires) && graph.wires.some(function (w) { return w.kind === "branch"; }));
  }

  // -- overlay: a run's state, by step id, at any depth ------------------------
  function overlay(state) {
    var out = {};
    if (!state || !Array.isArray(state.steps)) return out;
    (function walk(entries) {
      (entries || []).forEach(function (e) {
        if (!e || e.id === undefined) return;
        var o = {};
        OVERLAY_KEYS.forEach(function (k) { if (has(e, k)) o[k] = e[k]; });
        out[e.id] = o;
        if (Array.isArray(e.steps)) walk(e.steps);
      });
    })(state.steps);
    return out;
  }

  // -- markPath: the boxes and arrows of a broken property's run, for the map (ADR 0010 decision 7) --------
  // One item of a `Finding.path` (see `mcp/verify/check.py` `_label`), reduced to the id of a box this graph
  // can show: a plain step id stays as it is; "<id>.<signal>" (a step ending) drops the signal; a child
  // workflow's step ("<outer>/<inner>...") is reduced to the outer step's own box; a loop round
  // ("<id>@<round>") drops the round. The literal "end" (a liveness property still owed when the run passed)
  // maps to "@end" when the graph has one, else it names no box.
  function pathBoxId(item) {
    if (item === "end") return "@end";
    var dot = item.indexOf(".");
    var idPart = dot === -1 ? item : item.slice(0, dot);
    return idPart.split("/")[0].replace(/@\d+$/, "");
  }

  // The boxes the path visits (that this graph has) and, between each consecutive pair of different boxes,
  // every flow/branch/again wire that connects them - the arrows a run actually follows, never a "what a
  // box reads" data wire. The page dims everything else and marks these.
  function markPath(graph, path) {
    graph = graph || {};
    var gnodes = graph.nodes || {}, gwires = graph.wires || [];
    var nodes = {}, wireIdx = [], seenPair = {}, prev = null;
    (path || []).forEach(function (item) {
      var id = pathBoxId(item);
      if (!has(gnodes, id)) { prev = null; return; }
      nodes[id] = true;
      if (prev && prev !== id) {
        var key = prev + "\u0000" + id;
        if (!seenPair[key]) {
          seenPair[key] = true;
          gwires.forEach(function (w, i) {
            if (w.from === prev && w.to === id && (w.kind === "flow" || w.kind === "branch" || w.kind === "again")) wireIdx.push(i);
          });
        }
      }
      prev = id;
    });
    return { nodes: nodes, wires: wireIdx };
  }

  // -- edit: one step of a copy of the doc ------------------------------------
  function edit(doc, id, changes) {
    var copy = JSON.parse(JSON.stringify(doc));
    var step = null;
    eachStep(copy ? copy.steps : [], function (s) { if (!step && s.id === id) step = s; });
    if (!step) throw new Error("no step named " + id);
    changes = changes || {};
    // the type first, so the other changes land on the step's new shape
    if (has(changes, "kind") && changes.kind !== kindOf(step)) {
      if (isLoop(step)) throw new Error("a loop cannot change type");
      if (!has(KIND_KEY, changes.kind)) throw new Error("no step type " + changes.kind);
      var text = MAIN_KEY[kindOf(step)] ? step[MAIN_KEY[kindOf(step)]] : "";
      KIND_OWN_KEYS.forEach(function (k) { delete step[k]; });
      var kind = changes.kind, main = MAIN_KEY[kind];
      if (kind === "agent") step.agent = has(changes, "agent") && changes.agent ? changes.agent : "writer";
      else if (kind === "diff") step.diff = true;
      else if (kind === "workflow") step.workflow = changes.workflow || "";
      else if (kind === "parallel") step.parallel = JSON.parse(JSON.stringify(STARTER.parallel.parallel));
      if (main) step[main] = typeof text === "string" ? text : "";
    }
    EDIT_TEXT_KEYS.forEach(function (k) { if (has(changes, k)) step[k] = changes[k]; });
    ["given", "model", "engine", "show", "on_error"].forEach(function (k) {
      if (!has(changes, k)) return;
      if (changes[k] === "") delete step[k]; else step[k] = changes[k];
    });
    if (has(changes, "parallel") && kindOf(step) === "parallel") step.parallel = JSON.parse(JSON.stringify(changes.parallel));
    if (has(changes, "min_ok") && kindOf(step) === "parallel") { if (changes.min_ok >= 1 && changes.min_ok < step.parallel.length) step.min_ok = changes.min_ok; else delete step.min_ok; }
    if (has(step, "min_ok") && Array.isArray(step.parallel) && step.min_ok >= step.parallel.length) delete step.min_ok;   // all of them is the default
    if (has(changes, "workflow") && kindOf(step) === "workflow") step.workflow = changes.workflow;
    if (has(changes, "signals")) {
      var now = (changes.signals || []).filter(function (w) { return typeof w === "string" && w !== ""; });
      var gone = (Array.isArray(step.signals) ? step.signals : []).filter(function (w) { return now.indexOf(w) === -1; });
      if (now.length) step.signals = now; else delete step.signals;
      if (step.next && typeof step.next === "object") gone.forEach(function (w) { delete step.next[w]; });
    }
    if (has(changes, "next")) {
      var nx = step.next && typeof step.next === "object" ? step.next : {};
      Object.keys(changes.next || {}).forEach(function (w) {
        if (changes.next[w] === "" || changes.next[w] == null) delete nx[w]; else nx[w] = changes.next[w];
      });
      step.next = nx;
    }
    if (step.next && typeof step.next === "object" && !Object.keys(step.next).length) delete step.next;
    if (has(changes, "prompt_retry")) {
      if (changes.prompt_retry === "") delete step.prompt_retry;
      else step.prompt_retry = changes.prompt_retry;
    }
    if (has(changes, "max")) step.max = changes.max;
    if (has(changes, "agent")) {
      if (step.agent && typeof step.agent === "object") step.agent.name = changes.agent;
      else step.agent = changes.agent;
    }
    return copy;
  }

  // -- around: what leads to a step and where each of its words goes, for the side panel ------------------
  // `before` is every flow/branch/"goes again" wire the map draws into the step (from another step, with the
  // word on it, "" for a plain one); `first` is true when the inputs lead straight to it. `after` is one row
  // per word the step can end with (its signals, plus `done` and `failed` as the engine has them: a person
  // step only its buttons, a decision its words and `failed`), `to` its `next` entry or null (falls through
  // to `fallsTo`, the step written after it, null for the last). `inLoop` is the loop it sits in, if any:
  // the engine follows `next` only between top-level steps.
  function around(doc, id) {
    doc = doc || {};
    var graph = build(doc), before = [], first = false;
    graph.wires.forEach(function (w) {
      if (w.to !== id || (w.kind !== "flow" && w.kind !== "branch" && w.kind !== "again")) return;
      if (w.from === "@inputs") { first = true; return; }
      if (String(w.from).charAt(0) === "@") return;
      before.push({ id: w.from, signal: w.kind === "again" ? "next round" : (w.label || "") });
    });
    var step = null, siblings = [], inLoop = null;
    (function find(list, loopId) {
      (Array.isArray(list) ? list : []).forEach(function (s) {
        if (!s || typeof s !== "object" || step) return;
        if (s.id === id) { step = s; siblings = list; inLoop = loopId; return; }
        if (isLoop(s)) find(s.steps, s.id);
      });
    })(doc.steps, null);
    if (!step) return { before: before, first: first, after: [], fallsTo: null, inLoop: null };
    var k = kindOf(step), declared = Array.isArray(step.signals) ? step.signals.filter(function (w) { return typeof w === "string"; }) : [];
    var words = k === "person" ? (declared.length ? declared.slice() : ["done"])
              : k === "decision" ? declared.concat(["failed"])
              : declared.concat(["done", "failed"]);
    var nxt = step.next && typeof step.next === "object" ? step.next : {}, seen = {};
    var after = words.filter(function (w) { if (seen[w]) return false; seen[w] = true; return true; })
      .map(function (w) { return { signal: w, to: has(nxt, w) ? nxt[w] : null }; });
    var i = siblings.indexOf(step), following = siblings[i + 1];
    return { before: before, first: first, after: after, fallsTo: following ? following.id : null, inLoop: inLoop };
  }

  // -- adding, removing, renaming and moving a step, each on a copy of the doc; each throws a sentence when it cannot --
  var STARTER = { agent: { agent: "writer", prompt: "Say what this step should do." }, shell: { shell: "echo \"say what this step should run\"" },
                  decision: { decide: "Ask the question here.", signals: ["yes", "no"] }, person: { person: "Ask the question here." },
                  parallel: { parallel: [{ id: "one", agent: "scout", prompt: "Say what this agent should do." }, { id: "two", agent: "scout", prompt: "Say what this agent should do." }] } };

  // where a step sits: the list that holds it, its place there and the loop around it (null at the top level)
  function locate(doc, id) {
    var out = null;
    (function find(list, loop) {
      (Array.isArray(list) ? list : []).forEach(function (s, i) {
        if (out || !s || typeof s !== "object") return;
        if (s.id === id) out = { list: list, index: i, step: s, loop: loop };
        else if (isLoop(s)) find(s.steps, s);
      });
    })(doc && doc.steps, null);
    return out;
  }

  function mustFind(doc, id) { var p = locate(doc, id); if (!p) throw new Error("There is no step named " + id + "."); return p; }

  function checkId(doc, id) {
    if (typeof id !== "string" || !id.trim()) throw new Error("Give the step a name.");
    if (!/^[A-Za-z0-9_-]+$/.test(id)) throw new Error("A step's name can hold only letters, digits, - and _.");
    if (locate(doc, id)) throw new Error("There is already a step named " + id + ".");
  }

  function freeId(doc, base) {
    base = base || "step";
    if (!locate(doc, base)) return base;
    for (var n = 2; ; n++) if (!locate(doc, base + "-" + n)) return base + "-" + n;
  }

  // every string in `v`, with `fn(text, key)` applied (key: the nearest object key above it)
  function mapStrings(v, fn, key) {
    if (typeof v === "string") return fn(v, key);
    if (Array.isArray(v)) return v.map(function (x) { return mapStrings(x, fn, key); });
    if (v && typeof v === "object") { Object.keys(v).forEach(function (k) { v[k] = mapStrings(v[k], fn, k); }); return v; }
    return v;
  }

  // {{steps.ID.…}} / {{steps.ID}} in any text, and $STEP_ID_OUTPUT / ${STEP_ID_STATUS} in a command
  function stepRe(id) { return new RegExp("(\\{\\{\\s*steps\\.)" + id + "(?=\\.|\\s*\\}\\})", "g"); }
  function shellRe(id) { return new RegExp("(\\$\\{?STEP_)" + id.replace(/[^A-Za-z0-9_]/g, "_") + "(?=_(?:OUTPUT|STATUS))", "g"); }
  function mentions(v, id) {
    var hit = false;
    if (v === undefined) return false;
    mapStrings(JSON.parse(JSON.stringify(v)), function (t, k) {
      if (stepRe(id).test(t) || (k === "shell" && shellRe(id).test(t))) hit = true;
      return t;
    });
    return hit;
  }
  // a property names a step as `id` or `id.signal` in any of its values but `name`
  function propNames(p, id) {
    var hit = false;
    Object.keys(p || {}).forEach(function (k) {
      if (k !== "name" && p[k] !== undefined) mapStrings(JSON.parse(JSON.stringify(p[k])), function (t) { if (t === id || t.indexOf(id + ".") === 0) hit = true; return t; });
    });
    return hit;
  }

  function addStep(doc, afterId, kind, id) {
    var copy = JSON.parse(JSON.stringify(doc || {}));
    if (!has(STARTER, kind)) throw new Error("A new step can be an agent, agents side by side, a command, a decision or a person.");
    checkId(copy, id);
    var step = Object.assign({ id: id }, JSON.parse(JSON.stringify(STARTER[kind])));
    if (afterId == null) { if (!Array.isArray(copy.steps)) copy.steps = []; copy.steps.unshift(step); return copy; }
    var p = mustFind(copy, afterId);
    if (kind === "parallel" && p.loop) throw new Error("Agents side by side cannot sit inside a loop.");
    p.list.splice(p.index + 1, 0, step);
    return copy;
  }

  function removeStep(doc, id) {
    var copy = JSON.parse(JSON.stringify(doc || {})), p = mustFind(copy, id);
    if (p.list.length < 2) throw new Error(id + " is the only step " + (p.loop ? "in the loop " + p.loop.id : "of the workflow") + ". Add another step first.");
    var gone = [];
    eachStep([p.step], function (s) { gone.push(s.id); });
    p.list.splice(p.index, 1);
    gone.forEach(function (g) {
      eachStep(copy.steps, function (s) {
        var own = JSON.parse(JSON.stringify(s));
        if (isLoop(own)) delete own.steps;
        if (mentions(own, g)) throw new Error(s.id + " reads " + (g === id ? "this step's" : g + "'s") + " output. Change " + s.id + " first.");
        if (isLoop(s) && s.until && s.until.step === g) throw new Error("The loop " + s.id + " waits for " + (g === id ? "this step" : g) + " to approve. Change " + s.id + " first.");
      });
      if (mentions(copy.output, g)) throw new Error("The workflow's result reads " + (g === id ? "this step's" : g + "'s") + " output. Change the result first.");
      (Array.isArray(copy.properties) ? copy.properties : []).forEach(function (pr) {
        if (propNames(pr, g)) throw new Error("The property “" + (pr.name || "unnamed") + "” names " + (g === id ? "this step" : g) + ". Change it first.");
      });
    });
    eachStep(copy.steps, function (s) {
      if (!s.next || typeof s.next !== "object") return;
      Object.keys(s.next).forEach(function (w) { if (gone.indexOf(s.next[w]) !== -1) delete s.next[w]; });
      if (!Object.keys(s.next).length) delete s.next;
    });
    return copy;
  }

  function renameStep(doc, id, newId) {
    var copy = JSON.parse(JSON.stringify(doc || {})), p = mustFind(copy, id);
    if (newId === id) return copy;
    checkId(copy, newId);
    var props = copy.properties;
    Object.keys(copy).forEach(function (top) {
      if (top !== "properties") copy[top] = mapStrings(copy[top], function (t, k) {
        t = t.replace(stepRe(id), function (m, a) { return a + newId; });
        return k === "shell" ? t.replace(shellRe(id), function (m, a) { return a + newId.replace(/[^A-Za-z0-9_]/g, "_"); }) : t;
      }, top);
    });
    p.step.id = newId;
    eachStep(copy.steps, function (s) {
      if (s.next && typeof s.next === "object") Object.keys(s.next).forEach(function (w) { if (s.next[w] === id) s.next[w] = newId; });
      if (isLoop(s) && s.until && s.until.step === id) s.until.step = newId;
    });
    (Array.isArray(props) ? props : []).forEach(function (pr) {
      Object.keys(pr || {}).forEach(function (k) {
        if (k !== "name") pr[k] = mapStrings(pr[k], function (t) { return t === id ? newId : t.indexOf(id + ".") === 0 ? newId + t.slice(id.length) : t; });
      });
    });
    return copy;
  }

  function moveStep(doc, id, dir) {
    var copy = JSON.parse(JSON.stringify(doc || {})), p = mustFind(copy, id), j = p.index + dir;
    if (j < 0) throw new Error(id + " is already the first step" + (p.loop ? " in the loop " + p.loop.id : "") + ".");
    if (j >= p.list.length) throw new Error(id + " is already the last step" + (p.loop ? " in the loop " + p.loop.id : "") + ".");
    p.list[p.index] = p.list[j]; p.list[j] = p.step;
    return copy;
  }

  var WFGraph = { refs: refs, build: build, levels: levels, branches: branches, overlay: overlay, edit: edit, markPath: markPath,
                  around: around, kindOf: kindOf, locate: locate, freeId: freeId, addStep: addStep, removeStep: removeStep, MAX_PARALLEL: MAX_PARALLEL,
                  renameStep: renameStep, moveStep: moveStep };

  if (typeof window !== "undefined") window.WFGraph = WFGraph;
  if (typeof module !== "undefined" && module.exports) module.exports = WFGraph;
})(typeof globalThis !== "undefined" ? globalThis : this);
