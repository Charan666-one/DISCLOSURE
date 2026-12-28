// Pure frontend modules: tree layout and client-side progress (run with node --test).
import assert from "node:assert/strict";
import test from "node:test";

import { computeProgress } from "../frontend/v2/progress.mjs";
import { connectorPath, intersects, layoutTree, neighbour, visualType } from "../frontend/v2/tree-layout.mjs";

const n = (id, children = [], extra = {}) => ({ id, children, status: "not_started", priority: 3, progress_override: null, node_type: "task", ...extra });

function overlaps(positions) {
  const items = [...positions.entries()];
  for (let i = 0; i < items.length; i += 1) {
    for (let j = i + 1; j < items.length; j += 1) {
      const [, a] = items[i];
      const [, b] = items[j];
      if (intersects(a, b)) return [items[i][0], items[j][0]];
    }
  }
  return null;
}

// p over two branches, each hanging in its own column.
const sample = () => n("p", [
  n("a", [n("a1", [n("a1x", [n("a1xx")])]), n("a2")]),
  n("b", [n("b1", [n("b1x")]), n("b2")]),
], { node_type: "project" });

test("layout grows downwards: branches spread below the root, each branch hangs in a column", () => {
  const { positions, edges, order } = layoutTree(sample());
  const at = (id) => positions.get(id);
  assert.deepEqual(order, ["p", "a", "a1", "a1x", "a1xx", "a2", "b", "b1", "b1x", "b2"]);
  assert.equal(edges.length, 9);
  for (const [parent, child] of edges) assert.ok(at(child).y >= at(parent).y + at(parent).h, `${child} is below ${parent}`);
  assert.equal(at("a").y, at("b").y);
  assert.ok(at("b").x > at("a").x);
  const middle = (id) => at(id).x + at(id).w / 2;
  assert.ok(Math.abs(middle("p") - (middle("a") + middle("b")) / 2) < 0.01, "the root is centred over its branches");
  assert.equal(at("a").rail, undefined);
  assert.ok(at("b1").x > at("b").x && at("b1x").x > at("b1").x && at("b2").x === at("b1").x);
  assert.ok(at("b2").y > at("b1x").y);
  assert.equal(overlaps(positions), null);
});

test("plain tasks beside a branch share a column instead of widening the tree", () => {
  const tasks = Array.from({ length: 20 }, (_, i) => n(`t${i}`));
  const { positions, width } = layoutTree(n("p", [n("deep", [n("d1")]), ...tasks], { node_type: "project" }));
  assert.ok(width < 700);
  assert.equal(positions.get("t0").x, positions.get("t19").x);
  assert.equal(overlaps(positions), null);
});

test("a large project gets one column per phase", () => {
  const phases = Array.from({ length: 8 }, (_, i) => n(`ph${i}`, Array.from({ length: 4 }, (_, j) => n(`m${i}${j}`, [n(`t${i}${j}`, [n(`s${i}${j}`)])]))));
  const { positions, width } = layoutTree(n("p", phases, { node_type: "project" }));
  assert.equal(new Set([...positions.values()].map((p) => p.column)).size, 9);
  assert.ok(width < 2800);
  assert.equal(overlaps(positions), null);
});

test("collapsing a branch does not rearrange its siblings", () => {
  const open = layoutTree(sample());
  const closed = layoutTree(sample(), { isCollapsed: (id) => id === "b1" });
  assert.equal(closed.positions.get("b").rail, open.positions.get("b").rail);
  assert.equal(closed.positions.get("b2").x, open.positions.get("b2").x);
});

test("arrow keys follow what is on screen", () => {
  const layout = layoutTree(sample());
  const go = (id, key) => neighbour(layout, id, `Arrow${key}`);
  assert.equal(go("p", "Down"), "a");
  assert.equal(go("a", "Right"), "b");
  assert.equal(go("b", "Left"), "a");
  assert.equal(go("b", "Down"), "b1");
  assert.equal(go("b1x", "Down"), "b2");
  assert.equal(go("b2", "Up"), "b1x");
  assert.equal(go("b1", "Up"), "b");
  assert.equal(go("b", "Up"), "p");
  assert.equal(go("b2", "Down"), null);
  assert.equal(go("p", "Up"), null);
});

test("layout never overlaps blocks of different heights in a column", () => {
  // Phases (tall) with single small subtasks used to collide when centred.
  const phases = Array.from({ length: 12 }, (_, i) => n(`ph${i}`, [n(`s${i}`, [], { node_type: "subtask" })], { node_type: "phase" }));
  const root = n("p", phases, { node_type: "project" });
  const { positions } = layoutTree(root);
  assert.equal(overlaps(positions), null);
});

test("collapsed branches hide their children", () => {
  const root = n("p", [n("a", [n("a1")]), n("b")]);
  const { positions, order } = layoutTree(root, { isCollapsed: (id) => id === "a" });
  assert.deepEqual(order, ["p", "a", "b"]);
  assert.equal(positions.has("a1"), false);
});

test("layout handles a deep chain and a 2000-node tree quickly", () => {
  let deep = n("leaf");
  for (let i = 0; i < 3000; i += 1) deep = n(`d${i}`, [deep]);
  assert.equal(layoutTree(deep).positions.size, 3001);

  const wide = n("p", Array.from({ length: 40 }, (_, i) => n(`ph${i}`, Array.from({ length: 10 }, (_, j) => n(`t${i}-${j}`, Array.from({ length: 4 }, (_, k) => n(`s${i}-${j}-${k}`)))))));
  const started = performance.now();
  const { positions } = layoutTree(wide);
  assert.equal(positions.size, 1 + 40 + 400 + 1600);
  assert.ok(performance.now() - started < 500);
  assert.equal(overlaps(positions), null);
});

test("visual types map legacy node types", () => {
  assert.equal(visualType({ node_type: "goal" }, 0), "project");
  assert.equal(visualType({ node_type: "inbox" }, 0), "inbox");
  assert.equal(visualType({ node_type: "goal" }, 1), "phase");
  assert.equal(visualType({ node_type: "milestone" }, 2), "milestone");
  assert.equal(visualType({ node_type: "research" }, 2), "task");
  assert.equal(visualType({ node_type: "subtask" }, 3), "subtask");
});

test("connectors run down from the parent into the child's top, or along a rail into its side", () => {
  const parent = { x: 100, y: 0, w: 100, h: 40, stem: 112 };
  assert.match(connectorPath(parent, { x: 300, y: 96, w: 100, h: 40 }), /^M150 40V.*H.*V96$/);
  assert.equal(connectorPath(parent, { x: 100, y: 96, w: 100, h: 40 }), "M150 40V96");
  assert.match(connectorPath(parent, { x: 128, y: 60, w: 100, h: 40, rail: 112 }), /^M112 40V70Q112 80 122 80H128$/);
});

test("progress matches the server's work-item and equal calculations", () => {
  const root = n("p", [
    n("A", [n("A1", [], { status: "completed" })]),
    n("B", [
      n("B1", [], { status: "completed" }),
      n("B2", [n("B2a"), n("B2b")]),
      n("B3", [], { status: "cancelled" }),
    ]),
  ]);
  const leaves = computeProgress([root], "leaves");
  assert.equal(leaves.progress.get("p"), 50);
  assert.equal(leaves.progress.get("B"), 33.33);
  assert.deepEqual(leaves.workItems.get("p"), [2, 4]);
  assert.equal(computeProgress([root], "equal").progress.get("p"), 75);

  root.children[1].children[1].status = "completed";
  const after = computeProgress([root], "leaves");
  assert.equal(after.progress.get("p"), 100);
  assert.deepEqual(after.workItems.get("p"), [4, 4]);
});

test("manual percentages count on leaves only in work-item mode", () => {
  const root = n("p", [n("leaf", [], { progress_override: 40 }), n("other")], { progress_override: 90 });
  assert.equal(computeProgress([root], "leaves").progress.get("p"), 20);
  assert.equal(computeProgress([root], "equal").progress.get("p"), 90);
  const weighted = n("w", [n("hi", [], { priority: 5, status: "completed" }), n("lo", [], { priority: 1 })]);
  assert.equal(computeProgress([weighted], "weighted").progress.get("w"), 83.33);
});

// ---------------------------------------------------------------- shared store (core.js)
import { readFileSync, readdirSync } from "node:fs";
import * as core from "../frontend/v2/core.js";

test("the store indexes the tree and derives dependency waits", () => {
  const roots = [n("p", [n("a", [n("a1", [], { status: "completed" })]), n("b")], { node_type: "project" })];
  core.setRoots(roots);
  core.state.dependencies = [
    { source_id: "b", target_id: "a", kind: "depends_on" },
    { source_id: "a1", target_id: "b", kind: "related" },
  ];
  assert.equal(core.projectOf("a1"), "p");
  for (const item of core.subtree("p")) item.title = item.id.toUpperCase();
  assert.deepEqual(core.pathOf("a1"), ["P", "A", "A1"]);
  assert.deepEqual(core.prerequisitesOf("b"), ["a"]);
  assert.equal(core.isWaiting("b"), true, "b waits for a, which is unfinished");
  core.node("a").status = "completed";
  assert.equal(core.isWaiting("b"), false);
  assert.equal(core.isLeaf(core.node("a")), false);
  assert.equal(core.typeOf(core.node("p")), "project");
});

test("display helpers escape markup and format API errors", () => {
  assert.equal(core.escapeHtml(`<b title="x">&'</b>`), "&lt;b title=&quot;x&quot;&gt;&amp;&#39;&lt;/b&gt;");
  assert.equal(core.errorMessage({ detail: [{ loc: ["body", "due_date"], msg: "Value error, Use YYYY-MM-DD" }] }, 422), "due date: Use YYYY-MM-DD");
  assert.equal(core.errorMessage({ detail: "Cycle" }, 409), "Cycle");
  assert.equal(core.errorMessage({}, 500), "Request failed (500)");
  assert.equal(core.relativeDue(core.localToday()), "today");
  assert.equal(core.relativeDue(core.localToday(1)), "tomorrow");
  assert.equal(core.relativeDue(core.localToday(-3)), "3d overdue");
  assert.equal(core.pct(33.4), "33%");
  assert.equal(core.hours(1.5), "1.5h");
});

test("every name a V2 module imports from a sibling is exported by it", () => {
  const dir = new URL("../frontend/v2/", import.meta.url);
  const files = readdirSync(dir).filter((name) => /\.(m?js)$/.test(name));
  const source = Object.fromEntries(files.map((name) => [name, readFileSync(new URL(name, dir), "utf8")]));
  const exported = (name, symbol) => {
    const text = source[name];
    const escaped = symbol.replace(/\$/g, "\\$");
    return new RegExp(`export\\s+(async\\s+)?(function|const|let|class)\\s+${escaped}(?![\\w$])`).test(text)
      || new RegExp(`export\\s*\\{[^}]*(?<![\\w$])${escaped}(?![\\w$])[^}]*\\}`).test(text);
  };
  for (const [file, text] of Object.entries(source)) {
    for (const match of text.matchAll(/import\s*\{([^}]*)\}\s*from\s*"\.\/([^"]+)"/g)) {
      assert.ok(source[match[2]], `${file} imports missing module ${match[2]}`);
      for (const symbol of match[1].split(",").map((part) => part.trim().split(/\s+as\s+/)[0]).filter(Boolean)) {
        assert.ok(exported(match[2], symbol), `${file} imports ${symbol} which ${match[2]} does not export`);
      }
    }
  }
});

test("V2 markup never uses inline styles or scripts (CSP: style-src/script-src 'self')", () => {
  const html = readFileSync(new URL("../frontend/index.html", import.meta.url), "utf8");
  assert.doesNotMatch(html, /\sstyle=/);
  assert.doesNotMatch(html, /<script(?![^>]*\ssrc=)[^>]*>/);
  const dir = new URL("../frontend/v2/", import.meta.url);
  for (const name of readdirSync(dir).filter((file) => file.endsWith(".js"))) {
    const text = readFileSync(new URL(name, dir), "utf8");
    assert.doesNotMatch(text, /\sstyle="/, `${name} writes an inline style attribute`);
    assert.doesNotMatch(text, /setAttribute\("style"/, `${name} sets a style attribute`);
  }
});

test("the app shell never lays out by grid rows, so hidden panels cannot collapse the workspace", () => {
  const css = readFileSync(new URL("../frontend/v2/styles.css", import.meta.url), "utf8");
  for (const selector of [".app", ".workspace", ".tree-area"]) {
    const rule = css.match(new RegExp(`(^|\\n)\\${selector} \\{([^}]*)\\}`));
    assert.ok(rule, `${selector} rule exists`);
    assert.match(rule[2], /display: flex; flex-direction: column/, `${selector} is a flex column`);
    assert.doesNotMatch(rule[2], /grid-template-rows/, `${selector} has no grid rows`);
  }
});

test("motion animates only transform and opacity, and reduced motion turns it off", () => {
  const css = readFileSync(new URL("../frontend/v2/styles.css", import.meta.url), "utf8");
  assert.doesNotMatch(css, /transition:\s*all/, "no transition: all");
  for (const [, value] of css.matchAll(/transition:\s*([^;}]+)/g)) {
    for (const part of value.split(/,(?![^(]*\))/)) {
      const property = part.trim().split(/\s+/)[0];
      assert.ok(["transform", "opacity", "visibility"].includes(property), `transition on ${property}`);
    }
  }
  for (const [, body] of css.matchAll(/@keyframes [\w-]+ \{([^@]*?)\}\s*\}?/g)) {
    for (const [, property] of body.matchAll(/([\w-]+):/g)) {
      assert.ok(["transform", "opacity"].includes(property), `keyframes animate ${property}`);
    }
  }
  assert.match(css, /@media \(prefers-reduced-motion: reduce\)[^]*animation-duration: 1ms !important/);
});

test("panel header and tab strip never shrink under the scrolling panel body", () => {
  const css = readFileSync(new URL("../frontend/v2/styles.css", import.meta.url), "utf8");
  // A scroll container in a flex column has min-height 0, so without flex: none it collapses and the body covers it.
  assert.match(css, /\.panel-tabs \{[^}]*overflow-x: auto[^}]*flex: none/);
  assert.match(css, /\.panel-head \{ flex: none; \}/);
});

// ---------------------------------------------------------------- manual outline (no AI)
import { outlineStats, parseLine, parseOutline, typeForDepth } from "../frontend/v2/outline.mjs";

test("an indented outline becomes a typed tree with markers parsed", () => {
  const { nodes, levels, warnings } = parseOutline(`
# comments and blank lines are ignored
Research
  - Read papers !high 3h
  - Collect dataset 2027-01-15
Build
\tTrain model p4
\t\tTune learning rate ~1.5h
Deploy
`);
  assert.equal(levels, 3);
  assert.deepEqual(warnings, []);
  assert.deepEqual(nodes.map((item) => [item.title, item.type]), [["Research", "phase"], ["Build", "phase"], ["Deploy", "phase"]]);
  const [papers, dataset] = nodes[0].children;
  assert.deepEqual([papers.title, papers.type, papers.priority, papers.estimate_hours], ["Read papers", "task", 5, 3]);
  assert.deepEqual([dataset.title, dataset.due_date], ["Collect dataset", "2027-01-15"]);
  const tune = nodes[1].children[0].children[0];
  assert.deepEqual([nodes[1].children[0].priority, tune.title, tune.type, tune.estimate_hours], [4, "Tune learning rate", "subtask", 1.5]);
  const refs = new Set();
  const walk = (items) => items.forEach((item) => { refs.add(item.ref); assert.deepEqual(item.depends_on, []); walk(item.children); });
  walk(nodes);
  assert.equal(refs.size, 7, "every block gets a unique ref");
  assert.deepEqual(outlineStats(nodes), { by_type: { phase: 3, task: 3, subtask: 1 }, dependencies: 0, estimate_hours: 4.5 });
});

test("outline depth maps to types and uneven indentation still nests sensibly", () => {
  assert.equal(typeForDepth(0, 1), "task");
  assert.deepEqual([0, 1].map((depth) => typeForDepth(depth, 2)), ["phase", "task"]);
  assert.deepEqual([0, 1, 2, 3, 5].map((depth) => typeForDepth(depth, 5)), ["phase", "milestone", "task", "subtask", "subtask"]);
  const { nodes } = parseOutline("A\n     B\n   C\nD");
  assert.deepEqual(nodes.map((item) => item.title), ["A", "D"]);
  assert.deepEqual(nodes[0].children.map((item) => item.title), ["B", "C"], "C is less indented than B but still under A");
  assert.equal(parseOutline("only one\nand two").nodes.every((item) => item.type === "task"), true);
  assert.equal(parseOutline("   \n# nothing").nodes.length, 0);
  assert.deepEqual(parseLine("Ship v2 !low"), { title: "Ship v2", priority: 1, estimate_hours: null, due_date: null });
  const many = parseOutline(Array.from({ length: 205 }, (_, index) => `Line ${index}`).join("\n"));
  assert.equal(many.nodes.length, 200);
  assert.equal(many.warnings.length, 1);
});

// ---------------------------------------------------------------- offline capture queue
import { createQueue } from "../frontend/v2/capture-queue.mjs";

function memoryStorage() {
  const values = new Map();
  return { getItem: (key) => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
}
const failure = (status) => Object.assign(new Error(status ? `HTTP ${status}` : "offline"), { status });

test("a capture is on the device before it is sent and leaves only when the server has it", async () => {
  const storage = memoryStorage();
  let during;
  const queue = createQueue({ storage, send: async (entry) => { during = queue.items().length; return { id: entry.id }; } });
  assert.deepEqual(await queue.add({ id: "a", text: "Buy milk" }), { id: "a" });
  assert.equal(during, 1);
  assert.equal(queue.items().length, 0);
});

test("captures survive being offline and a reload, and sync once in order", async () => {
  const storage = memoryStorage();
  let online = false;
  const sent = [];
  const send = async (entry) => { if (!online) throw failure(); sent.push(entry.id); return entry; };
  const before = createQueue({ storage, send });
  assert.equal(await before.add({ id: "a", text: "1" }), null);
  assert.equal(await before.add({ id: "b", text: "2" }), null);
  const queue = createQueue({ storage, send }); // after a reload
  assert.equal(await queue.flush(), 0);
  assert.equal(queue.items().length, 2);
  online = true;
  const [first, second] = await Promise.all([queue.flush(), queue.flush()]);
  assert.equal(first, 2);
  assert.equal(second, 2, "a second flush joins the running one");
  assert.deepEqual(sent, ["a", "b"]);
  assert.equal(queue.items().length, 0);
});

test("a refused capture is kept with its reason and does not hold up the others; an expired session waits", async () => {
  const storage = memoryStorage();
  const answers = { bad: 422, later: 401 };
  const queue = createQueue({ storage, send: async (entry) => { if (answers[entry.id]) throw failure(answers[entry.id]); return entry; } });
  await queue.add({ id: "bad", text: "x" });
  await queue.add({ id: "later", text: "y" });
  assert.equal(queue.items()[0].error, "HTTP 422");
  assert.equal(queue.items()[1].error, undefined);
  delete answers.later;
  assert.equal(await queue.flush(), 1);
  assert.deepEqual(queue.items().map((item) => item.id), ["bad"]);
});

test("captures still work when the browser refuses storage", async () => {
  const blocked = { getItem: () => { throw new Error("denied"); }, setItem: () => { throw new Error("denied"); } };
  let online = false;
  const queue = createQueue({ storage: blocked, send: async (entry) => { if (!online) throw failure(); return entry; } });
  await queue.add({ id: "a", text: "1" });
  assert.equal(queue.items().length, 1);
  online = true;
  assert.equal(await queue.flush(), 1);
});

// ---------------------------------------------------------------- sign-in hero
import * as heroMath from "../frontend/v2/hero-math.mjs";
import { CHAPTERS, ITEMS, LENS, sheet } from "../frontend/v2/hero-art.mjs";

test("hero projection: unproject reverses project at every height and tilt", () => {
  for (const t of [{ x: 0, y: 0 }, { x: 4.5, y: -5.5 }, { x: -4.5, y: 5.5 }]) {
    for (const z of [0, 26, LENS.zL]) {
      for (const [u, v] of [[8, 8], [892, 8], [8, 597], [892, 597], [450, 302]]) {
        const [x, y] = heroMath.unproject(...heroMath.project(u, v, z, t), z, t);
        assert.ok(Math.hypot(x - u, y - v) < 1e-6);
      }
    }
  }
});

test("hero sheets: the hidden layer is the same drawing plus one group", () => {
  assert.equal(ITEMS.length, CHAPTERS.length);
  CHAPTERS.forEach((chapter, index) => {
    const base = sheet(index).replace("</svg>", "");
    const reveal = sheet(index, true);
    assert.ok(reveal.startsWith(base) && reveal.slice(base.length).startsWith('<g class="hidden-layer">'));
    assert.ok(chapter.hidden.length > 20, "the hidden layer is also available as text");
  });
});
