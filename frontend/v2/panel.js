// The contextual control panel: Overview, Dependencies, Activity, AI Assist.
// Everything about the selected block is edited here; no AI call is made
// unless the user presses an AI Assist button.
import {
  $, $$, DONE_STATUSES, JOURNAL_KINDS, STATUS_NAMES, STATUS_ORDER, TYPE_NAMES, emit, escapeHtml, hours, isLeaf,
  localToday, node, on, parentId, patchNode, pathOf, pct, projectOf, pushUndo, relativeDue, relativeTime, request,
  savePref, scheduleSync, shortDate, state, subtree, toast, typeOf, tzOffset, isWaiting, OPEN_STATUSES, reindex, recompute,
} from "./core.js";
import { parseOutline } from "./outline.mjs";

const TABS = ["overview", "dependencies", "activity", "assist"];
let activeTab = localStorage.getItem("disclosure-panel-tab") || "overview";
let loadToken = 0;
let assistResult = null;
const panel = () => $("#control-panel");

export function install() {
  on("selected", () => { assistResult = null; renderPanel(); });
  on("changed", ({ ids = [] } = {}) => {
    const selected = state.selectedId;
    if (!selected || !node(selected)) return;
    if (!editing($("#panel-head"))) refreshHeader();
    const touches = ids.some((id) => id === selected || parentId(id) === selected);
    if (activeTab === "overview" && touches && !editing($("#panel-body"))) {
      const body = $("#panel-body");
      if (body) { body.innerHTML = overviewMarkup(node(selected)); $$("textarea.autogrow", body).forEach(autoGrow); }
    }
  });
  on("ai-status", () => { if (activeTab === "assist") renderTab(); });
  const root = panel();
  root.addEventListener("click", onClick);
  root.addEventListener("change", onChange);
  root.addEventListener("keydown", onKeydown);
  root.addEventListener("focusout", onBlur);
  root.addEventListener("input", (event) => {
    const input = event.target;
    if (input.id !== "dep-search") return;
    clearTimeout(depTimer);
    depTimer = setTimeout(() => {
      const results = searchTargets(input.value);
      $("#dep-results").innerHTML = results.map((item) => `<li><button type="button" data-dep-pick="${escapeHtml(item.id)}">${escapeHtml(item.title)}<small>${escapeHtml(pathOf(item.id).slice(0, -1).join(" / "))}</small></button></li>`).join("") || (input.value.trim() ? '<li class="muted small">No matching blocks</li>' : "");
    }, 120);
  });
}

/** True while the user is typing in a field inside `root` (never re-render under them). */
function editing(root) {
  const active = document.activeElement;
  return Boolean(root && active && root.contains(active) && active.matches("input, textarea, select"));
}

/** Re-render after a background refresh without disturbing a field being edited. */
export function refreshPanel() {
  const root = panel();
  if (editing(root) && root.dataset.nodeId === state.selectedId) { refreshHeaderIfIdle(); return; }
  renderPanel();
}
function refreshHeaderIfIdle() { if (!editing($("#panel-head"))) refreshHeader(); }

export function setTab(tab) {
  if (!TABS.includes(tab)) return;
  activeTab = tab;
  savePref("disclosure-panel-tab", tab);
  renderPanel();
}

// ---------------------------------------------------------------- layout
export function renderPanel() {
  const root = panel();
  const item = node(state.selectedId);
  if (!item || item.id === "__draft__") {
    root.innerHTML = `<div class="panel-empty"><p class="eyebrow">CONTROL CENTRE</p><h2>Select a block</h2><p>Click any block in the tree, or use the arrow keys. Its details, dependencies, history and AI help appear here.</p></div>`;
    return;
  }
  root.dataset.nodeId = item.id;
  root.innerHTML = `
    <header class="panel-head" id="panel-head"></header>
    <nav class="panel-tabs" role="tablist" aria-label="Block details">
      ${TABS.map((tab) => `<button type="button" role="tab" data-tab="${tab}" aria-selected="${tab === activeTab}" class="${tab === activeTab ? "active" : ""}">${{ overview: "Overview", dependencies: "Dependencies", activity: "Activity", assist: "✦ AI Assist" }[tab]}${tab === "dependencies" ? depCount(item.id) : ""}</button>`).join("")}
    </nav>
    <div class="panel-body" id="panel-body" role="tabpanel"></div>`;
  refreshHeader();
  renderTab();
}

function depCount(id) {
  const count = state.dependencies.filter((edge) => edge.source_id === id || edge.target_id === id).length;
  return count ? ` <span class="tab-count">${count}</span>` : "";
}

function refreshHeader() {
  const item = node(state.selectedId);
  const head = $("#panel-head");
  if (!item || !head) return;
  const type = typeOf(item);
  const path = pathOf(item.id);
  const crumbs = [];
  let current = parentId(item.id);
  while (current) { crumbs.unshift(current); current = parentId(current); }
  const [done, total] = state.workItems.get(item.id) || [0, 1];
  const isRoot = !parentId(item.id);
  // The root has no "Mark complete" button, so it keeps Completed in the status control.
  const statuses = STATUS_ORDER.filter((status) => isRoot || status !== "completed");
  const statusButtons = statuses.map((status) => `<button type="button" class="seg status-${status}${item.status === status ? " on" : ""}" data-status="${status}" aria-pressed="${item.status === status}">${STATUS_NAMES[status]}</button>`).join("");
  head.innerHTML = `
    <div class="crumbs">${crumbs.map((id) => `<button type="button" class="crumb" data-select="${escapeHtml(id)}">${escapeHtml(node(id).title)}</button>`).join('<span aria-hidden="true">›</span>')}</div>
    <div class="panel-title-row">
      <span class="type-chip type-${type}">${TYPE_NAMES[type]}</span>
      <span class="status-chip status-${item.status}">${STATUS_NAMES[item.status]}</span>
    </div>
    <textarea class="title-input" data-field="title" rows="1" maxlength="300" aria-label="Title">${escapeHtml(item.title)}</textarea>
    <div class="progress-line"><div class="progress-track"><span class="progress-fill w-${Math.round((state.progress.get(item.id) ?? 0) / 5) * 5}"></span></div>
      <strong>${pct(state.progress.get(item.id))}</strong><span>${isLeaf(item) ? (item.status === "completed" ? "done" : "work item") : `${done} of ${total} work items done`}</span></div>
    <div class="status-control segmented" role="group" aria-label="Status">${statusButtons}</div>
    <div class="quick-actions">
      ${!isRoot ? `<button type="button" class="button ${item.status === "completed" ? "" : "complete"}" data-do="complete">${item.status === "completed" ? "↺ Reopen" : "✓ Mark complete"} <kbd>C</kbd></button>` : ""}
      <button type="button" class="chip-button" data-do="child">＋ Child</button>
      ${parentId(item.id) ? '<button type="button" class="chip-button" data-do="sibling">＋ Sibling</button>' : ""}
      ${parentId(item.id) ? '<button type="button" class="chip-button" data-do="today">☀ Today</button>' : ""}
      <button type="button" class="chip-button" data-do="focus">◎ Focus</button>
      <button type="button" class="chip-button danger" data-do="delete" aria-label="Delete">Delete</button>
    </div>`;
  autoGrow($(".title-input", head));
  void path;
}

function renderTab() {
  const body = $("#panel-body");
  if (!body) return;
  const item = node(state.selectedId);
  if (activeTab === "overview") body.innerHTML = overviewMarkup(item);
  if (activeTab === "dependencies") { body.innerHTML = '<p class="muted">Loading dependencies…</p>'; loadDependencies(item.id); }
  if (activeTab === "activity") { body.innerHTML = activityShell(item); loadActivity(item.id); }
  if (activeTab === "assist") body.innerHTML = assistMarkup(item);
  $$("textarea.autogrow", body).forEach(autoGrow);
  if (activeTab === "overview") loadInsights(item.id);
}

// ---------------------------------------------------------------- overview
function overviewMarkup(item) {
  const type = typeOf(item);
  const leaf = isLeaf(item);
  const isRoot = !parentId(item.id);
  const priority = [1, 2, 3, 4, 5].map((value) => `<button type="button" class="prio${item.priority === value ? " on" : ""}" data-priority="${value}" aria-pressed="${item.priority === value}" title="Priority ${value}">P${value}</button>`).join("");
  const children = item.children.slice(0, 40);
  const manual = state.mode === "leaves" ? leaf : true;
  return `
  ${item.status === "cancelled" ? '<p class="banner">Cancelled blocks are left out of progress.</p>' : ""}
  <section class="field-grid facts">
    <label><span class="field-label">Type</span><select data-field="node_type">${["phase", "milestone", "task", "subtask"].concat(isRoot ? ["project"] : []).map((value) => `<option value="${value}"${(isRoot ? item.node_type : type) === value ? " selected" : ""}>${TYPE_NAMES[value]}</option>`).join("")}${!["phase", "milestone", "task", "subtask", "project"].includes(item.node_type) ? `<option value="${escapeHtml(item.node_type)}" selected>${escapeHtml(item.node_type)}</option>` : ""}</select></label>
    <div><span class="field-label">Priority</span><div class="prio-row" role="group" aria-label="Priority">${priority}</div></div>
    <label><span class="field-label">Start</span><input type="date" data-field="start_date" value="${escapeHtml(item.start_date || "")}"></label>
    <label><span class="field-label">Deadline ${item.due_date ? `<em class="${dueTone(item)}">${escapeHtml(relativeDue(item.due_date))}</em>` : ""}</span><input type="date" data-field="due_date" value="${escapeHtml(item.due_date || "")}"></label>
    <label><span class="field-label">Estimate (hours)</span><input type="number" min="0" step="0.5" data-field="estimate_hours" value="${item.estimate_hours ?? ""}" placeholder="${legacyEstimate(item)}"></label>
    <label><span class="field-label">Actual (hours)</span><input type="number" min="0" step="0.5" data-field="actual_hours" value="${item.actual_hours ?? ""}" placeholder="—"></label>
  </section>
  ${!leaf ? rollup(item) : ""}
  ${manual && !isRoot && leaf && item.status !== "completed" ? `<section class="field-group"><div class="field-label">Partial progress <span class="muted">(optional, for a single task)</span></div><div class="prio-row">${[null, 25, 50, 75].map((value) => `<button type="button" class="prio${(item.progress_override ?? null) === value ? " on" : ""}" data-progress="${value ?? ""}">${value === null ? "Auto" : `${value}%`}</button>`).join("")}</div></section>` : ""}
  <section class="field-group">
    <label><span class="field-label">Description</span><textarea class="autogrow" data-field="description" rows="3" maxlength="5000" placeholder="Goal, scope and what “done” means">${escapeHtml(item.description || "")}</textarea></label>
    <label><span class="field-label">Tags</span><input data-field="tags" value="${escapeHtml((item.tags || []).join(", "))}" placeholder="comma, separated"></label>
    <label><span class="field-label">Notes</span><textarea class="autogrow" data-field="notes" rows="2" maxlength="10000" placeholder="Working notes (use Activity for dated journal entries)">${escapeHtml(item.notes || "")}</textarea></label>
  </section>
  <section class="field-group" id="sub-blocks"><div class="field-label">Sub-blocks <span class="muted">${item.children.length ? `${item.children.filter((child) => child.status === "completed").length} of ${item.children.length} done` : "none yet"}</span></div>
    ${children.length ? `<ul class="child-list">${children.map((child) => `<li><button type="button" class="tick-mini${child.status === "completed" ? " on" : ""}" data-tick="${escapeHtml(child.id)}" aria-label="Toggle complete: ${escapeHtml(child.title)}"></button><button type="button" class="child-link status-${child.status}" data-select="${escapeHtml(child.id)}">${escapeHtml(child.title)}</button><span class="muted small num">${pct(state.progress.get(child.id))}</span></li>`).join("")}</ul>` : ""}
    <input class="add-child" data-add-child maxlength="300" placeholder="Add a ${escapeHtml(TYPE_NAMES[defaultChildType(item.id)].toLowerCase())} and press Enter" aria-label="Add a sub-block">
  </section>
  ${item.status !== "cancelled" ? `<button type="button" class="text-link small cancel-link" data-status="cancelled">Cancel this block</button>` : `<button type="button" class="text-link small cancel-link" data-status="not_started">Restore from cancelled</button>`}
  ${!isRoot ? `<section class="field-group"><span class="field-label">Location</span><div class="move-row"><span class="muted small">In ${escapeHtml(node(parentId(item.id)).title)}</span><button type="button" class="text-link small" data-do="move">Move to…</button></div><div id="move-picker" class="hidden"></div></section>` : ""}
  <section class="field-group meta">
    <div><span>Created</span><span>${escapeHtml(new Date(item.created_at).toLocaleString())}</span></div>
    ${item.completed_at ? `<div><span>Completed</span><span>${escapeHtml(new Date(item.completed_at).toLocaleString())}</span></div>` : ""}
    <div><span>Updated</span><span>${escapeHtml(relativeTime(item.updated_at))}</span></div>
  </section>
  <section class="field-group" id="node-insights"></section>`;
}

function rollup(item) {
  const all = subtree(item.id).slice(1);
  const counts = { blocked: 0, overdue: 0, in_progress: 0, estimate: 0, actual: 0 };
  for (const child of all) {
    if (child.status === "blocked") counts.blocked += 1;
    if (child.status === "in_progress") counts.in_progress += 1;
    if (child.due_date && !DONE_STATUSES.has(child.status) && child.due_date < localToday()) counts.overdue += 1;
    if (isLeaf(child)) { counts.estimate += child.estimate_hours || 0; counts.actual += child.actual_hours || 0; }
  }
  return `<section class="rollup">
    <div><strong>${counts.in_progress}</strong><span>in progress</span></div>
    <div class="${counts.blocked ? "warn" : ""}"><strong>${counts.blocked}</strong><span>blocked</span></div>
    <div class="${counts.overdue ? "warn" : ""}"><strong>${counts.overdue}</strong><span>overdue</span></div>
    <div><strong>${counts.estimate ? hours(counts.estimate) : "—"}</strong><span>estimated${counts.actual ? ` · ${hours(counts.actual)} spent` : ""}</span></div>
  </section>`;
}

function legacyEstimate(item) {
  const days = item.metadata?.estimated_days;
  return days ? `≈ ${days} day${days === 1 ? "" : "s"} (from plan)` : "—";
}
function dueTone(item) {
  if (DONE_STATUSES.has(item.status)) return "";
  return item.due_date < localToday() ? "overdue" : "";
}

async function loadInsights(id) {
  const token = ++loadToken;
  try {
    const info = await request(`/nodes/${id}/insights?today=${localToday()}&tz_offset=${tzOffset()}&aggregation=${state.mode}`);
    if (token !== loadToken || state.selectedId !== id || activeTab !== "overview") return;
    const box = $("#node-insights");
    if (!box) return;
    const lines = [];
    const forecast = info.forecast;
    if (forecast && !["done", "cancelled"].includes(forecast.risk)) {
      lines.push(`<div><span>Forecast</span><span class="risk risk-${escapeHtml(forecast.risk)}">${escapeHtml(forecast.risk.replaceAll("_", " "))}</span></div>`);
      if (forecast.eta) lines.push(`<div><span>Projected finish</span><span>${escapeHtml(shortDate(forecast.eta))}</span></div>`);
    }
    if (info.duration_estimate) lines.push(`<div><span>Typical duration</span><span>${info.duration_estimate.days} days</span></div>`);
    const similar = (info.similar || []).slice(0, 3);
    if (!lines.length && !similar.length) return;
    box.innerHTML = `<div class="field-label">Insights <span class="ml-badge">learned locally</span></div><div class="meta">${lines.join("")}</div>${similar.map((other) => `<button type="button" class="similar" data-select="${escapeHtml(other.id)}">${escapeHtml(other.title)} <span class="muted small">${escapeHtml(STATUS_NAMES[other.status] || "")}${other.possible_duplicate ? " · possible duplicate" : ""}</span></button>`).join("")}`;
  } catch { /* insights are optional */ }
}

// ---------------------------------------------------------------- dependencies
async function loadDependencies(id) {
  const token = ++loadToken;
  try {
    const detail = await request(`/nodes/${id}/dependencies`);
    if (token !== loadToken || state.selectedId !== id || activeTab !== "dependencies") return;
    $("#panel-body").innerHTML = dependencyMarkup(detail);
  } catch (error) {
    $("#panel-body").innerHTML = `<p class="error">${escapeHtml(error.message)}</p>`;
  }
}

function depItem(item, removable = true) {
  const link = item.link;
  return `<li class="dep-row status-${item.status}">
    <span class="dot status-${item.status}" title="${escapeHtml(STATUS_NAMES[item.status])}"></span>
    <button type="button" class="dep-title" data-open="${escapeHtml(item.id)}" data-project="${escapeHtml(item.project_id)}">${escapeHtml(item.title)}<small>${escapeHtml(item.project_title)}${item.path ? ` / ${escapeHtml(item.path)}` : ""}</small></button>
    ${removable ? `<button type="button" class="icon-button" data-remove-dep="${escapeHtml(`${link.source_id}|${link.target_id}|${link.kind}`)}" aria-label="Remove link">×</button>` : ""}
  </li>`;
}

function dependencyMarkup(detail) {
  const waiting = detail.waiting
    ? `<div class="banner waiting">⧗ Waiting for ${detail.waiting_on.length} unfinished prerequisite${detail.waiting_on.length === 1 ? "" : "s"}. It can start once they are done.</div>`
    : detail.prerequisites.length ? '<div class="banner ok">✓ All prerequisites are done. Ready to work on.</div>' : "";
  const blocked = detail.blocked ? '<div class="banner blocked">This block is marked Blocked. Note why in Activity, and set it back to In progress when it moves again.</div>' : "";
  const list = (items, empty) => items.length ? `<ul class="dep-list">${items.map((item) => depItem(item)).join("")}</ul>` : `<p class="muted small">${empty}</p>`;
  return `${blocked}${waiting}
  <section class="field-group"><div class="field-label">Needs first <span class="muted">prerequisites</span></div>${list(detail.prerequisites, "Nothing has to finish before this.")}</section>
  <section class="field-group"><div class="field-label">Unblocks <span class="muted">depends on this</span></div>${list(detail.dependents, "Nothing waits for this.")}</section>
  ${detail.related.length ? `<section class="field-group"><div class="field-label">Related</div>${list(detail.related, "")}</section>` : ""}
  <section class="field-group add-dep">
    <div class="field-label">Add a link</div>
    <div class="dep-form">
      <select id="dep-kind" aria-label="Link type"><option value="depends_on">Needs</option><option value="blocks">Blocks</option><option value="related">Related to</option></select>
      <input id="dep-search" type="search" placeholder="Search blocks in any project" autocomplete="off" aria-label="Find a block">
    </div>
    <ul id="dep-results" class="dep-results"></ul>
    <p class="muted small">Dependencies are separate from the tree: “Needs” means it must be finished first. Links to a block's own parent or children aren't allowed; the tree already relates them.</p>
  </section>`;
}

function searchTargets(text) {
  const id = state.selectedId;
  const query = text.trim().toLowerCase();
  if (!query) return [];
  const excluded = new Set(subtree(id).map((item) => item.id));
  let current = parentId(id);
  while (current) { excluded.add(current); current = parentId(current); }
  const results = [];
  for (const item of state.byId.values()) {
    if (excluded.has(item.id) || !parentId(item.id) || item.id === "__draft__") continue;
    if (item.title.toLowerCase().includes(query)) results.push(item);
    if (results.length >= 12) break;
  }
  return results;
}

async function addDependency(targetId) {
  const id = state.selectedId;
  const kind = $("#dep-kind").value;
  try {
    const edge = await request(`/nodes/${id}/dependencies`, { method: "POST", body: { target_id: targetId, kind } });
    state.dependencies.push({ source_id: id, target_id: targetId, kind, created_at: edge?.created_at });
    pushUndo("Add dependency", async () => removeDependency(id, targetId, kind, true));
    emit("changed", { ids: [id, targetId] });
    loadDependencies(id);
    refreshTabsCount();
  } catch (error) {
    toast(error.message);
  }
}

async function removeDependency(source, target, kind, silent = false) {
  await request(`/nodes/${source}/dependencies/${target}?kind=${kind}`, { method: "DELETE" });
  state.dependencies = state.dependencies.filter((edge) => !(edge.source_id === source && edge.target_id === target && edge.kind === kind));
  if (!silent) pushUndo("Remove dependency", async () => {
    await request(`/nodes/${source}/dependencies`, { method: "POST", body: { target_id: target, kind } });
    state.dependencies.push({ source_id: source, target_id: target, kind });
    emit("changed", { ids: [source, target] });
  });
  emit("changed", { ids: [source, target] });
  if (activeTab === "dependencies" && state.selectedId) loadDependencies(state.selectedId);
  refreshTabsCount();
}

function refreshTabsCount() {
  const tab = $('[data-tab="dependencies"]', panel());
  if (tab) tab.innerHTML = `Dependencies${depCount(state.selectedId)}`;
}

// ---------------------------------------------------------------- activity
function activityShell(item) {
  return `<form class="journal-form" id="journal-form">
    <div class="journal-form-row"><select name="kind" aria-label="Entry type">${Object.entries(JOURNAL_KINDS).map(([value, label]) => `<option value="${value}">${label}</option>`).join("")}</select>
    <label class="inline-check"><input type="checkbox" id="activity-children"${item.children.length ? "" : " disabled"}> Include sub-blocks</label></div>
    <textarea name="body" class="autogrow" rows="2" maxlength="20000" placeholder="Record progress, a decision, a problem, what you tried, the next step…"></textarea>
    <div class="journal-form-row end"><span class="muted small">Ctrl+Enter to save</span><button type="submit" class="button small">Add entry</button></div>
  </form>
  <ol class="timeline" id="timeline"><li class="muted">Loading…</li></ol>`;
}

export function describeEvent(event) {
  const value = event.to_value;
  switch (event.event_type) {
    case "node.created": return event.note === "imported" ? "Imported" : event.note?.includes("ai") ? "Created by AI plan" : "Created";
    case "status.changed": return `Status: ${STATUS_NAMES[event.from_value] || event.from_value || "—"} → ${STATUS_NAMES[value] || value}`;
    case "progress.updated": return `Progress set to ${value === null ? "auto" : `${value}%`}`;
    case "deadline.changed": return value ? `Deadline → ${shortDate(value)}` : "Deadline removed";
    case "node.moved": return "Moved to another branch";
    case "node.reordered": return "Reordered";
    case "node.updated": return `Edited ${Object.keys(value || {}).map((key) => key.replaceAll("_", " ")).join(", ")}`;
    case "dependency.added": return `Linked: ${value?.kind?.replace("_", " ") || ""} ${value?.target_title || ""}`;
    case "dependency.removed": return "Link removed";
    case "node.deleted": return "Deleted";
    case "node.restored": return "Restored";
    case "plan.added": return `Planned for ${shortDate(value)}`;
    case "node.reorganized": return "Sub-blocks reorganized";
    case "map.position.changed": return "Moved on the map";
    default: return event.event_type.replaceAll(".", " ");
  }
}

async function loadActivity(id) {
  const token = ++loadToken;
  const include = $("#activity-children")?.checked ? "true" : "false";
  try {
    const data = await request(`/nodes/${id}/activity?include_children=${include}`);
    if (token !== loadToken || state.selectedId !== id || activeTab !== "activity") return;
    const items = data.items;
    $("#timeline").innerHTML = items.length ? items.map((item) => item.kind === "journal"
      ? `<li class="tl-journal kind-${escapeHtml(item.journal_kind)}"><div class="tl-meta"><span class="kind-badge">${escapeHtml(JOURNAL_KINDS[item.journal_kind] || item.journal_kind)}</span>${item.node_id && item.node_id !== id ? `<button type="button" class="text-link small" data-select="${escapeHtml(item.node_id)}">${escapeHtml(item.node_title || "")}</button>` : ""}<time title="${escapeHtml(new Date(item.created_at).toLocaleString())}">${escapeHtml(relativeTime(item.created_at))}</time><button type="button" class="icon-button" data-delete-entry="${escapeHtml(item.id)}" aria-label="Delete entry">×</button></div><p>${escapeHtml(item.body)}</p></li>`
      : `<li class="tl-event"><span class="tl-dot"></span><span>${escapeHtml(describeEvent(item))}${item.node_id !== id ? ` · <button type="button" class="text-link small" data-select="${escapeHtml(item.node_id || "")}">${escapeHtml(item.node_title)}</button>` : ""}</span><time title="${escapeHtml(new Date(item.created_at).toLocaleString())}">${escapeHtml(relativeTime(item.created_at))}</time></li>`).join("")
      : '<li class="muted">No activity yet.</li>';
  } catch (error) {
    $("#timeline").innerHTML = `<li class="error">${escapeHtml(error.message)}</li>`;
  }
}

async function submitJournal(form) {
  const body = form.elements.body.value.trim();
  if (!body) return;
  const button = form.querySelector("button[type=submit]");
  button.disabled = true;
  try {
    await request("/journal", { method: "POST", body: { node_id: state.selectedId, kind: form.elements.kind.value, body } });
    form.elements.body.value = "";
    emit("journal-changed");
    loadActivity(state.selectedId);
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
}

// ---------------------------------------------------------------- AI assist
const ASSIST = [
  ["breakdown", "Break into subtasks", "Propose the next level of concrete sub-blocks"],
  ["improve_description", "Improve description", "Rewrite it with scope and a definition of done"],
  ["missing_steps", "Suggest missing steps", "Find work this branch has overlooked"],
  ["blockers", "Identify blockers", "Spot risks and missing prerequisites"],
  ["next_actions", "Recommend next actions", "What to do next in this branch"],
  ["reorganize", "Reorganize branch", "Group and reorder the direct sub-blocks"],
];

function assistMarkup(item) {
  if (!state.ai.enabled) {
    return `<div class="banner">✦ AI is off: ${escapeHtml(state.ai.reason || "no provider configured")}. The manual tools below do the same jobs without AI.</div>
    <button type="button" class="button small" data-do="ai-settings">Open AI settings</button>
    ${manualMarkup(item, true)}`;
  }
  return `<p class="muted small">Suggestions from ${escapeHtml(state.ai.label)}${state.ai.backup ? ` (${escapeHtml(state.ai.backup)} steps in if it is unavailable)` : ""}. Nothing changes until you apply it.</p>
  <label class="field-label" for="assist-guidance">Guidance <span class="muted">optional</span></label>
  <input id="assist-guidance" maxlength="1000" placeholder="e.g. keep it under 2 weeks, use PyTorch">
  <div class="assist-grid">${ASSIST.map(([action, label, hint]) => `<button type="button" class="assist-button" data-assist="${action}"${action === "reorganize" && item.children.length < 2 ? " disabled" : ""}><strong>${label}</strong><span>${hint}</span></button>`).join("")}</div>
  <div id="assist-result" class="assist-result">${assistResult ? resultMarkup(assistResult) : ""}</div>
  ${manualMarkup(item, false)}`;
}

// ---------------------------------------------------------------- manual tools (no AI)
// The same jobs as AI Assist, done by hand or computed from your own data, so nothing depends on AI.
function manualMarkup(item, open) {
  const open_ = open ? " open" : "";
  return `<details class="manual-tools" id="manual-tools"${open_}>
    <summary>Manual tools <span class="muted small">no AI needed</span></summary>
    <h4>Add sub-blocks</h4>
    <textarea id="manual-subtasks" class="mono" rows="4" maxlength="20000" placeholder="One sub-block per line; indent to nest&#10;Collect dataset !high 3h&#10;Clean data&#10;  Remove duplicates"></textarea>
    <div class="manual-row"><button type="button" class="button small" data-manual="add-subtasks">Add under “${escapeHtml(item.title.length > 40 ? `${item.title.slice(0, 40)}…` : item.title)}”</button><button type="button" class="button small quiet" data-manual="edit-description">Edit description</button></div>
    <h4>Next actions in this branch</h4>
    ${manualNextActions(item)}
    <h4>Blockers and risks</h4>
    ${manualBlockers(item)}
    <p class="muted small">To reorganize, drag blocks onto each other in the tree, or use “Move to…” in Overview.</p>
  </details>`;
}

function openLeaves(item) {
  const today = localToday();
  return subtree(item.id).filter((candidate) => candidate.id !== item.id && OPEN_STATUSES.has(candidate.status)
    && isLeaf(candidate) && candidate.status !== "blocked" && !isWaiting(candidate.id))
    .map((candidate) => ({ candidate, overdue: candidate.due_date && candidate.due_date < today }));
}

function manualNextActions(item) {
  // Actionable leaf blocks: in progress first, then overdue, then nearest deadline, then priority.
  const ranked = openLeaves(item).sort((a, b) =>
    (b.candidate.status === "in_progress") - (a.candidate.status === "in_progress")
    || b.overdue - a.overdue
    || (a.candidate.due_date || "9999").localeCompare(b.candidate.due_date || "9999")
    || (b.candidate.priority || 3) - (a.candidate.priority || 3)).slice(0, 5);
  if (!ranked.length) return `<p class="muted small">${isLeaf(item) ? "This block has no sub-blocks; it is the next action itself." : "Nothing actionable right now: everything is done, blocked or waiting."}</p>`;
  return `<ol class="manual-list">${ranked.map(({ candidate, overdue }) => `<li><button type="button" class="child-link" data-select="${escapeHtml(candidate.id)}">${escapeHtml(candidate.title)}</button><small>${candidate.status === "in_progress" ? "in progress" : overdue ? relativeDue(candidate.due_date) : candidate.due_date ? relativeDue(candidate.due_date) : `P${candidate.priority || 3}`}</small><button type="button" class="text-link small" data-plan="${escapeHtml(candidate.id)}">☀ Today</button></li>`).join("")}</ol>`;
}

function manualBlockers(item) {
  const today = localToday();
  const found = [];
  for (const candidate of subtree(item.id)) {
    if (!OPEN_STATUSES.has(candidate.status)) continue;
    if (candidate.status === "blocked") found.push([candidate, "blocked"]);
    else if (isWaiting(candidate.id)) found.push([candidate, "waiting on a prerequisite"]);
    else if (candidate.due_date && candidate.due_date < today) found.push([candidate, relativeDue(candidate.due_date)]);
    else if (candidate.status === "paused") found.push([candidate, "on hold"]);
  }
  if (!found.length) return '<p class="muted small">Nothing blocked, waiting, overdue or on hold.</p>';
  return `<ul class="manual-list">${found.slice(0, 8).map(([candidate, why]) => `<li><button type="button" class="child-link" data-select="${escapeHtml(candidate.id)}">${escapeHtml(candidate.title)}</button><small>${escapeHtml(why)}</small></li>`).join("")}${found.length > 8 ? `<li class="muted small">and ${found.length - 8} more</li>` : ""}</ul>`;
}

async function addManualSubtasks(button) {
  const id = state.selectedId;
  const box = $("#manual-subtasks");
  const { nodes } = parseOutline(box.value);
  if (!nodes.length) { toast("Write at least one sub-block"); box.focus(); return; }
  // Types follow the parent: a phase gets tasks, a task gets subtasks, nested lines go one level deeper.
  const ladder = ["phase", "milestone", "task", "subtask"];
  const start = Math.max(0, ladder.indexOf(defaultChildType(id)));
  const retype = (items, depth) => items.forEach((child) => { child.type = ladder[Math.min(start + depth, ladder.length - 1)]; retype(child.children, depth + 1); });
  retype(nodes, 0);
  button.disabled = true;
  try {
    const saved = await request("/trees/apply", { method: "POST", body: { parent_id: id, nodes, source: "manual" } });
    pushUndo(`Add ${saved.count} blocks`, async () => {
      for (const createdId of saved.created) await request(`/nodes/${createdId}`, { method: "DELETE" }).catch(() => {});
      emit("sync-now");
    });
    box.value = "";
    emit("sync-now");
    toast(`Added ${saved.count} block${saved.count === 1 ? "" : "s"} — Ctrl+Z to undo`);
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
}

async function runAssist(action) {
  const id = state.selectedId;
  const guidance = $("#assist-guidance")?.value.trim() || "";
  const box = $("#assist-result");
  $$(".assist-button", panel()).forEach((button) => { button.disabled = true; });
  box.innerHTML = `<p class="thinking">✦ ${escapeHtml(state.ai.label)} is thinking…</p>`;
  try {
    let result;
    if (action === "breakdown") {
      const data = await request(`/ai/nodes/${id}/breakdown`, { method: "POST", body: { guidance, today: localToday() } });
      result = { action, ...data };
    } else {
      result = await request(`/ai/nodes/${id}/assist`, { method: "POST", body: { action, guidance, today: localToday(), tz_offset: tzOffset() } });
    }
    if (state.selectedId !== id) return;
    if (result.notice) toast(result.notice);
    assistResult = { ...result, node_id: id };
    box.innerHTML = resultMarkup(assistResult);
    $$("textarea.autogrow", box).forEach(autoGrow);
    box.scrollIntoView({ block: "nearest", behavior: "smooth" });
  } catch (error) {
    box.innerHTML = `<p class="error">${escapeHtml(error.message)}</p><p class="muted small">The manual tools below work without AI.</p>`;
    const manual = $("#manual-tools");
    if (manual) manual.open = true;
  } finally {
    $$(".assist-button", panel()).forEach((button) => {
      button.disabled = button.dataset.assist === "reorganize" && (node(id)?.children.length || 0) < 2;
    });
  }
}

function resultMarkup(result) {
  const title = (id) => escapeHtml(result.titles?.[id] || node(id)?.title || "");
  switch (result.action) {
    case "breakdown":
      return `<p>${escapeHtml(result.summary || "")}</p><ul class="pick-list">${result.blocks.map((block, index) => `<li><label><input type="checkbox" data-pick="${index}" checked><input class="pick-title" data-pick-title="${index}" value="${escapeHtml(block.title)}" maxlength="300"></label><small>${escapeHtml(block.description || "")}${block.estimated_days ? ` · ~${block.estimated_days}d` : ""}</small></li>`).join("")}</ul><button type="button" class="button" data-apply="breakdown">Add selected</button>`;
    case "improve_description":
      return `<div class="compare"><div><div class="field-label">Proposed</div><textarea class="autogrow" id="proposed-description" rows="4">${escapeHtml(result.description)}</textarea></div></div><p class="muted small">${escapeHtml(result.rationale)}</p><button type="button" class="button" data-apply="description">Use this description</button>`;
    case "missing_steps":
      return `<p>${escapeHtml(result.summary)}</p>${result.steps.length ? `<ul class="pick-list">${result.steps.map((step, index) => `<li><label><input type="checkbox" data-pick="${index}" checked><input class="pick-title" data-pick-title="${index}" value="${escapeHtml(step.title)}" maxlength="300"></label><small>Under ${title(step.parent_id)} · ${escapeHtml(step.type)}${step.estimate_hours ? ` · ${hours(step.estimate_hours)}` : ""} · ${escapeHtml(step.rationale)}</small></li>`).join("")}</ul><button type="button" class="button" data-apply="steps">Add selected</button>` : '<p class="muted">Nothing important seems to be missing.</p>'}`;
    case "blockers":
      return `<p>${escapeHtml(result.summary)}</p>${result.blockers.map((blocker, index) => `<article class="blocker sev-${blocker.severity}"><header><strong>${escapeHtml(blocker.title)}</strong><span class="sev">${blocker.severity}</span></header><p>${escapeHtml(blocker.explanation)}</p><p><b>Mitigation:</b> ${escapeHtml(blocker.mitigation)}</p>${blocker.node_id ? `<button type="button" class="text-link small" data-select="${escapeHtml(blocker.node_id)}">${title(blocker.node_id)}</button>` : ""}<button type="button" class="text-link small" data-apply="journal-blocker" data-index="${index}">Save to journal</button></article>`).join("") || '<p class="muted">No blockers found.</p>'}`;
    case "next_actions":
      return `<p>${escapeHtml(result.summary)}</p><ol class="next-list">${result.actions.map((item) => `<li><button type="button" class="child-link" data-select="${escapeHtml(item.node_id)}">${title(item.node_id)}</button><small>${escapeHtml(item.reason)}</small><button type="button" class="text-link small" data-plan="${escapeHtml(item.node_id)}">☀ Today</button></li>`).join("") || '<li class="muted">No open blocks to recommend.</li>'}</ol>`;
    case "reorganize":
      return `<p>${escapeHtml(result.rationale)}</p><ol class="reorg">${result.order.map((entry) => {
        const group = result.groups.find((candidate) => candidate.title === entry);
        return group ? `<li><strong>▸ ${escapeHtml(group.title)}</strong><ul>${group.child_ids.map((id) => `<li>${title(id)}</li>`).join("")}</ul></li>` : `<li>${title(entry)}</li>`;
      }).join("")}</ol><button type="button" class="button" data-apply="reorganize">Apply this structure</button>`;
    default:
      return "";
  }
}

function pickedIndexes() {
  return $$("[data-pick]", panel()).filter((box) => box.checked).map((box) => Number(box.dataset.pick));
}
function pickedTitle(index, fallback) {
  return $(`[data-pick-title="${index}"]`, panel())?.value.trim() || fallback;
}

async function applyAssist(kind, button) {
  const result = assistResult;
  const id = result?.node_id;
  if (!result || !node(id)) return;
  button.disabled = true;
  try {
    if (kind === "description") {
      await patchNode(id, { description: $("#proposed-description").value.trim() }, { undoLabel: "AI description" });
      toast("Description updated — Ctrl+Z to undo");
    } else if (kind === "breakdown" || kind === "steps") {
      const groups = new Map();
      for (const index of pickedIndexes()) {
        const item = kind === "breakdown" ? result.blocks[index] : result.steps[index];
        const parent = kind === "breakdown" ? id : item.parent_id;
        if (!groups.has(parent)) groups.set(parent, []);
        groups.get(parent).push({
          ref: `n${index}`, title: pickedTitle(index, item.title), description: item.description || "",
          type: kind === "breakdown" ? defaultChildType(parent) : item.type, priority: Math.min(5, Math.max(1, item.priority || 3)),
          estimate_hours: kind === "breakdown" ? (item.estimated_days ? item.estimated_days * 8 : null) : item.estimate_hours,
        });
      }
      if (!groups.size) { toast("Tick at least one block"); return; }
      const created = [];
      for (const [parent, nodes] of groups) {
        const saved = await request("/trees/apply", { method: "POST", body: { parent_id: parent, nodes, source: "ai" } });
        created.push(...saved.created);
      }
      pushUndo(`Add ${created.length} AI blocks`, async () => {
        for (const createdId of created) await request(`/nodes/${createdId}`, { method: "DELETE" }).catch(() => {});
        emit("sync-now");
      });
      assistResult = null;
      emit("sync-now");
      toast(`Added ${created.length} block${created.length === 1 ? "" : "s"} — Ctrl+Z to undo`);
    } else if (kind === "journal-blocker") {
      const blocker = result.blockers[Number(button.dataset.index)];
      await request("/journal", { method: "POST", body: { node_id: blocker.node_id || id, kind: "problem", body: `${blocker.title}: ${blocker.explanation}\nMitigation: ${blocker.mitigation}` } });
      emit("journal-changed");
      toast("Saved to the journal");
    } else if (kind === "reorganize") {
      await request(`/nodes/${id}/reorganize`, { method: "POST", body: { groups: result.groups.map((group) => ({ title: group.title, description: group.description, child_ids: group.child_ids })), order: result.order } });
      assistResult = null;
      emit("sync-now");
      toast("Branch reorganized. Drag blocks to fine-tune.");
    }
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
}

function defaultChildType(parent) {
  const type = typeOf(node(parent));
  return { project: "phase", phase: "task", milestone: "task", task: "subtask", subtask: "subtask" }[type] || "task";
}

// ---------------------------------------------------------------- moving
function showMovePicker() {
  const picker = $("#move-picker");
  const id = state.selectedId;
  const excluded = new Set(subtree(id).map((item) => item.id));
  const options = [];
  for (const root of state.roots) {
    const stack = [[root, 0]];
    while (stack.length) {
      const [item, depth] = stack.pop();
      if (excluded.has(item.id) || item.id === "__draft__") continue;
      options.push(`<option value="${escapeHtml(item.id)}"${item.id === parentId(id) ? " selected" : ""}>${"  ".repeat(depth)}${depth ? "└ " : ""}${escapeHtml(item.title)}</option>`);
      for (let index = item.children.length - 1; index >= 0; index -= 1) stack.push([item.children[index], depth + 1]);
    }
  }
  picker.innerHTML = `<select id="move-target" size="8" aria-label="New parent">${options.join("")}</select><div class="journal-form-row end"><button type="button" class="button small" data-do="move-confirm">Move here</button></div>`;
  picker.classList.remove("hidden");
}

async function moveTo(targetId) {
  const id = state.selectedId;
  const oldParent = parentId(id);
  if (!targetId || targetId === oldParent) return;
  const oldIndex = node(oldParent).children.findIndex((child) => child.id === id);
  try {
    await request(`/nodes/${id}`, { method: "PATCH", body: { parent_id: targetId } });
    pushUndo("Move", async () => {
      await request(`/nodes/${id}`, { method: "PATCH", body: { parent_id: oldParent, position: oldIndex } });
      emit("sync-now");
    });
    const newProject = projectOfTarget(targetId);
    if (newProject !== state.projectId) emit("open-node", { projectId: newProject, nodeId: id, sync: true });
    else emit("sync-now");
    toast(`Moved to “${node(targetId).title}”`);
  } catch (error) {
    toast(error.message);
  }
}
function projectOfTarget(id) { return projectOf(id); }

// ---------------------------------------------------------------- events
async function onClick(event) {
  const target = event.target;
  const tab = target.closest("[data-tab]")?.dataset.tab;
  if (tab) return setTab(tab);
  const select = target.closest("[data-select]")?.dataset.select;
  if (select) return emit("open-node", { projectId: projectOf(select), nodeId: select });
  const open = target.closest("[data-open]");
  if (open) return emit("open-node", { projectId: open.dataset.project, nodeId: open.dataset.open });
  const id = state.selectedId;
  const status = target.closest("[data-status]")?.dataset.status;
  if (status && id) {
    if (status === node(id).status) return;
    if (status === "completed") return emit("toggle-complete", id);
    const { setStatuses } = await import("./core.js");
    return setStatuses([{ id, status }], { label: `Status: ${STATUS_NAMES[status]}` }).catch(() => {});
  }
  const priority = target.closest("[data-priority]")?.dataset.priority;
  if (priority) return patchNode(id, { priority: Number(priority) }, { undoLabel: "Priority" }).catch(() => {});
  const progress = target.closest("[data-progress]");
  if (progress) return patchNode(id, { progress_override: progress.dataset.progress === "" ? null : Number(progress.dataset.progress) }, { undoLabel: "Progress" }).catch(() => {});
  const tick = target.closest("[data-tick]")?.dataset.tick;
  if (tick) return emit("toggle-complete", tick);
  const remove = target.closest("[data-remove-dep]")?.dataset.removeDep;
  if (remove) { const [source, targetId, kind] = remove.split("|"); return removeDependency(source, targetId, kind).catch((error) => toast(error.message)); }
  const pick = target.closest("[data-dep-pick]")?.dataset.depPick;
  if (pick) return addDependency(pick);
  const assist = target.closest("[data-assist]")?.dataset.assist;
  if (assist) return runAssist(assist);
  const apply = target.closest("[data-apply]");
  if (apply) return applyAssist(apply.dataset.apply, apply);
  const manual = target.closest("[data-manual]");
  if (manual?.dataset.manual === "add-subtasks") return addManualSubtasks(manual);
  if (manual?.dataset.manual === "edit-description") {
    setTab("overview");
    return requestAnimationFrame(() => $('[data-field="description"]', panel())?.focus());
  }
  const plan = target.closest("[data-plan]")?.dataset.plan;
  if (plan) return emit("plan-today", plan);
  const entry = target.closest("[data-delete-entry]")?.dataset.deleteEntry;
  if (entry) {
    if (!confirm("Delete this journal entry?")) return;
    await request(`/journal/${entry}`, { method: "DELETE" }).catch((error) => toast(error.message));
    emit("journal-changed");
    return loadActivity(id);
  }
  const action = target.closest("[data-do]")?.dataset.do;
  if (!action) return;
  if (action === "complete") emit("toggle-complete", id);
  if (action === "child") emit("add-child", id);
  if (action === "sibling") emit("add-sibling", id);
  if (action === "today") emit("plan-today", id);
  if (action === "focus") emit("focus-mode", id);
  if (action === "delete") emit("delete-node", id);
  if (action === "ai-settings") emit("open-ai-settings");
  if (action === "move") showMovePicker();
  if (action === "move-confirm") moveTo($("#move-target").value);
}

function readField(input) {
  const field = input.dataset.field;
  let value = input.value;
  if (field === "tags") value = value.split(",").map((tag) => tag.trim()).filter(Boolean);
  else if (field === "estimate_hours" || field === "actual_hours") value = value === "" ? null : Number(value);
  else if (field === "start_date" || field === "due_date") value = value || null;
  else if (field === "title") value = value.replace(/\s+/g, " ").trim();
  return value;
}

async function saveField(input) {
  const id = state.selectedId;
  const item = node(id);
  if (!item || !input.dataset.field) return;
  const field = input.dataset.field;
  const value = readField(input);
  const current = item[field] ?? (field === "tags" ? [] : field.endsWith("hours") ? null : "");
  if (JSON.stringify(value) === JSON.stringify(current)) return;
  if (field === "title" && !value) { input.value = item.title; return; }
  await patchNode(id, { [field]: value }, { undoLabel: `Edit ${field.replace("_", " ")}` }).catch(() => {
    input.value = Array.isArray(current) ? current.join(", ") : current ?? "";
  });
}

function onChange(event) {
  const input = event.target;
  if (input.id === "activity-children") return loadActivity(state.selectedId);
  if (input.dataset.field && (input.tagName === "SELECT" || input.type === "date" || input.type === "number")) saveField(input);
}

function onBlur(event) {
  const input = event.target;
  if (input.dataset?.field && (input.tagName === "TEXTAREA" || (input.tagName === "INPUT" && !["date", "number"].includes(input.type)))) saveField(input);
}

let depTimer;
function onKeydown(event) {
  const input = event.target;
  if (input.matches("textarea.title-input") && event.key === "Enter") { event.preventDefault(); input.blur(); }
  if (input.matches("input[data-field]") && event.key === "Enter") { event.preventDefault(); input.blur(); }
  if (input.matches("textarea[data-field]") && event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); input.blur(); }
  if (input.closest("#journal-form") && event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); submitJournal(input.closest("form")); }
  if (input.id === "assist-guidance" && event.key === "Enter") event.preventDefault();
  if (input.matches("[data-add-child]") && event.key === "Enter") { event.preventDefault(); addChildFromField(input); }
  if (input.matches("[data-add-child]") && event.key === "Escape") { input.value = ""; input.blur(); }
  if (input.tagName === "TEXTAREA") requestAnimationFrame(() => autoGrow(input));
}

/** Quick add from the Sub-blocks field: create, show it at once, keep the field focused for the next one. */
async function addChildFromField(input) {
  const parent = state.selectedId;
  const title = input.value.replace(/\s+/g, " ").trim();
  if (!parent || !title || input.disabled) return;
  input.disabled = true;
  try {
    const created = await request("/nodes", { method: "POST", body: { title, parent_id: parent, node_type: defaultChildType(parent) } });
    const owner = node(parent);
    if (owner && !node(created.id)) { owner.children.push({ ...created, children: created.children || [] }); reindex(); recompute(); }
    pushUndo(`Add “${title}”`, async () => { await request(`/nodes/${created.id}`, { method: "DELETE" }); emit("sync-now"); });
    input.value = "";
    emit("changed", { ids: [created.id] });
    scheduleSync();
    if (state.selectedId === parent && activeTab === "overview") {
      const body = $("#panel-body");
      body.innerHTML = overviewMarkup(node(parent));
      $$("textarea.autogrow", body).forEach(autoGrow);
      loadInsights(parent);
      $("[data-add-child]", body)?.focus();
    }
  } catch (error) {
    toast(error.message);
  } finally {
    input.disabled = false;
  }
}

panelSubmit();
function panelSubmit() {
  document.addEventListener("submit", (event) => {
    if (event.target.id === "journal-form") { event.preventDefault(); submitJournal(event.target); }
  });
}

function autoGrow(textarea) {
  if (!textarea) return;
  textarea.style.height = "auto";
  textarea.style.height = `${Math.min(textarea.scrollHeight + 2, 420)}px`;
}

export { scheduleSync };
