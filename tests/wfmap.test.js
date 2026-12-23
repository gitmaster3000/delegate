/* Exercise the same placement and routing as both pages, without a DOM. */
const test = require("node:test");
const assert = require("node:assert/strict");
const WFGraph = require("../skills/delegating-to-cheap-models/wfgraph.js");
const WFMap = require("../skills/delegating-to-cheap-models/wfmap.js");

// Mirrors the task's own example (also tests/wfgraph.test.js's LEVELDOC): sort routes to draft/decline/ask,
// ask loops back to sort, check routes to send/draft, send ends the run.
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

const GRAPH = WFGraph.build(LEVELDOC, {});
const BY_LEVEL = WFGraph.levels(GRAPH);
assert.deepEqual(BY_LEVEL, [["@inputs"], ["sort"], ["ask", "draft", "decline"], ["check"], ["send"], ["@result", "@end"]]);

function layout(columns, wires, sizes = {}) {
  const measured = Object.fromEntries(columns.flat().map(id => [id, { width: 240, height: 48, ...sizes[id] }]));
  return WFMap.layout(columns, measured, wires);
}

function overlaps(a, b) {
  return a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
}

function corners(d) {
  assert.match(d, /^M[-\d.,]+( L[-\d.,]+)+$/);
  return d.split(" ").map(p => p.slice(1).split(",").map(Number));
}

// Compare entire segments against open box interiors, including the two endpoints' boxes.
function checkGeometry({ boxes, entries, width, height }, wires) {
  const starts = new Set(), ends = new Set(), channels = new Set(), words = [];
  assert.deepEqual(entries.map(e => e.wire), wires.map((_, i) => i));
  for (const entry of entries) {
    const { from, to, label, back, kind } = wires[entry.wire];
    const a = boxes[from], b = boxes[to], pts = corners(entry.d);
    const start = pts[0], end = pts.at(-1);
    assert.equal(start[0], a.right);
    assert.ok(a.top < start[1] && start[1] < a.bottom);
    assert.equal(end[0], b.left);
    assert.ok(b.top < end[1] && end[1] < b.bottom);
    assert.ok(start[0] < pts[1][0] && pts.at(-2)[0] < end[0]);
    assert.deepEqual(entry.head, { x: end[0], y: end[1], angle: 0 });
    assert.ok(!starts.has(String(start)) && !ends.has(String(end)), "distinct ports");
    starts.add(String(start));
    ends.add(String(end));
    const segments = [];
    for (let i = 1; i < pts.length; i++) {
      const [x, y] = pts[i], [u, v] = pts[i-1];
      assert.ok(x === u || y === v, "orthogonal segments");
      if (x === u) {
        assert.ok(!channels.has(x), "distinct vertical channels at " + x);
        channels.add(x);
      }
      const seg = { left: Math.min(x,u), right: Math.max(x,u), top: Math.min(y,v), bottom: Math.max(y,v) };
      segments.push(seg);
      assert.ok(seg.left >= 0 && seg.right <= width && seg.top >= 0 && seg.bottom <= height);
      for (const [id, box] of Object.entries(boxes)) {
        assert.ok(!overlaps(seg, box), from + " -> " + to + " crosses " + id);
      }
    }
    const word = entry.label;
    if (!label && kind !== "again") {
      assert.equal(word, null);
      continue;
    }
    assert.equal(word.text, kind === "again" ? "goes again" : label + (back ? " · up to 20 times" : ""));
    const rect = { left: word.x - word.width/2, right: word.x + word.width/2, top: word.y - 10, bottom: word.y + 10 };
    assert.ok(segments.some(s => s.top === word.y && s.bottom === word.y && s.left <= rect.left && s.right >= rect.right),
      word.text + " sits on its own wire");
    assert.ok(rect.left >= 0 && rect.right <= width && rect.top >= 0 && rect.bottom <= height);
    for (const other of [...words, ...Object.values(boxes)]) assert.ok(!overlaps(rect, other), word.text);
    words.push(rect);
  }
}

const map = layout(BY_LEVEL, GRAPH.wires, { check: { height: 130 }, draft: { height: 85 } });

test("each level is a column, with Inputs first and Result last", () => {
  const { boxes } = map;
  let previous = 0;
  for (const ids of BY_LEVEL) {
    const left = boxes[ids[0]].left;
    assert.ok(left > previous);
    let bottom = 0;
    for (const id of ids) {
      const box = boxes[id];
      assert.equal(box.left, left);
      assert.equal(box.width, 240);
      assert.ok(box.top > bottom);
      bottom = box.bottom;
      previous = box.right;
    }
  }
  assert.ok(map.width > map.height);
});

test("wires leave on the right, enter on the left and keep branch words clear", () => {
  checkGeometry(map, GRAPH.wires);
});

test("forward jumps run between rows and each return runs below every box", () => {
  const { entries, boxes } = map;
  const backs = entries.filter(e => e.kind === "back");
  assert.equal(backs.length, 2);
  const lanes = backs.map(e => corners(e.d)[2][1]);
  assert.notEqual(lanes[0], lanes[1]);
  assert.ok(lanes.every(y => Object.values(boxes).every(box => box.bottom < y)));
  const jump = entries.find(e => e.kind === "long");
  const y = corners(jump.d)[2][1];
  assert.ok(boxes.check.bottom < y && y < boxes.draft.top);
});

test("a loop keeps its return below the tallest step, including a one-step loop", () => {
  for (const ids of [["edit", "test", "review"], ["edit"]]) {
    const graph = WFGraph.build({ steps: [{ id: "repeat", loop: true, steps: ids.map(id => ({ id, shell: id })) }] }, {});
    const wires = graph.wires.filter(w => ids.includes(w.from) && ids.includes(w.to));
    const inner = layout(ids.map(id => [id]), wires, { test: { height: 160 } });
    checkGeometry(inner, wires);
    assert.equal(inner.entries.at(-1).kind, "back");
    assert.ok(ids.every((id, i) => !i || inner.boxes[id].left > inner.boxes[ids[i-1]].right));
    const outside = [{ from: "@inputs", to: "repeat" }, { from: "repeat", to: "@result" }];
    checkGeometry(layout(WFGraph.levels(graph), outside, { repeat: inner }), outside);
  }
});

test("many labels, self loops, forward skips and data links have room", () => {
  const columns = [["a"], ["b","c"], ["d"], ["e"]];
  const wires = [
    ...Array.from({ length: 10 }, (_, i) => ({ kind: "branch", from: "a", to: "b", label: "choice " + i })),
    { kind: "branch", from: "a", to: "d", label: "skip" },
    { kind: "data", from: "b", to: "e" },
    { kind: "branch", from: "e", to: "e", label: "retry after reviewing the changes", back: true },
    { kind: "data", from: "d", to: "a", back: true }
  ];
  checkGeometry(layout(columns, wires), wires);
});

test("route handles empty and manually measured columns without a DOM", () => {
  assert.deepEqual(WFMap.route({}, []), []);
  const boxes = { a: { left: 20, right: 260, top: 20, bottom: 80 }, b: { left: 320, right: 560, top: 20, bottom: 80 } };
  const entries = WFMap.route(boxes, [{ from: "a", to: "b", kind: "flow" }]);
  assert.equal(entries[0].d, "M260,50 L320,50");
});

test("a decision box says Decision in words, with a diamond mark, and shows its words", () => {
  const g = WFGraph.build({ vars: {}, steps: [{ id: "d", decide: "Fit?", signals: ["yes", "no"] }] }, {});
  const html = WFMap.nodeHTML(g.nodes.d, {}, {});
  assert.match(html, /<span class="wfm-kind">◆ Decision<\/span>/);
  assert.match(html, /<span class="wfm-chip">yes<\/span><span class="wfm-chip">no<\/span>/);
  assert.match(html, /Fit\?/);
});
