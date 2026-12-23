/* Shared run and workflow map. Layout and routing use unscaled box sizes and need no DOM. */
(function (root) {
  "use strict";

  var KIND_LABEL = { agent: "Agent", shell: "Command", diff: "Changes", workflow: "Workflow",
                      inputs: "Inputs", result: "Result", end: "Ends the run", person: "Person", trigger: "Starts",
                      decision: "\u25C6 Decision", parallel: "Side by side" };
  var STATE_WORD = { passed: "Passed", failed: "Failed", crashed: "Crashed", stopped: "Stopped",
                      running: "Running", starting: "Starting", pending: "Waiting", skipped: "Skipped",
                      exhausted: "Gave up" };
  var LOOP_STATE_WORD = { exhausted: "gave up", passed: "approved", running: "running", failed: "failed" };

  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }

  // the side panel's one line about where a step works: an agent or diff step (WFGraph.build's `workspace: true`)
  // works in the run's own copy of the files; every other step runs wherever the run already is.
  function workspaceLine(node) {
    return node && node.workspace ? "Works in the run's own copy of the files" : "Runs in the start folder";
  }

  // a box's text shows words, not templates: {{vars.X}} -> [X], {{steps.ID.output}} -> [what ID said], etc.
  // (the graph's own `text` is untouched; this only changes what is displayed in a box)
  function humanizeText(s) {
    if (s == null) return s;
    return String(s).replace(/\{\{\s*([\s\S]*?)\s*\}\}/g, function (m, inner) {
      var t = String(inner).trim(), mm;
      if ((mm = /^vars\.([A-Za-z0-9_-]+)$/.exec(t))) return mm[1] === "dir" ? "[the folder]" : "[" + mm[1] + "]";
      if ((mm = /^steps\.([A-Za-z0-9_-]+)\.output$/.exec(t))) return "[what " + mm[1] + " said]";
      if ((mm = /^steps\.([A-Za-z0-9_-]+)\.status$/.exec(t))) return "[how " + mm[1] + " ended]";
      if (t === "run.diff") return "[the changes]";
      if (t === "run.dir") return "[the folder]";
      if (t === "loop.i") return "[round]";
      return "[" + t + "]";
    });
  }

  function fmtDur(s) {
    if (s === undefined || s === null) return "";
    s = Math.max(0, Math.round(s));
    return s < 60 ? s + " s" : Math.floor(s / 60) + " min " + (s % 60) + " s";
  }
  function fmtCost(c) {
    if (c === undefined || c === null) return "";
    return c === 0 ? "$0" : c < 0.01 ? "$" + c.toFixed(4) : "$" + c.toFixed(2);
  }
  function statusLine(ov) {
    if (!ov || !ov.status) return "";
    if (ov.status === "waiting") return "waits for an answer";
    return [STATE_WORD[ov.status] || ov.status, fmtDur(ov.duration_s), fmtCost(ov.cost_usd)].filter(Boolean).join(" · ");
  }

  // what a box reads, as chips: an input's name, or an earlier step's id, each once
  function chipLabels(reads) {
    var out = [], seen = {};
    (reads || []).forEach(function (r) {
      var label = r.from === "@inputs" ? r.name : r.from;
      if (!seen[label]) { seen[label] = true; out.push(label); }
    });
    return out;
  }

  function nodeInnerHTML(node, ov, opts) {
    var label = KIND_LABEL[node.kind] || node.kind;
    // an id that starts with "@" (the inputs and result boxes) is never shown
    var showId = node.id && String(node.id).charAt(0) !== "@";
    var html = '<div class="wfm-head"><span class="wfm-kind">' + esc(label) + '</span>' +
      (showId ? '<span class="wfm-id">' + esc(node.id) + '</span>' : '') + '</div>';
    // a step's tags (ADR 0010 decision 2), one small mark each - never on the inputs/result/end boxes, which
    // are not steps and so never carry one
    if (node.tags && node.tags.length) {
      html += '<div class="wfm-tags">' + node.tags.map(function (t) { return '<span class="wfm-tag">#' + esc(t) + '</span>'; }).join('') + '</div>';
    }
    html += '<div class="wfm-body">';
    if (node.kind === "agent") {
      var model = (ov && ov.model) || node.model, agent = (ov && ov.agent) || node.agent;   // a run's box names what really ran
      var mn = model && typeof opts.modelName === "function" ? opts.modelName(model) : model;
      // no named agent: show only the model's name, not "No named agent"
      var eng = (ov && ov.engine) || node.engine, en = eng && eng !== "opencode" && typeof opts.engineName === "function" ? opts.engineName(eng) : "";   // the default engine goes unsaid
      var displayName = agent && opts.agentName ? opts.agentName(agent) : agent;
      var agentText = agent ? esc(displayName) + (mn ? " · " + esc(mn) : "") : esc(mn || "");
      if (en) agentText += (agentText ? " · " : "") + esc(en);
      if (agentText) html += '<div class="wfm-agent">' + agentText + '</div>';
    }
    if (node.kind === "workflow" && node.workflow) html += '<div class="wfm-agent">' + esc(node.workflow) + '</div>';
    if (node.kind === "shell" && opts.selected !== node.id) {
      html += '<div class="wfm-text">Runs a command</div>';
    } else if (node.text && node.kind === "trigger") {
      // Show the folder name. The tooltip keeps the full location.
      var full = String(node.text), m = /^(.* in )(\/.*)$/.exec(full), parts = m ? m[2].split("/").filter(Boolean) : [];
      var shown = m && parts.length ? m[1] + parts[parts.length - 1] : full;
      html += '<div class="wfm-text" title="' + esc(full) + '">' + esc(shown) + '</div>';
    } else if (node.text) html += '<div class="wfm-text">' + esc(humanizeText(node.text)) + '</div>';
    if (node.kind === "inputs") {
      html += '<ul class="wfm-vars">' + (node.vars || []).map(function (v) {
        return '<li>' + esc(v.name) + (v.required ? ' <span class="req">required</span>' : '') + '</li>';
      }).join('') + '</ul>';
    }
    // the agents of a parallel step, one line each
    if (node.children && node.children.length) html += childList(node, opts);
    // a person step's buttons, or a decision's words, one small mark each (ADR 0011 decision 2)
    if ((node.kind === "person" || node.kind === "decision") && node.signals && node.signals.length) {
      html += '<div class="wfm-chips wfm-signals">' + node.signals.map(function (w) { return '<span class="wfm-chip">' + esc(w) + '</span>'; }).join('') + '</div>';
    }
    var chips = opts.allLinks || opts.selected === node.id ? chipLabels(node.reads) : [];
    if (chips.length) html += '<div class="wfm-chips">' + chips.map(function (c) { return '<span class="wfm-chip">' + esc(c) + '</span>'; }).join('') + '</div>';
    html += '</div>';
    var line = statusLine(ov);
    if (line) html += '<div class="wfm-status">' + esc(line) + '</div>';
    // a trigger says whether the machine has it switched on, when the page gave the server's list
    if (node.kind === "trigger" && Array.isArray(opts.triggers)) {
      var tr = opts.triggers.filter(function (t) { return t && t.index === node.index; })[0];
      if (tr) html += '<div class="wfm-status wfm-onoff ' + (tr.on ? "on" : "off") + '">' + (tr.on ? "on" : "off") + '</div>';
    }
    return html;
  }

  // a parallel step's agents: their names and models, or in a run (`states`: each one's state by id) their state
  function childList(node, opts, states) {
    return '<ul class="wfm-kids">' + (node.children || []).map(function (c) {
      var st = states && states[c.id] && states[c.id].status, model = c.model && opts && typeof opts.modelName === "function" ? opts.modelName(c.model) : c.model;
      return '<li><b>' + esc(c.name) + '</b><span>' + esc(states ? STATE_WORD[st] || "Waiting" : model || "") + '</span></li>';
    }).join('') + '</ul>';
  }

  function renderNode(id, graph, opts, overlay) {
    var node = (graph.nodes || {})[id];
    if (!node) return null;
    var ov = overlay[id] || {};
    var box = document.createElement("button");
    box.type = "button";
    box.className = "wfm-node k-" + node.kind;
    box.dataset.id = id;
    if (ov.status) box.classList.add("st-" + ov.status);
    if (opts.selected === id) box.classList.add("sel");
    // a pressed broken property (ADR 0010 decision 7, `WFGraph.markPath`): its run's own boxes stand out,
    // every other box is dimmed. Absent `opts.marked`, a box is drawn exactly as it always was.
    if (opts.marked) box.classList.add(opts.marked.nodes && opts.marked.nodes[id] ? "marked" : "dimmed");
    box.innerHTML = opts.nodeContent ? opts.nodeContent(node, ov) : nodeInnerHTML(node, ov, opts);
    return box;
  }

  function renderLoop(item, graph, opts, overlay) {
    var frame = document.createElement("div");
    frame.className = "wfm-loop";
    frame.dataset.id = item.id;
    var ov = overlay[item.id] || {};
    var head = document.createElement("button");
    head.type = "button";
    head.className = "wfm-loop-head";
    head.dataset.id = item.id;
    if (ov.status) head.classList.add("st-" + ov.status);
    if (opts.selected === item.id) head.classList.add("sel");
    if (opts.marked) {
      var anyMarked = (item.ids || []).some(function (id) { return opts.marked.nodes && opts.marked.nodes[id]; });
      head.classList.add(anyMarked ? "marked" : "dimmed");
    }
    var until = item.until || {};
    var text = "Repeats up to " + (item.max || 3) + " times" + (until.step ? " until " + esc(until.step) + " approves" : "");
    if (ov.iteration !== undefined && ov.iteration !== null && ov.max !== undefined && ov.max !== null) {
      text += " · round " + ov.iteration + " of " + ov.max;
    }
    // a run's frame ends with its state in words after the round
    var stateWord = LOOP_STATE_WORD[ov.status];
    if (stateWord) text += " · " + stateWord;
    head.innerHTML = opts.loopContent ? opts.loopContent(item, ov) : text;
    frame.appendChild(head);
    return frame;
  }

  // Plan the gaps before positioning boxes. Each bend gets a vertical channel.
  // Leave the end of the gap clear for the words on incoming horizontal segments.
  const PAD = 20, CHANNEL = 8, LANE = 24;
  function wireText(w) {
    if (w.kind === "again") return "goes again";
    return w.label && w.label + (w.back ? " · up to 20 times" : "");
  }

  function plan(columns, wires) {
    const level = {}, incoming = {}, outgoing = {}, items = [];
    const gaps = columns.map(() => ({ count: 0, word: 0 }));
    columns.forEach((ids, i) => ids.forEach(id => {
      level[id] = i;
      incoming[id] = [];
      outgoing[id] = [];
    }));
    let long = 0, back = 0;
    wires.forEach((w, index) => {
      const a = level[w.from], b = level[w.to];
      if (a == null || b == null) return;
      const kind = w.back || b <= a ? "back" : b === a + 1 ? "adjacent" : "long";
      const text = wireText(w);
      const width = text ? w.wordWidth || Math.ceil(7 * text.length + 10) : 0;
      const lane = kind === "back" ? back++ : kind === "long" ? long++ : null;
      // A word wider than one step can outgrow a short return or jump. Give it
      // the same room beside the target as an ordinary branch.
      const onEntry = b === a + 1 || (b > 0 && width > 240);
      const item = { wire: index, kind, lane, text, width, onEntry, a, b, from: w.from, to: w.to };
      items.push(item);
      outgoing[w.from].push(item);
      incoming[w.to].push(item);
      gaps[a].count++;
      if (onEntry) gaps[b - 1].word = Math.max(gaps[b - 1].word, width);
      if (kind !== "adjacent" && b) gaps[b - 1].count++;
    });
    return { items, incoming, outgoing, gaps, long, back };
  }

  // Keep the first row aligned across columns. A clear strip after it carries
  // forward jumps, even when a column holds a tall loop or several siblings.
  function layout(columns, sizes, wires, header = 0) {
    if (!columns.length) return { boxes: {}, width: 280, height: header + PAD, entries: [] };
    const p = plan(columns, wires), boxes = {}, rows = [];
    columns.forEach(ids => ids.forEach((id, row) => {
      const inputs = p.incoming[id];
      const minHeight = inputs.some(i => i.onEntry && i.text) ? inputs.length * LANE : 0;
      const height = Math.max(sizes[id].height, minHeight);
      boxes[id] = { width: sizes[id].width, height };
      rows[row] = Math.max(rows[row] || 0, height);
    }));
    let y = PAD + header;
    const centres = rows.map((height, row) => {
      const centre = y + height / 2;
      y += height + 32 + (row === 0 ? p.long * LANE : 0);
      return centre;
    });
    let x = PAD + columns[0].reduce((n, id) => n + p.incoming[id].length, 0) * CHANNEL;
    columns.forEach((ids, col) => {
      const width = Math.max(...ids.map(id => boxes[id].width));
      ids.forEach((id, row) => {
        const b = boxes[id];
        b.left = x;
        b.right = x + b.width;
        b.top = centres[row] - b.height / 2;
        b.bottom = b.top + b.height;
      });
      const gap = p.gaps[col];
      x += width + (col === columns.length - 1 ? PAD + gap.count * CHANNEL :
        Math.max(56, 32 + gap.count * CHANNEL + gap.word));
    });
    const laneTop = PAD + header + (rows[0] || 0);
    const bottom = y - 32;
    return { boxes, width: x, height: bottom + PAD + p.back * LANE,
      entries: route(boxes, wires, { columns, plan: p, laneTop }) };
  }

  // Also accept measured rectangles directly, with no dependency on the renderer.
  function route(boxes, wires, bounds = {}) {
    const columns = bounds.columns || [...new Set(Object.values(boxes).map(b => b.left))]
      .sort((a, b) => a - b).map(x => Object.keys(boxes).filter(id => boxes[id].left === x));
    const p = bounds.plan || plan(columns, wires);
    const rects = Object.values(boxes);
    let laneTop = bounds.laneTop;
    if (laneTop == null) {
      // For caller-supplied boxes find the first clear strip wide enough for all skips.
      laneTop = 0;
      for (const b of rects.sort((a, b) => a.top - b.top)) {
        if (laneTop && b.top > laneTop + p.long * LANE + 10) break;
        laneTop = Math.max(laneTop, b.bottom);
      }
    }
    const bottom = Math.max(laneTop + p.long * LANE, ...rects.map(b => b.bottom));
    // Order ports by the other end, keeping return paths below forward paths.
    const centre = b => (b.top + b.bottom) / 2;
    for (const [groups, key, other] of [[p.outgoing, "out", "to"], [p.incoming, "in", "from"]]) {
      for (const [id, list] of Object.entries(groups)) {
        const b = boxes[id];
        list.sort((a, b) => (a.kind === "back") - (b.kind === "back") || centre(boxes[a[other]]) - centre(boxes[b[other]]));
        list.forEach((it, i) => { it[key] = b.top + (b.bottom - b.top) * (i + .5) / list.length; });
      }
    }
    const edges = columns.map(ids => Math.max(...ids.map(id => boxes[id].right)));
    const used = columns.map(() => 0), returning = columns.map(() => 0);
    let before = 0;
    function channel(col, incoming = false) {
      if (col < 0) return boxes[columns[0][0]].left - 12 - before++ * CHANNEL;
      const space = columns[col + 1] ? boxes[columns[col + 1][0]].left - edges[col] : Infinity;
      const gap = p.gaps[col];
      const available = space > gap.word + 16 ? space - gap.word - 8 : space;
      const step = Math.min(CHANNEL, available / (gap.count + 2));
      // Keep incoming turns on the right so their last legs clear outgoing ones.
      if (incoming) return edges[col] + available - step * (++returning[col] + .5);
      return edges[col] + step * (++used[col] + .5);
    }
    // At a fork the outer wires turn first, so they fan out without crossing.
    const turnOrder = it => it.in > it.out ? -it.in - it.out : it.in + it.out;
    for (const it of p.items) if (it.kind !== "adjacent") it.bend = channel(it.a);
    p.items.filter(it => it.kind === "adjacent" && it.out !== it.in)
      .sort((a, b) => turnOrder(a) - turnOrder(b)).forEach(it => { it.bend = channel(it.a); });
    return p.items.map(it => {
      const { wire, kind, lane, text, width } = it;
      const x = boxes[it.to].left, y = it.in;
      const pts = [[boxes[it.from].right, it.out]];
      let label = null;
      if (kind === "adjacent") {
        if (it.out !== y) pts.push([it.bend, it.out], [it.bend, y]);
      } else {
        const from = it.bend, to = channel(it.b - 1, true);
        const line = (kind === "long" ? laneTop : bottom) + (lane + 1) * LANE;
        pts.push([from, it.out], [from, line], [to, line], [to, y]);
        if (text && !it.onEntry) label = { x: (from + to) / 2, y: line, text, width };
      }
      if (text && it.onEntry) label = { x: x - 12 - width / 2, y, text, width };
      pts.push([x, y]);
      const d = pts.map(([x, y], i) => (i ? "L" : "M") + x + "," + y).join(" ");
      return { wire, kind, lane, d, head: { x, y, angle: 0 }, label };
    });
  }

  function drawWires(entries, wires, opts) {
    const lines = [], words = [], heads = [];
    for (const { wire, d, head, label } of entries) {
      const w = wires[wire], signal = opts.overlay?.[w.source]?.signal;
      const marked = opts.marked?.wires.includes(w.index);
      const skipped = !marked && w.kind === "branch" && signal != null && signal !== w.label;
      const accent = marked || w.kind === "again" || w.linked || (w.kind === "branch" && signal === w.label);
      const color = accent ? "var(--color-accent)" : skipped || w.kind === "data" ? "var(--color-text-muted)" : "var(--color-border-strong)";
      const dim = opts.marked && !marked ? ' opacity=".25"' : '';
      const dash = skipped || w.kind === "data" ? ' stroke-dasharray="4 4"' : '';
      const { x, y } = head;
      lines.push(`<path d="${d}" fill="none" stroke="${color}" stroke-width="2"${dash}${dim}/>`);
      heads.push(`<path d="M${x},${y} l-7,-4 v8 Z" fill="${color}"${dim}/>`);
      if (label) {
        const { x, y, width, text } = label;
        words.push(`<rect x="${x-width/2}" y="${y-10}" width="${width}" height="20" rx="3" fill="var(--color-surface)"/>` +
          `<text x="${x}" y="${y+4}" text-anchor="middle">${esc(text)}</text>`);
      }
    }
    return lines.concat(words, heads).join("");
  }

  function draw(el, graph, opts = {}) {
    const overlay = opts.overlay || {}, columns = WFGraph.levels(graph);
    const root = document.createElement("div");
    root.className = "wfm";
    const focus = el.contains(document.activeElement) && document.activeElement.dataset.id;
    el.replaceChildren(root);

    // A loop is one box to the outer map and has its own row and return lane inside.
    const items = Object.fromEntries(graph.items.map(item => [item.id, item]));
    const groups = new Map([[root, []]]), buttons = {}, elements = {};
    for (const ids of columns) {
      for (const id of ids) {
        const item = items[id];
        if (item.type === "loop") {
          const frame = elements[id] = renderLoop(item, graph, opts, overlay);
          buttons[id] = frame.firstElementChild;
          groups.set(frame, []);
          for (const child of item.ids) {
            const node = buttons[child] = elements[child] = renderNode(child, graph, opts, overlay);
            frame.appendChild(node);
          }
        } else buttons[id] = elements[id] = renderNode(id, graph, opts, overlay);
        root.appendChild(elements[id]);
      }
    }
    const measure = document.createElement("canvas").getContext("2d");
    measure.font = "12px system-ui, sans-serif";
    graph.wires.forEach((w, index) => {
      const linked = w.kind === "data" && (w.from === opts.selected || w.to === opts.selected);
      if (w.kind === "data" && !linked && !opts.allLinks) return;
      if (linked) buttons[w.from === opts.selected ? w.to : w.from].classList.add("linked");
      const a = graph.nodes[w.from]?.loop, b = graph.nodes[w.to]?.loop;
      const inside = a && a === b;
      const from = inside ? w.from : a || w.from, to = inside ? w.to : b || w.to;
      const text = wireText(w);
      const wordWidth = text && Math.ceil(measure.measureText(text).width + 12);
      groups.get(inside ? elements[a] : root).push({ ...w, from, to, source: w.from, index, linked, wordWidth });
    });

    function place(container, levels, header) {
      const sizes = {};
      for (const id of levels.flat()) {
        const node = elements[id];
        sizes[id] = { width: node.offsetWidth, height: node.offsetHeight };
      }
      const wires = groups.get(container);
      const result = layout(levels, sizes, wires, header);
      container.style.width = result.width + "px";
      container.style.height = result.height + "px";
      for (const [id, b] of Object.entries(result.boxes)) {
        const style = elements[id].style;
        style.left = b.left + "px";
        style.top = b.top + "px";
        style.height = b.height + "px";
      }
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("class", "wfm-wires");
      svg.setAttribute("aria-hidden", "true");
      svg.innerHTML = drawWires(result.entries, wires, opts);
      container.prepend(svg);
    }
    for (const item of graph.items) {
      if (item.type === "loop") place(elements[item.id], item.ids.map(id => [id]), buttons[item.id].offsetHeight);
    }
    place(root, columns, 0);
    el.paint?.();
    if (focus) buttons[focus]?.focus({ preventScroll: true });

    el.moveFocus = (target, key) => {
      const id = target.dataset.id;
      if (!id) return (buttons[opts.selected] || root.querySelector("button"))?.focus();
      const parent = graph.nodes[id]?.loop || id;
      const col = columns.findIndex(ids => ids.includes(parent));
      const row = columns[col].indexOf(parent), children = items[parent].ids || [];
      const dx = key === "ArrowRight" ? 1 : key === "ArrowLeft" ? -1 : 0;
      let next;
      if (dx) {
        next = children[children.indexOf(id) + dx];
        if (!next) {
          const ids = columns[col + dx];
          if (!ids) return;
          const connected = groups.get(root).filter(w => !w.back && w.kind !== "data")
            .filter(w => (dx > 0 ? w.from : w.to) === parent).map(w => dx > 0 ? w.to : w.from);
          const neighbour = ids.find(id => connected.includes(id)) || ids[Math.min(row, ids.length - 1)];
          const steps = items[neighbour].ids;
          next = steps?.[dx > 0 ? 0 : steps.length - 1] || neighbour;
        }
      } else if (key === "ArrowUp") {
        next = id === parent ? columns[col][row - 1] : parent;
      } else {
        next = (id === parent && children[0]) || columns[col][row + 1];
      }
      buttons[next]?.focus({ preventScroll: true });
    };
    root.onclick = e => {
      const button = e.target.closest("button[data-id]");
      if (button) opts.onSelect?.(button.dataset.id);
    };
  }

  var WFMap = { draw, workspaceLine, childList, layout, route, nodeHTML: nodeInnerHTML };
  if (typeof window !== "undefined") window.WFMap = WFMap;
  if (typeof module !== "undefined" && module.exports) module.exports = WFMap;
})(typeof globalThis !== "undefined" ? globalThis : this);
