// The visual project tree: the main workspace.
// Vertical layout (root on top), orthogonal connectors, viewport culling for large
// trees, zoom/pan/fit, minimap, search highlight, drag-and-drop reorder and
// re-parenting, inline add/rename, and a dependency overlay.
import {
  $, CHILD_TYPE, DONE_STATUSES, STATUS_NAMES, TYPE_NAMES, currentProject, dueClass, emit, escapeHtml, isLeaf,
  isWaiting, node, on, parentId, pathOf, projectOf, pushUndo, recompute, reindex, relativeDue, request,
  savePref, scheduleSync, setStatuses, state, toast, typeOf,
} from "./core.js";
import { connectorPath, intersects, layoutTree, neighbour } from "./tree-layout.mjs";

const SVG_NS = "http://www.w3.org/2000/svg";
const MIN_ZOOM = 0.2;
const MAX_ZOOM = 2.2;
const CULL_MARGIN = 500;
const svg = () => $("#tree-svg");
const container = () => $("#tree-container");

export const view = {
  layout: null,
  viewport: { x: 40, y: 40, k: 1 },
  rendered: null, // world rect currently rendered
  collapsed: new Set(),
  query: "",
  matches: [],
  matchIndex: -1,
  showAllDeps: false,
  fitPending: true,
  editing: null,
  drag: null,
  frame: 0,
};

// ---------------------------------------------------------------- persistence
function collapsedKey() { return `disclosure-collapsed-${state.projectId}`; }
export function loadCollapsed() {
  try { view.collapsed = new Set(JSON.parse(localStorage.getItem(collapsedKey()) || "[]")); } catch { view.collapsed = new Set(); }
}
function saveCollapsed() { savePref(collapsedKey(), JSON.stringify([...view.collapsed].slice(-2000))); }

// ---------------------------------------------------------------- layout
function forcedOpen() {
  // Ancestors of search matches open temporarily so every match is visible.
  const open = new Set();
  for (const id of view.matches) {
    let current = parentId(id);
    while (current) { open.add(current); current = parentId(current); }
  }
  if (state.selectedId) {
    let current = parentId(state.selectedId);
    while (current) { open.add(current); current = parentId(current); }
  }
  return open;
}

export function computeLayout() {
  const project = currentProject();
  if (!project) { view.layout = null; return null; }
  const open = forcedOpen();
  view.layout = layoutTree(project, {
    isCollapsed: (id) => view.collapsed.has(id) && !open.has(id),
  });
  return view.layout;
}

/** Arrow keys in the tree. Down on a collapsed block opens it. */
export function moveSelection(key) {
  const id = state.selectedId;
  if (!view.layout || !id) return;
  if (key === "ArrowDown" && node(id)?.children.length && isCollapsed(id)) { toggleCollapse(id, false); return; }
  const next = neighbour(view.layout, id, key);
  if (next) select(next);
}

export function isCollapsed(id) { return view.collapsed.has(id) && !forcedOpen().has(id); }

// ---------------------------------------------------------------- rendering
export function scheduleRender() {
  if (view.frame) return;
  view.frame = requestAnimationFrame(() => { view.frame = 0; render(); });
}

export function render() {
  const project = currentProject();
  const empty = $("#tree-empty");
  const host = svg();
  if (!project) {
    // Before the first load the loading card is showing; the empty card is only for a real "no projects".
    empty.classList.toggle("hidden", !state.loaded);
    host.classList.add("hidden");
    $("#node-toolbar").classList.add("hidden");
    $("#minimap").classList.add("hidden");
    return;
  }
  empty.classList.add("hidden");
  host.classList.remove("hidden");
  computeLayout();
  if (view.fitPending) view.fitPending = !fitInitial();
  draw();
  drawMinimap(true);
}

function worldViewport() {
  const box = container().getBoundingClientRect();
  const { x, y, k } = view.viewport;
  return { x: -x / k, y: -y / k, w: box.width / k, h: box.height / k };
}

function draw() {
  const layout = view.layout;
  if (!layout) return;
  const visible = worldViewport();
  const margin = CULL_MARGIN / view.viewport.k;
  const area = { x: visible.x - margin, y: visible.y - margin, w: visible.w + margin * 2, h: visible.h + margin * 2 };
  view.rendered = area;
  applyTransform();
  const matchSet = new Set(view.matches);
  const searching = Boolean(view.query);
  const edgeParts = [];
  for (const [from, to] of layout.edges) {
    const a = layout.positions.get(from);
    const b = layout.positions.get(to);
    const left = Math.min(a.x, b.x);
    const box = { x: left, y: a.y, w: Math.max(a.x + a.w, b.x + b.w) - left, h: b.y + b.h - a.y };
    if (!intersects(box, area)) continue;
    const child = node(to);
    // Branches take the colour of the work they lead to; the liveliest is drawn last, on top.
    const progress = state.progress.get(to) ?? 0;
    const tone = child?.status === "completed" || progress >= 100 ? " done" : child?.status === "cancelled" ? " cancelled"
      : child?.status === "in_progress" || progress > 0 ? " live" : "";
    const dim = searching && !matchSet.has(to) ? " dim" : "";
    edgeParts.push([tone === " done" ? 1 : tone === " live" ? 2 : 0, `<path class="edge${tone}${dim}" d="${connectorPath(a, b, { rowGap: layout.rowGap })}"/>`]);
  }
  const nodeParts = [];
  let count = 0;
  for (const id of layout.order) {
    const position = layout.positions.get(id);
    if (!intersects(position, area)) continue;
    nodeParts.push(nodeMarkup(node(id), position, matchSet, searching));
    count += 1;
  }
  $("#tree-edges").innerHTML = edgeParts.sort((a, b) => a[0] - b[0]).map(([, path]) => path).join("");
  $("#tree-nodes").innerHTML = nodeParts.join("");
  drawDependencies();
  placeToolbar();
  svg().dataset.rendered = String(count);
  svg().dataset.total = String(layout.order.length);
}

function truncate(text, max) {
  return text.length > max ? `${text.slice(0, max - 1).trimEnd()}…` : text;
}

function wrapTitle(title, width, lines) {
  const max = Math.floor((width - 58) / 7.1);
  if (lines === 1 || title.length <= max) return [truncate(title, max)];
  const words = title.split(/\s+/);
  let first = "";
  while (words.length && `${first} ${words[0]}`.trim().length <= max) first = `${first} ${words.shift()}`.trim();
  if (!first) { first = title.slice(0, max); return [first, truncate(title.slice(max), max)]; }
  return [first, truncate(words.join(" "), max)];
}

function nodeMarkup(item, p, matchSet, searching) {
  const type = typeOf(item);
  const progress = state.progress.get(item.id) ?? 0;
  const [done, total] = state.workItems.get(item.id) || [0, 1];
  const leaf = isLeaf(item);
  const status = item.status;
  const waiting = isWaiting(item.id);
  const classes = [
    "node", `type-${type}`, `status-${status}`,
    item.id === state.selectedId ? "selected" : "",
    progress >= 100 ? "full" : "",
    DONE_STATUSES.has(status) || insideDone(item.id) ? "subdued" : "",
    waiting && status !== "blocked" ? "waiting" : "",
    searching ? (matchSet.has(item.id) ? "match" : "dim") : "",
    view.dragIds?.has(item.id) ? "drag-source" : "",
  ].filter(Boolean).join(" ");
  const titleLines = wrapTitle(item.title, p.w, type === "subtask" ? 1 : 2);
  const labelY = type === "subtask" ? 16 : 19;
  const showBar = type !== "subtask" && (!leaf || (progress > 0 && progress < 100));
  const barY = leaf ? p.h - 7 : p.h - 17;
  const titleY = type === "subtask" ? 33 : titleLines.length > 1 ? labelY + 16 : Math.round((labelY + (leaf ? p.h - 4 : barY)) / 2 + 5);
  const label = type === "project" || type === "inbox"
    ? `${TYPE_NAMES[type]} · ${done}/${total} done`
    : leaf ? TYPE_NAMES[type] : `${TYPE_NAMES[type]} · ${done}/${total}`;
  const due = item.due_date && !DONE_STATUSES.has(status)
    ? `<text class="node-due ${dueClass(item)}" x="${p.w - 14}" y="${labelY}" text-anchor="end">${escapeHtml(relativeDue(item.due_date))}</text>` : "";
  // Leaf cards also name their status, when the label still fits beside the due date.
  const leafFlag = !leaf ? null : { in_progress: ["active", "IN PROGRESS"], paused: ["hold", "ON HOLD"], completed: ["done", "✓ DONE"] }[status];
  const dueWidth = due ? relativeDue(item.due_date).length * 6.2 + 10 : 0;
  const fits = (text) => (label.length + text.length + 3) * 7 <= p.w - (type === "milestone" ? 40 : 30) - dueWidth;
  const flag = status === "blocked" ? '<tspan class="node-flag blocked"> · BLOCKED</tspan>'
    : waiting ? '<tspan class="node-flag waiting"> · WAITING</tspan>'
    : leafFlag && fits(leafFlag[1]) ? `<tspan class="node-flag ${leafFlag[0]}"> · ${leafFlag[1]}</tspan>` : "";
  const hidden = item.children.length && isCollapsed(item.id);
  const toggle = item.children.length
    ? `<g class="node-toggle" data-action="toggle" transform="translate(${p.stem ? p.stem - p.x + 6 : p.w / 2},${p.h + 2})"><rect x="-13" y="-8.5" width="26" height="17" rx="8.5"/><text y="4" text-anchor="middle">${hidden ? `+${item.children.length}` : "−"}</text></g>` : "";
  const tick = type !== "project" && type !== "inbox"
    ? `<g class="node-tick${status === "completed" ? " checked" : ""}" data-action="tick" transform="translate(${p.w - 20},${p.h - 20})"><circle r="8"/><path d="M-3.5 0.2l2.4 2.4 4.6-5"/></g>` : "";
  const barW = p.w - (type === "project" || type === "inbox" ? 72 : 96);
  const bar = !showBar ? "" : `<rect class="bar-track" x="16" y="${barY}" width="${barW}" height="4" rx="2"/><rect class="bar-fill" x="16" y="${barY}" width="${Math.max(0, barW * progress / 100)}" height="4" rx="2"/>`;
  const percent = !showBar || leaf ? "" : `<text class="node-pct" x="${p.w - (type === "project" || type === "inbox" ? 16 : 36)}" y="${barY + 6}" text-anchor="end">${Math.round(progress)}%</text>`;
  const diamond = type === "milestone" ? '<path class="milestone-mark" d="M16 13l4 4-4 4-4-4z"/>' : "";
  const labelX = type === "milestone" ? 26 : 16;
  return `<g class="${classes}" data-id="${escapeHtml(item.id)}" transform="translate(${p.x},${p.y})" role="treeitem" aria-selected="${item.id === state.selectedId}" aria-label="${escapeHtml(`${TYPE_NAMES[type]}: ${item.title}, ${STATUS_NAMES[status]}, ${Math.round(progress)}%`)}">
<rect class="card" width="${p.w}" height="${p.h}" rx="${{ project: 14, inbox: 14, phase: 12, subtask: 8 }[type] || 10}"/>
<rect class="status-pill" x="6" y="9" width="3" height="${p.h - 18}" rx="1.5"/>
${diamond}<text class="node-label" x="${labelX}" y="${labelY}">${escapeHtml(label.toUpperCase())}${flag}</text>${due}
${titleLines.map((line, index) => `<text class="node-title" x="16" y="${titleY + index * 15}">${escapeHtml(line)}</text>`).join("")}
${bar}${percent}${tick}${toggle}
<title>${escapeHtml(pathOf(item.id).join(" / "))}</title></g>`;
}

function insideDone(id) {
  let current = parentId(id);
  while (current) {
    if (node(current)?.status === "completed") return true;
    current = parentId(current);
  }
  return false;
}

function visibleAnchor(id) {
  // A block inside a collapsed branch is drawn at its nearest visible ancestor.
  let current = id;
  while (current && !view.layout.positions.has(current)) current = parentId(current);
  return current;
}

function drawDependencies() {
  const layout = view.layout;
  const project = currentProject();
  const parts = [];
  const selected = state.selectedId;
  const inProject = (id) => project && id && node(id) && projectOf(id) === project.id && visibleAnchor(id);
  for (const edge of state.dependencies) {
    if (edge.kind === "related" && !view.showAllDeps) continue;
    const [needer, needed] = edge.kind === "blocks" ? [edge.target_id, edge.source_id] : [edge.source_id, edge.target_id];
    const involved = selected && (needer === selected || needed === selected);
    if (!involved && !view.showAllDeps) continue;
    if (!inProject(needer) || !inProject(needed)) continue;
    const from = layout.positions.get(visibleAnchor(needed));
    const to = layout.positions.get(visibleAnchor(needer));
    if (!from || !to || from === to) continue;
    const pending = !DONE_STATUSES.has(node(needed).status);
    const kind = edge.kind === "related" ? "related" : pending ? "pending" : "met";
    const x1 = from.x + from.w / 2;
    const y1 = from.y + from.h;
    const x2 = to.x + to.w / 2;
    const y2 = to.y;
    const bend = Math.max(40, Math.abs(y2 - y1) / 2);
    parts.push(`<path class="dep dep-${kind}${involved ? " focus" : ""}" d="M${x1} ${y1}C${x1} ${y1 + bend} ${x2} ${y2 - bend} ${x2} ${y2}" marker-end="url(#arrow-${kind})"/>`);
  }
  $("#tree-deps").innerHTML = parts.join("");
}

// ---------------------------------------------------------------- viewport
function applyTransform() {
  const { x, y, k } = view.viewport;
  $("#tree-world").setAttribute("transform", `translate(${x.toFixed(1)},${y.toFixed(1)}) scale(${k.toFixed(4)})`);
  $("#zoom-level").textContent = `${Math.round(k * 100)}%`;
}

function viewportMoved() {
  applyTransform();
  placeToolbar();
  drawMinimap(false);
  const visible = worldViewport();
  const rendered = view.rendered;
  if (!rendered || visible.x < rendered.x || visible.y < rendered.y
    || visible.x + visible.w > rendered.x + rendered.w || visible.y + visible.h > rendered.y + rendered.h) {
    scheduleRender();
  }
}

const TOP = 50; // room above the root for its toolbar

export function fit(animate = true) {
  const layout = view.layout;
  if (!layout) return;
  const box = container().getBoundingClientRect();
  if (!box.width) return;
  const padding = 40;
  const k = Math.min(1.1, Math.max(MIN_ZOOM, Math.min((box.width - padding * 2) / Math.max(layout.width, 1), (box.height - padding * 2) / Math.max(layout.height, 1))));
  setViewport({ k, x: (box.width - layout.width * k) / 2, y: TOP }, animate);
}

/** False while the tree is hidden (outline mode), so the fit happens when it is first shown.
 * Opening a project: fit across when that is readable, otherwise start at the root at a readable zoom. */
function fitInitial() {
  const layout = view.layout;
  if (!layout) return false;
  const box = container().getBoundingClientRect();
  if (!box.width) return false;
  const padding = 40;
  // The top matters most: a tree that fits across may continue below the fold.
  const k = Math.min(1, (box.width - padding * 2) / Math.max(layout.width, 1));
  if (k >= 0.62) { setViewport({ k, x: (box.width - layout.width * k) / 2, y: TOP }); return true; }
  const root = layout.positions.get(currentProject().id);
  const zoom = 0.8;
  setViewport({ k: zoom, x: box.width / 2 - (root.x + root.w / 2) * zoom, y: TOP });
  return true;
}

export function zoomBy(factor, center) {
  const box = container().getBoundingClientRect();
  const point = center || { x: box.width / 2, y: box.height / 2 };
  const { x, y, k } = view.viewport;
  const next = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, k * factor));
  setViewport({ k: next, x: point.x - (point.x - x) * (next / k), y: point.y - (point.y - y) * (next / k) });
}

export function centerOn(id, { onlyIfHidden = false } = {}) {
  const position = view.layout?.positions.get(id);
  if (!position) return;
  const box = container().getBoundingClientRect();
  const { k } = view.viewport;
  const screen = { x: position.x * k + view.viewport.x, y: position.y * k + view.viewport.y, w: position.w * k, h: position.h * k };
  if (onlyIfHidden && screen.x > 20 && screen.y > 20 && screen.x + screen.w < box.width - 20 && screen.y + screen.h < box.height - 20) return;
  setViewport({ k, x: box.width / 2 - (position.x + position.w / 2) * k, y: box.height / 2 - (position.y + position.h / 2) * k });
}

let animation = 0;
function setViewport(target, animate = false) {
  cancelAnimationFrame(animation);
  if (!animate || matchMedia("(prefers-reduced-motion: reduce)").matches) {
    view.viewport = target;
    viewportMoved();
    return;
  }
  const start = { ...view.viewport };
  const began = performance.now();
  const step = (now) => {
    const t = Math.min(1, (now - began) / 220);
    const ease = 1 - (1 - t) ** 3;
    view.viewport = { x: start.x + (target.x - start.x) * ease, y: start.y + (target.y - start.y) * ease, k: start.k + (target.k - start.k) * ease };
    viewportMoved();
    if (t < 1) animation = requestAnimationFrame(step);
  };
  animation = requestAnimationFrame(step);
}

// ---------------------------------------------------------------- minimap
let minimapBase = null;
let minimapScale = 1;
function drawMinimap(rebuild) {
  const canvas = $("#minimap");
  const layout = view.layout;
  if (!layout || layout.order.length < 12) { canvas.classList.add("hidden"); return; }
  // No map when everything is already on screen: it would only cover blocks.
  const seen = worldViewport();
  const allVisible = seen.x <= 0 && seen.y <= 0 && seen.x + seen.w >= layout.width && seen.y + seen.h >= layout.height;
  canvas.classList.toggle("hidden", allVisible);
  if (allVisible) { if (rebuild) minimapBase = null; return; }
  const width = canvas.width;
  const height = canvas.height;
  const context = canvas.getContext("2d");
  if (rebuild || !minimapBase) {
    minimapScale = Math.min((width - 12) / Math.max(layout.width, 1), (height - 12) / Math.max(layout.height, 1));
    minimapBase = document.createElement("canvas");
    minimapBase.width = width;
    minimapBase.height = height;
    const base = minimapBase.getContext("2d");
    const styles = getComputedStyle(document.documentElement);
    const colour = (name) => styles.getPropertyValue(name).trim() || "#888";
    const palette = {
      not_started: colour("--status-idle"), in_progress: colour("--status-active"), completed: colour("--status-done"),
      blocked: colour("--status-blocked"), paused: colour("--status-hold"), cancelled: colour("--status-idle"),
    };
    for (const id of layout.order) {
      const p = layout.positions.get(id);
      base.fillStyle = palette[node(id)?.status] || palette.not_started;
      base.globalAlpha = id === state.selectedId ? 1 : 0.75;
      base.fillRect(6 + p.x * minimapScale, 6 + p.y * minimapScale, Math.max(2, p.w * minimapScale), Math.max(1.5, p.h * minimapScale));
    }
  }
  context.clearRect(0, 0, width, height);
  context.drawImage(minimapBase, 0, 0);
  const visible = worldViewport();
  context.strokeStyle = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim() || "#0b6470";
  context.lineWidth = 1.5;
  context.strokeRect(6 + visible.x * minimapScale, 6 + visible.y * minimapScale, visible.w * minimapScale, visible.h * minimapScale);
}

function minimapNavigate(event) {
  const canvas = $("#minimap");
  const rect = canvas.getBoundingClientRect();
  const worldX = ((event.clientX - rect.left) * (canvas.width / rect.width) - 6) / minimapScale;
  const worldY = ((event.clientY - rect.top) * (canvas.height / rect.height) - 6) / minimapScale;
  const box = container().getBoundingClientRect();
  const { k } = view.viewport;
  setViewport({ k, x: box.width / 2 - worldX * k, y: box.height / 2 - worldY * k });
}

// ---------------------------------------------------------------- toolbar over the selection
function placeToolbar() {
  const toolbar = $("#node-toolbar");
  const id = state.selectedId;
  const position = id && view.layout?.positions.get(id);
  if (!position || view.editing || view.drag?.active) { toolbar.classList.add("hidden"); return; }
  const { x, y, k } = view.viewport;
  toolbar.classList.remove("hidden");
  const isRoot = !parentId(id);
  toolbar.querySelector('[data-action="sibling"]').classList.toggle("hidden", isRoot);
  toolbar.querySelector('[data-action="complete"]').classList.toggle("hidden", isRoot);
  const left = position.x * k + x;
  // Above the block, so the branches below stay visible; under it when there is no room.
  const above = position.y * k + y - 35;
  const top = above > 2 ? above : (position.y + position.h) * k + y + 14;
  toolbar.style.setProperty("--toolbar-x", `${Math.round(left)}px`);
  toolbar.style.setProperty("--toolbar-y", `${Math.round(top)}px`);
}

// ---------------------------------------------------------------- selection
export function select(id, { center = true, focusTree = false } = {}) {
  if (!id || !node(id)) return;
  state.selectedId = id;
  emit("selected", id);
  scheduleRender();
  if (center) requestAnimationFrame(() => centerOn(id, { onlyIfHidden: true }));
  if (focusTree) svg().focus({ preventScroll: true });
}

export function toggleCollapse(id, force) {
  const item = node(id);
  if (!item?.children.length) return;
  const collapse = force ?? !view.collapsed.has(id);
  if (collapse) view.collapsed.add(id); else view.collapsed.delete(id);
  saveCollapsed();
  scheduleRender();
}

export function setAllCollapsed(collapse) {
  const project = currentProject();
  if (!project) return;
  view.collapsed = new Set();
  if (collapse) {
    for (const child of project.children) for (const grandchild of child.children) if (grandchild.children.length) view.collapsed.add(grandchild.id);
    for (const child of project.children) if (child.children.length && collapse === "all") view.collapsed.add(child.id);
  }
  saveCollapsed();
  view.fitPending = true;
  scheduleRender();
}

// ---------------------------------------------------------------- search
export function setQuery(text) {
  view.query = text.trim().toLowerCase();
  const project = currentProject();
  view.matches = [];
  if (view.query && project) {
    const stack = [project];
    while (stack.length) {
      const item = stack.pop();
      const haystack = `${item.title} ${item.description || ""} ${(item.tags || []).join(" ")}`.toLowerCase();
      if (haystack.includes(view.query)) view.matches.push(item.id);
      for (let index = item.children.length - 1; index >= 0; index -= 1) stack.push(item.children[index]);
    }
  }
  view.matchIndex = -1;
  $("#search-count").textContent = view.query ? `${view.matches.length} found` : "";
  scheduleRender();
}

export function nextMatch(step = 1) {
  if (!view.matches.length) return;
  view.matchIndex = (view.matchIndex + step + view.matches.length) % view.matches.length;
  const id = view.matches[view.matchIndex];
  $("#search-count").textContent = `${view.matchIndex + 1} of ${view.matches.length}`;
  select(id, { center: false });
  requestAnimationFrame(() => centerOn(id));
}

// ---------------------------------------------------------------- inline editing
export function startRename(id) {
  const item = node(id);
  if (!item) return;
  openEditor(id, item.title, async (title) => {
    if (title && title !== item.title) {
      const { patchNode } = await import("./core.js");
      await patchNode(id, { title }, { undoLabel: "Rename" }).catch(() => {});
    }
  });
}

/** Add a child (or a sibling after `afterId`) with an inline title field. */
export function startAdd(parent, afterId = null) {
  const parentNode = node(parent);
  if (!parentNode) return;
  finishEditing(false);
  const type = CHILD_TYPE[typeOf(parentNode)] || "task";
  const draft = { id: "__draft__", title: "", node_type: type, status: "not_started", priority: 3, children: [], progress_override: null, tags: [], due_date: null };
  const index = afterId ? parentNode.children.findIndex((child) => child.id === afterId) + 1 : parentNode.children.length;
  parentNode.children.splice(index, 0, draft);
  view.collapsed.delete(parent);
  reindex();
  state.selectedId = draft.id;
  render();
  centerOn(draft.id, { onlyIfHidden: true });
  openEditor(draft.id, "", async (title, { again } = {}) => {
    const at = parentNode.children.indexOf(draft);
    parentNode.children.splice(at, 1);
    reindex();
    if (!title) {
      state.selectedId = afterId || parent;
      render();
      emit("selected", state.selectedId);
      return;
    }
    try {
      const created = await request("/nodes", { method: "POST", body: { title, parent_id: parent, node_type: type } });
      created.children = [];
      parentNode.children.splice(at, 0, created);
      reindex();
      if (at < parentNode.children.length - 1) {
        await request(`/nodes/${created.id}`, { method: "PATCH", body: { position: at } }).catch(() => {});
      }
      state.selectedId = created.id;
      pushUndo(`Add “${title}”`, () => removeNodeLocally(created.id, true));
      render();
      emit("selected", created.id);
      emit("changed", { ids: [created.id] });
      scheduleSync();
      if (again) startAdd(parent, created.id);
    } catch (error) {
      toast(error.message);
      render();
    }
  }, { allowAgain: true });
}

async function removeNodeLocally(id, permanent) {
  const parent = parentId(id);
  await request(`/nodes/${id}`, { method: "DELETE" });
  const parentNode = node(parent);
  if (parentNode) parentNode.children = parentNode.children.filter((child) => child.id !== id);
  reindex();
  if (state.selectedId === id) state.selectedId = parent;
  emit("changed", { ids: [parent] });
  emit("selected", state.selectedId);
  if (permanent) scheduleSync(300);
}

function openEditor(id, value, commit, { allowAgain = false } = {}) {
  const position = view.layout?.positions.get(id);
  if (!position) return;
  const input = $("#inline-editor");
  const { x, y, k } = view.viewport;
  input.style.setProperty("--editor-x", `${Math.round(position.x * k + x + 12 * k)}px`);
  input.style.setProperty("--editor-y", `${Math.round(position.y * k + y + (position.h * k) / 2 - 17)}px`);
  input.style.setProperty("--editor-w", `${Math.round((position.w - 24) * k)}px`);
  input.value = value;
  input.placeholder = id === "__draft__" ? "Name it, Enter to save (Esc cancels)" : "Rename";
  input.classList.remove("hidden");
  view.editing = { id, commit, allowAgain };
  placeToolbar();
  input.focus();
  input.select();
}

export function finishEditing(save = true, options = {}) {
  const editing = view.editing;
  if (!editing) return;
  view.editing = null;
  const input = $("#inline-editor");
  input.classList.add("hidden");
  const value = input.value.trim();
  editing.commit(save ? value : "", options);
  svg().focus({ preventScroll: true });
}

// ---------------------------------------------------------------- deleting
export async function deleteNode(id) {
  const item = node(id);
  if (!item) return;
  const count = item.children.length ? ` and its ${countDescendants(item)} sub-blocks` : "";
  const isProject = !parentId(id);
  if (!confirm(`Delete “${item.title}”${count}? You can restore it from Recently deleted or with Ctrl+Z.`)) return;
  try {
    const parent = parentId(id);
    const siblings = parent ? node(parent).children : state.roots;
    const index = siblings.indexOf(item);
    await request(`/nodes/${id}`, { method: "DELETE" });
    if (parent) node(parent).children.splice(index, 1);
    else state.roots.splice(index, 1);
    reindex();
    const next = siblings[index] || siblings[index - 1];
    state.selectedId = next?.id || parent;
    if (isProject) emit("project-removed", id);
    emit("changed", { ids: [parent] });
    emit("selected", state.selectedId);
    const trash = await request("/trash");
    const entry = trash.find((candidate) => candidate.node_id === id);
    if (entry) {
      pushUndo(`Delete “${item.title}”`, async () => {
        const restored = await request(`/trash/${entry.event_id}/restore`, { method: "POST" });
        state.selectedId = restored.id;
        if (isProject) state.projectId = restored.project_id;
        emit("sync-now");
      }, { eventId: entry.event_id });
    }
    toast(`Deleted “${item.title}”`, { label: "Undo", run: () => import("./core.js").then((core) => core.undoLatest()) });
  } catch (error) {
    toast(error.message);
  }
}

function countDescendants(item) {
  let total = 0;
  const stack = [...item.children];
  while (stack.length) { const current = stack.pop(); total += 1; stack.push(...current.children); }
  return total;
}

// ---------------------------------------------------------------- completion
export async function toggleComplete(id) {
  const item = node(id);
  if (!item || !parentId(id)) return;
  const completing = item.status !== "completed";
  const openChildren = completing ? countOpen(item) : 0;
  let cascade = false;
  if (openChildren) {
    cascade = confirm(`“${item.title}” has ${openChildren} open sub-blocks. Complete them too?\n\nOK completes everything; Cancel completes only this block.`);
  }
  await setStatuses([{ id, status: completing ? "completed" : "in_progress" }], {
    cascade, label: completing ? `Complete “${item.title}”` : `Reopen “${item.title}”`,
  }).catch(() => {});
}

function countOpen(item) {
  let total = 0;
  const stack = [...item.children];
  while (stack.length) {
    const current = stack.pop();
    if (!DONE_STATUSES.has(current.status)) total += 1;
    stack.push(...current.children);
  }
  return total;
}

// ---------------------------------------------------------------- drag and drop
function worldPoint(event) {
  const rect = container().getBoundingClientRect();
  const { x, y, k } = view.viewport;
  return { x: (event.clientX - rect.left - x) / k, y: (event.clientY - rect.top - y) / k };
}

function hitNode(point, exclude) {
  for (const id of view.layout.order) {
    if (exclude.has(id)) continue;
    const p = view.layout.positions.get(id);
    if (point.x >= p.x - 6 && point.x <= p.x + p.w + 6 && point.y >= p.y - 6 && point.y <= p.y + p.h + 6) return { id, p };
  }
  return null;
}

function dropPlan(point) {
  const drag = view.drag;
  const hit = hitNode(point, drag.ids);
  if (!hit) return null;
  const isRoot = !parentId(hit.id);
  // Blocks in a column are ordered top to bottom, branches in a row left to right.
  const ratio = hit.p.rail !== undefined ? (point.y - hit.p.y) / hit.p.h : (point.x - hit.p.x) / hit.p.w;
  let zone = ratio < 0.28 ? "before" : ratio > 0.72 ? "after" : "inside";
  if (isRoot) zone = "inside";
  return { target: hit.id, zone, p: hit.p };
}

function showDropIndicator(plan) {
  const indicator = $("#drop-indicator");
  if (!plan) { indicator.setAttribute("class", "hidden"); return; }
  const { p, zone } = plan;
  if (zone === "inside") {
    indicator.setAttribute("class", "drop-inside");
    indicator.setAttribute("d", `M${p.x - 4} ${p.y - 4}h${p.w + 8}v${p.h + 8}h${-p.w - 8}z`);
  } else {
    indicator.setAttribute("class", "drop-line");
    indicator.setAttribute("d", p.rail !== undefined ? `M${p.x} ${zone === "before" ? p.y - 6 : p.y + p.h + 6}h${p.w}` : `M${zone === "before" ? p.x - 10 : p.x + p.w + 10} ${p.y}v${p.h}`);
  }
}

async function performDrop(plan, id) {
  const item = node(id);
  const oldParent = parentId(id);
  const oldSiblings = node(oldParent).children;
  const oldIndex = oldSiblings.indexOf(item);
  let newParent;
  let index;
  if (plan.zone === "inside") {
    newParent = plan.target;
    index = node(newParent).children.filter((child) => child.id !== id).length;
  } else {
    newParent = parentId(plan.target);
    const siblings = node(newParent).children.filter((child) => child.id !== id);
    index = siblings.findIndex((child) => child.id === plan.target) + (plan.zone === "after" ? 1 : 0);
  }
  if (newParent === oldParent && index === oldIndex) return;
  // Optimistic move.
  oldSiblings.splice(oldIndex, 1);
  node(newParent).children.splice(index, 0, item);
  view.collapsed.delete(newParent);
  reindex();
  render();
  try {
    await request(`/nodes/${id}`, { method: "PATCH", body: { parent_id: newParent, position: index } });
    pushUndo(`Move “${item.title}”`, async () => {
      await request(`/nodes/${id}`, { method: "PATCH", body: { parent_id: oldParent, position: oldIndex } });
      emit("sync-now");
    });
    toast(plan.zone === "inside" ? `Moved “${item.title}” into “${node(newParent).title}”` : `Moved “${item.title}” ${plan.zone} “${node(plan.target).title}”`);
    scheduleSync(600);
  } catch (error) {
    toast(error.message);
    emit("sync-now");
  }
}

// ---------------------------------------------------------------- pointer handling
export function install() {
  const host = svg();
  const box = container();

  host.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    finishEditing(true);
    const target = event.target.closest(".node");
    const action = event.target.closest("[data-action]")?.dataset.action;
    if (target && action) return; // handled on click
    if (target) {
      const id = target.dataset.id;
      view.drag = { id, start: { x: event.clientX, y: event.clientY }, active: false, ids: null, pointer: event.pointerId };
      return;
    }
    view.pan = { x: event.clientX, y: event.clientY, origin: { ...view.viewport }, pointer: event.pointerId, moved: false };
    host.setPointerCapture(event.pointerId);
    host.classList.add("panning");
  });

  host.addEventListener("pointermove", (event) => {
    if (view.pan) {
      const dx = event.clientX - view.pan.x;
      const dy = event.clientY - view.pan.y;
      if (Math.abs(dx) + Math.abs(dy) > 2) view.pan.moved = true;
      view.viewport = { ...view.pan.origin, x: view.pan.origin.x + dx, y: view.pan.origin.y + dy };
      viewportMoved();
      return;
    }
    const drag = view.drag;
    if (!drag) return;
    if (!drag.active) {
      if (Math.hypot(event.clientX - drag.start.x, event.clientY - drag.start.y) < 6 || !parentId(drag.id)) return;
      drag.active = true;
      drag.ids = new Set(collectIds(drag.id));
      view.dragIds = drag.ids;
      host.setPointerCapture(drag.pointer);
      host.classList.add("dragging");
      $("#node-toolbar").classList.add("hidden");
      scheduleRender();
    }
    const point = worldPoint(event);
    drag.plan = dropPlan(point);
    showDropIndicator(drag.plan);
    const ghost = $("#drag-ghost");
    ghost.textContent = node(drag.id).title;
    ghost.classList.remove("hidden");
    const rect = box.getBoundingClientRect();
    ghost.style.setProperty("--ghost-x", `${event.clientX - rect.left + 14}px`);
    ghost.style.setProperty("--ghost-y", `${event.clientY - rect.top + 10}px`);
    edgeScroll(event, rect);
  });

  const endPointer = async (event) => {
    if (view.pan) {
      const moved = view.pan.moved;
      view.pan = null;
      host.classList.remove("panning");
      if (!moved && event.type === "pointerup" && !event.target.closest(".node")) {
        // A plain click on empty canvas keeps the selection (avoids losing context).
      }
      return;
    }
    const drag = view.drag;
    view.drag = null;
    view.dragIds = null;
    host.classList.remove("dragging");
    $("#drop-indicator").setAttribute("class", "hidden");
    $("#drag-ghost").classList.add("hidden");
    if (!drag) return;
    if (drag.active) {
      if (drag.plan && event.type === "pointerup") await performDrop(drag.plan, drag.id);
      scheduleRender();
      return;
    }
    if (event.type === "pointerup") select(drag.id, { center: false, focusTree: true });
  };
  host.addEventListener("pointerup", endPointer);
  host.addEventListener("pointercancel", endPointer);

  host.addEventListener("click", (event) => {
    const action = event.target.closest("[data-action]")?.dataset.action;
    const target = event.target.closest(".node");
    if (!target || !action) return;
    const id = target.dataset.id;
    if (action === "toggle") toggleCollapse(id);
    if (action === "tick") toggleComplete(id);
  });

  host.addEventListener("dblclick", (event) => {
    const target = event.target.closest(".node");
    if (target && !event.target.closest("[data-action]")) startRename(target.dataset.id);
    else if (!target) fit();
  });

  host.addEventListener("wheel", (event) => {
    event.preventDefault();
    const rect = box.getBoundingClientRect();
    if (event.ctrlKey || event.metaKey) {
      zoomBy(Math.exp(-event.deltaY * 0.0022), { x: event.clientX - rect.left, y: event.clientY - rect.top });
    } else {
      view.viewport = { ...view.viewport, x: view.viewport.x - event.deltaX, y: view.viewport.y - event.deltaY };
      viewportMoved();
    }
  }, { passive: false });

  const minimap = $("#minimap");
  let minimapDrag = false;
  minimap.addEventListener("pointerdown", (event) => { minimapDrag = true; minimap.setPointerCapture(event.pointerId); minimapNavigate(event); });
  minimap.addEventListener("pointermove", (event) => { if (minimapDrag) minimapNavigate(event); });
  minimap.addEventListener("pointerup", () => { minimapDrag = false; });

  const editor = $("#inline-editor");
  editor.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      finishEditing(true, { again: view.editing?.allowAgain && !event.shiftKey });
    } else if (event.key === "Escape") {
      event.preventDefault();
      if (view.editing?.id === "__draft__") editor.value = "";
      finishEditing(view.editing?.id !== "__draft__" ? false : true);
    } else if (event.key === "Tab") {
      event.preventDefault();
      finishEditing(true);
    }
    event.stopPropagation();
  });
  editor.addEventListener("blur", () => setTimeout(() => finishEditing(true), 0));

  $("#node-toolbar").addEventListener("click", (event) => {
    const action = event.target.closest("button")?.dataset.action;
    const id = state.selectedId;
    if (!action || !id) return;
    if (action === "child") startAdd(id);
    if (action === "sibling") startAdd(parentId(id), id);
    if (action === "complete") toggleComplete(id);
    if (action === "focus") emit("focus-mode", id);
    if (action === "rename") startRename(id);
  });

  new ResizeObserver(() => scheduleRender()).observe(box);
  on("changed", () => scheduleRender());
}

function collectIds(id) {
  const result = [];
  const stack = [node(id)];
  while (stack.length) {
    const current = stack.pop();
    result.push(current.id);
    stack.push(...current.children);
  }
  return result;
}

let scrollTimer = 0;
function edgeScroll(event, rect) {
  const margin = 40;
  const dx = event.clientX < rect.left + margin ? 18 : event.clientX > rect.right - margin ? -18 : 0;
  const dy = event.clientY < rect.top + margin ? 18 : event.clientY > rect.bottom - margin ? -18 : 0;
  if (!dx && !dy) return;
  const now = performance.now();
  if (now - scrollTimer < 30) return;
  scrollTimer = now;
  view.viewport = { ...view.viewport, x: view.viewport.x + dx, y: view.viewport.y + dy };
  viewportMoved();
}

export { recompute };
