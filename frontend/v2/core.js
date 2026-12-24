// Shared core: API access, the in-memory tree store with optimistic updates,
// undo, small utilities and an event bus that the views subscribe to.
import { computeProgress } from "./progress.mjs";
import { visualType } from "./tree-layout.mjs";

const API = "/api";
export const OPEN_STATUSES = new Set(["not_started", "in_progress", "blocked", "paused"]);
export const DONE_STATUSES = new Set(["completed", "cancelled"]);
export const STATUS_NAMES = {
  not_started: "Not started",
  in_progress: "In progress",
  blocked: "Blocked",
  completed: "Completed",
  paused: "On hold",
  cancelled: "Cancelled",
};
export const STATUS_ORDER = ["not_started", "in_progress", "blocked", "paused", "completed"];
export const TYPE_NAMES = { project: "Project", inbox: "Inbox", phase: "Phase", milestone: "Milestone", task: "Task", subtask: "Subtask" };
export const CHILD_TYPE = { project: "phase", inbox: "task", phase: "milestone", milestone: "task", task: "subtask", subtask: "subtask" };
export const JOURNAL_KINDS = {
  note: "Note", accomplished: "Accomplished", decision: "Decision", problem: "Problem",
  solution: "Solution tried", next_step: "Next step", observation: "Observation",
};

export const $ = (selector, root = document) => root.querySelector(selector);
export const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

// ------------------------------------------------------------------ events
const listeners = new Map();
export function on(name, handler) {
  if (!listeners.has(name)) listeners.set(name, new Set());
  listeners.get(name).add(handler);
}
export function emit(name, detail) {
  for (const handler of listeners.get(name) || []) handler(detail);
}

// ------------------------------------------------------------------ state
function pref(key, fallback) {
  try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; }
}
export function savePref(key, value) {
  try { localStorage.setItem(key, value); } catch { /* private mode */ }
}

export const state = {
  roots: [],
  byId: new Map(),
  parentOf: new Map(),
  depthOf: new Map(),
  progress: new Map(),
  workItems: new Map(),
  dependencies: [],
  projectId: pref("disclosure-project", null),
  selectedId: null,
  view: pref("disclosure-view-v2", "workspace"),
  mode: ["leaves", "equal", "weighted"].includes(pref("disclosure-progress-mode", "leaves")) ? pref("disclosure-progress-mode", "leaves") : "leaves",
  theme: pref("disclosure-theme", "system"),
  ai: { enabled: false, reason: "Checking AI availability…", label: "AI" },
  undo: [],
  loaded: false,
  inboxCount: 0,
};

// ------------------------------------------------------------------ API
let csrfToken = "";
export function setCsrf(token) { csrfToken = token || ""; }

export function errorMessage(body, status) {
  const detail = body?.detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => {
      const field = Array.isArray(item.loc) ? item.loc.filter((part) => part !== "body").join(".") : "";
      const message = String(item.msg || "Invalid value").replace(/^Value error, /, "");
      return field ? `${field.replaceAll("_", " ")}: ${message}` : message;
    }).join("; ");
  }
  return detail || `Request failed (${status})`;
}

export async function request(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { "Content-Type": "application/json", ...options.headers };
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) headers["X-CSRF-Token"] = csrfToken;
  const body = options.body !== undefined && typeof options.body !== "string" ? JSON.stringify(options.body) : options.body;
  const response = await fetch(`${API}${path}`, { ...options, body, credentials: "same-origin", headers });
  if (response.status === 401) emit("unauthorized");
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = new Error(errorMessage(data, response.status));
    error.status = response.status;
    throw error;
  }
  if (response.status === 204) return null;
  return response.json();
}

export async function authRequest(path, options = {}) {
  const response = await fetch(`${API}${path}`, {
    ...options, credentials: "same-origin", headers: { "Content-Type": "application/json", ...options.headers },
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(errorMessage(data, response.status));
  }
  return response.status === 204 ? null : response.json();
}

// ------------------------------------------------------------------ utils
export function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
}

export function localToday(offsetDays = 0) {
  const now = new Date();
  now.setDate(now.getDate() + offsetDays);
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}
export const tzOffset = () => new Date().getTimezoneOffset();
export const dayParams = (extra = {}) => new URLSearchParams({ today: localToday(), tz_offset: String(tzOffset()), ...extra });

export function parseDay(iso) {
  if (!iso) return null;
  const [year, month, day] = iso.split("-").map(Number);
  return new Date(year, month - 1, day);
}
export function shortDate(iso) {
  const day = parseDay(iso);
  return day ? day.toLocaleDateString(undefined, { month: "short", day: "numeric" }) : "";
}
export function relativeDue(iso) {
  if (!iso) return "";
  const days = Math.round((parseDay(iso) - parseDay(localToday())) / 86400000);
  if (days === 0) return "today";
  if (days === 1) return "tomorrow";
  if (days === -1) return "yesterday";
  if (days < 0) return `${-days}d overdue`;
  if (days < 7) return `in ${days}d`;
  return shortDate(iso);
}
export function dueClass(node) {
  if (!node?.due_date || DONE_STATUSES.has(node.status)) return "";
  const days = Math.round((parseDay(node.due_date) - parseDay(localToday())) / 86400000);
  return days < 0 ? "overdue" : days <= 2 ? "soon" : "";
}
export function relativeTime(timestamp) {
  if (!timestamp) return "";
  const seconds = Math.round((Date.now() - new Date(timestamp).getTime()) / 1000);
  if (seconds < 60) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 30) return `${days}d ago`;
  return new Date(timestamp).toLocaleDateString();
}
export function hours(value) {
  if (value === null || value === undefined || value === "") return "";
  return `${Number(value) % 1 ? Number(value).toFixed(1) : Number(value)}h`;
}
export function pct(value) {
  return `${Math.round(Number(value) || 0)}%`;
}

let toastTimer;
export function toast(message, action) {
  const box = $("#toast");
  box.innerHTML = `<span>${escapeHtml(message)}</span>${action ? `<button type="button" class="toast-action">${escapeHtml(action.label)}</button>` : ""}`;
  box.classList.add("visible");
  const button = $(".toast-action", box);
  if (button) button.addEventListener("click", () => { box.classList.remove("visible"); action.run(); }, { once: true });
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove("visible"), action ? 7000 : 3600);
}

export function isTyping(target = document.activeElement) {
  return Boolean(target?.closest?.("input, textarea, select, [contenteditable='true']"));
}

// ------------------------------------------------------------------ tree store
export function setRoots(roots) {
  state.roots = roots;
  reindex();
}

export function reindex() {
  state.byId = new Map();
  state.parentOf = new Map();
  state.depthOf = new Map();
  const stack = state.roots.map((root) => [root, null, 0]);
  while (stack.length) {
    const [node, parent, depth] = stack.pop();
    node.children = node.children || [];
    state.byId.set(node.id, node);
    state.parentOf.set(node.id, parent);
    state.depthOf.set(node.id, depth);
    for (const child of node.children) stack.push([child, node.id, depth + 1]);
  }
  recompute();
}

export function recompute() {
  const { progress, workItems } = computeProgress(state.roots, state.mode);
  state.progress = progress;
  state.workItems = workItems;
}

export const node = (id) => state.byId.get(id) || null;
export const parentId = (id) => state.parentOf.get(id) ?? null;
export function projectOf(id) {
  let current = id;
  while (state.parentOf.get(current)) current = state.parentOf.get(current);
  return current;
}
export const currentProject = () => node(state.projectId);
export const typeOf = (item) => visualType(item, state.depthOf.get(item.id) ?? 1);
export function pathOf(id) {
  const titles = [];
  let current = id;
  while (current) {
    titles.unshift(node(current)?.title ?? "");
    current = parentId(current);
  }
  return titles;
}
export function subtree(id) {
  const result = [];
  const stack = [node(id)].filter(Boolean);
  while (stack.length) {
    const current = stack.pop();
    result.push(current);
    stack.push(...current.children);
  }
  return result;
}
export const isLeaf = (item) => !item.children.some((child) => child.status !== "cancelled");
export function isWaiting(id) {
  const item = node(id);
  if (!item || DONE_STATUSES.has(item.status)) return false;
  return prerequisitesOf(id).some((other) => !DONE_STATUSES.has(node(other)?.status));
}
export function prerequisitesOf(id) {
  const result = [];
  for (const edge of state.dependencies) {
    if (edge.kind === "depends_on" && edge.source_id === id) result.push(edge.target_id);
    else if (edge.kind === "blocks" && edge.target_id === id) result.push(edge.source_id);
  }
  return result.filter((other) => state.byId.has(other));
}
export function projects() {
  return state.roots.filter((root) => root.node_type !== "inbox");
}
export const inbox = () => state.roots.find((root) => root.node_type === "inbox") || null;

/** Replace one node's own fields from a server response, keeping its children. */
export function mergeNode(data) {
  const existing = node(data.id);
  if (!existing) return;
  const { children, progress, ...fields } = data;
  Object.assign(existing, fields);
}

let syncTimer;
/** Debounced background refresh: catches server-side effects (cascades, ordering). */
export function scheduleSync(delay = 1200) {
  clearTimeout(syncTimer);
  syncTimer = setTimeout(() => emit("sync"), delay);
}

/**
 * Optimistic update: apply `changes` locally, re-render, send the PATCH, and
 * roll back with a message if the server refuses.
 */
export async function patchNode(id, changes, { undoLabel = "Edit", silent = false } = {}) {
  const item = node(id);
  if (!item) return null;
  const before = Object.fromEntries(Object.keys(changes).map((key) => [key, item[key]]));
  Object.assign(item, changes);
  if ("status" in changes) item.completed_at = changes.status === "completed" ? new Date().toISOString() : (before.status === "completed" ? null : item.completed_at);
  recompute();
  emit("changed", { ids: [id] });
  try {
    const saved = await request(`/nodes/${id}`, { method: "PATCH", body: changes });
    mergeNode(saved);
    recompute();
    emit("changed", { ids: [id], quiet: true });
    if (!silent) pushUndo(undoLabel, async () => {
      await patchNode(id, before, { silent: true });
    });
    scheduleSync();
    return saved;
  } catch (error) {
    Object.assign(item, before);
    recompute();
    emit("changed", { ids: [id] });
    toast(error.message);
    throw error;
  }
}

/** Status changes for many blocks at once (bulk marking, cascades, undo). */
export async function setStatuses(changes, { cascade = false, label = "Status change", silent = false } = {}) {
  const previous = changes.map(({ id }) => ({ id, status: node(id)?.status })).filter((item) => item.status);
  for (const { id, status } of changes) if (node(id)) node(id).status = status;
  recompute();
  emit("changed", { ids: changes.map((change) => change.id) });
  try {
    const result = await request("/bulk/status", { method: "POST", body: { changes, cascade } });
    for (const change of result.changed) {
      const item = node(change.id);
      if (item) {
        item.status = change.status;
        item.completed_at = change.status === "completed" ? new Date().toISOString() : null;
      }
    }
    recompute();
    emit("changed", { ids: result.changed.map((change) => change.id) });
    if (!silent && result.changed.length) {
      const restore = result.changed.map((change) => ({ id: change.id, status: change.previous_status }));
      pushUndo(label, () => setStatuses(restore, { silent: true }));
    }
    scheduleSync();
    return result;
  } catch (error) {
    for (const { id, status } of previous) if (node(id)) node(id).status = status;
    recompute();
    emit("changed", { ids: previous.map((item) => item.id) });
    toast(error.message);
    throw error;
  }
}

// ------------------------------------------------------------------ undo
export function pushUndo(label, run, extra = {}) {
  const action = { label, run, ...extra };
  state.undo.push(action);
  if (state.undo.length > 50) state.undo.shift();
  emit("undo-changed");
  return action;
}
/** Undo the latest action, or one particular action (an Undo button on its message). */
export async function undoLatest(wanted = null) {
  if (wanted && !state.undo.includes(wanted)) { toast("Already undone"); return; }
  const action = wanted || state.undo.at(-1);
  state.undo = state.undo.filter((item) => item !== action);
  emit("undo-changed");
  if (!action) {
    toast("Nothing to undo");
    return;
  }
  try {
    await action.run();
    toast(`Undid: ${action.label}`);
  } catch (error) {
    toast(`Could not undo: ${error.message}`);
  }
}
