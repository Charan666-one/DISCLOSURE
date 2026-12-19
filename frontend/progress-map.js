import { indexHierarchy, layoutVerticalTree } from "./progress-map-layout.mjs";

const API = "/api";
const NODE_WIDTH = 240;
const NODE_HEIGHT = 142;
const HORIZONTAL_GAP = 54;
const VERTICAL_GAP = 68;
const MAP_MARGIN = 64;
const PROJECT_PREFERENCE_KEY = "disclosure-project";
const AGGREGATION_PREFERENCE_KEY = "disclosure-aggregation";
const FOCUS_COLLAPSED_KEY = "disclosure-focus-collapsed";
const INSIGHTS_COLLAPSED_KEY = "disclosure-insights-collapsed";
const VIEW_KEY = "disclosure-view";
const OPEN_STATUSES = new Set(["not_started", "in_progress", "blocked", "paused"]);
const SUGGEST_DEBOUNCE_MS = 350;
const RISK_LABELS = {
  on_track: "On track",
  at_risk: "At risk",
  off_track: "Off track",
  overdue: "Overdue",
  done: "Done",
  cancelled: "Cancelled",
  no_deadline: "No deadline",
  unknown: "Not enough data",
};
const SEARCH_DEBOUNCE_MS = 120;
const DETAILS_DEBOUNCE_MS = 70;
const FOCUS_GROUPS = ["overdue", "due_soon", "in_progress", "blocked"];
const statusNames = {
  not_started: "Not started",
  in_progress: "In progress",
  blocked: "Blocked",
  completed: "Completed",
  paused: "Paused",
  cancelled: "Cancelled",
};
const branchPalette = ["#718c67", "#8198ad", "#bd9670", "#947eaa", "#6f9b9b", "#bb7d78", "#96a25e"];
function readPreference(key, legacyKey, fallback) {
  const value = localStorage.getItem(key) ?? localStorage.getItem(legacyKey);
  if (value !== null) localStorage.setItem(key, value);
  localStorage.removeItem(legacyKey);
  return value ?? fallback;
}

const state = {
  roots: [],
  projectId: readPreference(PROJECT_PREFERENCE_KEY, "orbit-project", null),
  selectedId: null,
  aggregation:
    readPreference(AGGREGATION_PREFERENCE_KEY, "orbit-aggregation", "equal") === "weighted"
      ? "weighted"
      : "equal",
  collapsed: new Set(),
  query: "",
  zoom: 1,
  panX: 0,
  panY: 0,
  fitPending: true,
  layout: null,
  layoutCache: new Map(),
  hierarchyIndexes: new Map(),
  nodesById: new Map(),
  branchById: new Map(),
  subtreeMatches: new Map(),
  viewportSize: null,
  gesture: null,
  undoStack: [],
  agenda: null,
  insights: null,
  ai: { enabled: false, reason: "Checking AI availability…" },
  breakdown: null,
  plan: null,
  view: localStorage.getItem(VIEW_KEY) === "checklist" ? "checklist" : "map",
  checklistFilter: "all",
  checklistSelected: new Set(),
};
const $ = (selector) => document.querySelector(selector);
const svg = $("#project-map");
const world = $("#map-world");
const panel = $("#detail-panel");
const nodeDialog = $("#node-dialog");
let toastTimer;
let csrfToken = "";
let searchTimer;
let detailsTimer;
let detailsRequest = 0;
let suggestTimer;
let suggestRequest = 0;

function errorMessage(body, status) {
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

async function request(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { "Content-Type": "application/json", ...options.headers };
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    headers["X-CSRF-Token"] = csrfToken;
  }
  const response = await fetch(`${API}${path}`, {
    ...options,
    credentials: "same-origin",
    headers,
  });
  if (response.status === 401) {
    showLoginScreen("Your session expired. Sign in again to continue.");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(errorMessage(body, response.status));
  }
  if (response.status === 204) return null;
  return response.json();
}

async function authRequest(path, options = {}) {
  const response = await fetch(`${API}${path}`, {
    ...options,
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...options.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(errorMessage(body, response.status));
  }
  if (response.status === 204) return null;
  return response.json();
}

function showLoginScreen(message = "") {
  $(".app-shell").classList.add("hidden");
  $("#login-screen").classList.remove("hidden");
  $("#login-error").textContent = message;
  state.roots = [];
  state.selectedId = null;
  world.innerHTML = "";
  panel.innerHTML = "";
}

function showApplication() {
  $("#login-screen").classList.add("hidden");
  $(".app-shell").classList.remove("hidden");
  $("#login-error").textContent = "";
  loadAiStatus();
}

async function submitLogin(event) {
  event.preventDefault();
  const button = $("#login-submit");
  const passwordInput = $("#login-password");
  button.disabled = true;
  $("#login-error").textContent = "";
  try {
    if (!csrfToken) {
      const csrf = await authRequest("/auth/csrf");
      csrfToken = csrf.csrf_token;
    }
    const session = await authRequest("/auth/login", {
      method: "POST",
      headers: { "X-CSRF-Token": csrfToken },
      body: JSON.stringify({ password: passwordInput.value }),
    });
    csrfToken = session.csrf_token;
    passwordInput.value = "";
    showApplication();
    await refresh();
  } catch (error) {
    $("#login-error").textContent = error.message === "Invalid credentials"
      ? "Sign-in failed. Check your password and try again."
      : error.message;
  } finally {
    button.disabled = false;
  }
}

async function signOut() {
  try {
    await authRequest("/auth/logout", {
      method: "POST",
      headers: { "X-CSRF-Token": csrfToken },
    });
    csrfToken = "";
    showLoginScreen();
    const csrf = await authRequest("/auth/csrf");
    csrfToken = csrf.csrf_token;
    $("#login-password").focus();
  } catch (error) {
    toast(error.message);
  }
}

async function bootstrapAuthentication() {
  try {
    const csrf = await authRequest("/auth/csrf");
    csrfToken = csrf.csrf_token;
    const session = await authRequest("/auth/session");
    if (!session.authenticated) {
      showLoginScreen();
      return;
    }
    csrfToken = session.csrf_token;
    showApplication();
    await refresh();
  } catch (error) {
    showLoginScreen("DISCLOSURE is temporarily unavailable. Please try again.");
  }
}

function flatten(nodes = state.roots, result = []) {
  const pending = [...nodes].reverse();
  while (pending.length) {
    const node = pending.pop();
    result.push(node);
    const children = node.children || [];
    for (let index = children.length - 1; index >= 0; index -= 1) {
      pending.push(children[index]);
    }
  }
  return result;
}

function findNode(id) {
  return state.nodesById.get(id) || flatten().find((node) => node.id === id);
}

function currentProject() {
  return findNode(state.projectId);
}

function currentProjectNodes() {
  return state.hierarchyIndexes.get(state.projectId)?.nodes || [];
}

function escapeHtml(value = "") {
  return String(value).replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function nodePath(node) {
  const parts = [node.title];
  let parent = node.parent_id ? findNode(node.parent_id) : null;
  while (parent) {
    parts.unshift(parent.title);
    parent = parent.parent_id ? findNode(parent.parent_id) : null;
  }
  return parts.join(" / ");
}

function nodeMatches(node) {
  const query = state.query.trim().toLowerCase();
  return !query || `${node.title} ${node.description} ${(node.tags || []).join(" ")}`.toLowerCase().includes(query);
}

function nodeOrDescendantMatches(node) {
  return state.subtreeMatches.get(node.id) ?? nodeMatches(node);
}

function getVisibleChildren(node) {
  return state.layout?.visibleChildren.get(node.id)
    || (node.children || []).filter(nodeOrDescendantMatches);
}

function computeLayout(root) {
  const key = `${root.id}|${state.query}|${[...state.collapsed].sort().join(",")}`;
  if (state.layoutCache.has(key)) return state.layoutCache.get(key);
  const layout = layoutVerticalTree(root, {
    collapsedIds: state.collapsed,
    matchesNode: nodeMatches,
    queryActive: Boolean(state.query),
    nodeWidth: NODE_WIDTH,
    nodeHeight: NODE_HEIGHT,
    horizontalGap: HORIZONTAL_GAP,
    verticalGap: VERTICAL_GAP,
    margin: MAP_MARGIN,
  });
  state.subtreeMatches = layout.matchesById;
  state.layoutCache = new Map([[key, layout]]);
  return layout;
}

function branchFor(node) {
  return state.branchById.get(node.id) || 0;
}

function svgTitle(title) {
  const words = String(title).split(/\s+/);
  const lines = [];
  let line = "";
  for (const word of words) {
    if (line && `${line} ${word}`.length > 23) {
      lines.push(line);
      line = word;
    } else {
      line = line ? `${line} ${word}` : word;
    }
  }
  if (line) lines.push(line);
  const visible = lines.slice(0, 2);
  if (lines.length > 2) visible[1] = `${visible[1].slice(0, 20)}…`;
  return visible.map((part, index) => `<tspan x="18" dy="${index ? 17 : 0}">${escapeHtml(part)}</tspan>`).join("");
}

function renderProjects() {
  const select = $("#project-select");
  if (!state.roots.length) {
    select.innerHTML = '<option value="">No projects yet</option>';
    $("#project-heading").textContent = "Select a project";
    $("#project-summary").textContent = "";
    $("#add-block").disabled = true;
    return;
  }
  select.innerHTML = state.roots.map((root) =>
    `<option value="${root.id}" ${root.id === state.projectId ? "selected" : ""}>${escapeHtml(root.title)}</option>`
  ).join("");
  const root = currentProject();
  if (!root) return;
  const blocks = flatten([root]).length - 1;
  $("#project-heading").textContent = root.title;
  $("#project-summary").textContent = `${blocks} progress ${blocks === 1 ? "block" : "blocks"} · ${Math.round(root.progress)}% complete`;
  $("#add-block").disabled = false;
}

function renderOverview() {
  const nodes = flatten();
  const stats = state.agenda?.stats;
  $("#goal-count").textContent = state.roots.length;
  $("#active-count").textContent = nodes.filter((node) => node.status === "in_progress").length;
  $("#complete-count").textContent = stats?.completed_this_week ?? 0;
  $("#streak-count").textContent = stats?.streak_days ?? 0;
}

function localToday() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

function relativeDue(dueDate) {
  if (!dueDate) return "";
  const [year, month, day] = dueDate.split("-").map(Number);
  const due = new Date(year, month - 1, day);
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const days = Math.round((due - today) / 86400000);
  if (days === 0) return "today";
  if (days === 1) return "tomorrow";
  if (days === -1) return "yesterday";
  return days < 0 ? `${-days}d late` : `in ${days}d`;
}

async function loadAgenda() {
  const params = new URLSearchParams({
    today: localToday(),
    tz_offset: String(new Date().getTimezoneOffset()),
    aggregation: state.aggregation,
  });
  try {
    state.agenda = await request(`/agenda?${params}`);
  } catch {
    state.agenda = null;
  }
}

function renderFocus() {
  const agenda = state.agenda;
  for (const group of FOCUS_GROUPS) {
    const items = agenda?.[group] || [];
    const count = $(`#focus-count-${group}`);
    count.textContent = items.length;
    count.toggleAttribute("data-zero", items.length === 0);
    $(`#focus-${group}`).innerHTML = items.length
      ? items.slice(0, 12).map((item) => {
        const where = item.id === item.project_id
          ? "Project"
          : [item.project_title, item.path].filter(Boolean).join(" / ");
        const due = item.due_date ? relativeDue(item.due_date) : `${Math.round(item.progress)}%`;
        return `<li><button type="button" class="focus-item" data-project-id="${escapeHtml(item.project_id)}" data-node-id="${escapeHtml(item.id)}" title="${escapeHtml(`${where} / ${item.title}`)}"><span class="focus-item-title">${escapeHtml(item.title)}</span><span class="focus-item-meta"><span>${escapeHtml(where)}</span><span class="focus-item-due">${escapeHtml(due)}</span></span></button></li>`;
      }).join("")
      : `<li class="focus-empty">${group === "overdue" ? "Nothing overdue. Nice." : "Nothing here."}</li>`;
  }
}

function setFocusCollapsed(collapsed) {
  $("#focus-panel").classList.toggle("collapsed", collapsed);
  $("#focus-toggle").textContent = collapsed ? "Show" : "Hide";
  $("#focus-toggle").setAttribute("aria-expanded", String(!collapsed));
  localStorage.setItem(FOCUS_COLLAPSED_KEY, collapsed ? "1" : "0");
}

function openNode(projectId, nodeId) {
  if (projectId && projectId !== state.projectId) selectProject(projectId, nodeId);
  else selectNode(nodeId);
  window.requestAnimationFrame(() => {
    centerSelectedNode();
    $("#project-map-container").scrollIntoView({ behavior: "smooth", block: "center" });
  });
}

function layoutBounds() {
  if (!state.layout?.positions.size) return { width: 900, height: 600 };
  return { width: state.layout.width, height: state.layout.height };
}

function svgSize() {
  const rect = svg.getBoundingClientRect();
  return { width: Math.max(rect.width, 320), height: Math.max(rect.height, 320) };
}

function applyWorldTransform() {
  world.setAttribute("transform", `translate(${state.panX} ${state.panY}) scale(${state.zoom})`);
  $("#zoom-level").textContent = `${Math.round(state.zoom * 100)}%`;
}

function fitMap({ fitEntireTree = true } = {}) {
  const bounds = layoutBounds();
  const size = svgSize();
  const usableWidth = Math.max(100, size.width - 80);
  const usableHeight = Math.max(100, size.height - 80);
  const isMobile = window.matchMedia("(max-width: 760px)").matches;
  const fittedZoom = Math.min(1.3, usableWidth / bounds.width, usableHeight / bounds.height);
  state.zoom = fitEntireTree ? fittedZoom : Math.max(isMobile ? 0.72 : 0.65, fittedZoom);
  const rootPoint = state.layout?.positions.get(currentProject()?.id) || { x: MAP_MARGIN };
  state.panX = bounds.width * state.zoom <= size.width - 24
    ? (size.width - bounds.width * state.zoom) / 2
    : size.width / 2 - (rootPoint.x + NODE_WIDTH / 2) * state.zoom;
  state.panY = fitEntireTree || bounds.height * state.zoom <= size.height - 24
    ? (size.height - bounds.height * state.zoom) / 2
    : 20 - MAP_MARGIN * state.zoom;
  applyWorldTransform();
}

function buildEdges(root) {
  const paths = [];
  const pending = [root];
  while (pending.length) {
    const node = pending.pop();
    const source = state.layout.positions.get(node.id);
    for (const child of getVisibleChildren(node)) {
      const target = state.layout.positions.get(child.id);
      if (!source || !target) continue;
      const startX = source.x + NODE_WIDTH / 2;
      const endX = target.x + NODE_WIDTH / 2;
      const startY = source.y + NODE_HEIGHT;
      const endY = target.y;
      const bendY = startY + (endY - startY) / 2;
      const branch = branchFor(child);
      paths.push(`<path class="containment-edge branch-${branch}" d="M ${startX} ${startY} V ${bendY} H ${endX} V ${endY}" aria-hidden="true"></path>`);
      pending.push(child);
    }
  }
  return paths.join("");
}

function renderMapNode(node) {
  const point = state.layout.positions.get(node.id);
  const branch = branchFor(node);
  const isRoot = node.id === state.projectId;
  const children = node.children || [];
  const hasVisibleChildren = getVisibleChildren(node).length > 0;
  const collapsed = state.collapsed.has(node.id) && !state.query;
  const matched = nodeMatches(node);
  const dimmed = state.query && !nodeOrDescendantMatches(node) ? " dimmed" : "";
  const selected = node.id === state.selectedId ? " selected" : "";
  const statusText = statusNames[node.status] || node.status;
  const progress = Math.max(0, Math.min(100, Number(node.progress) || 0));
  const title = svgTitle(node.title);
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  const overdue = Boolean(node.due_date && node.due_date < today
    && !["completed", "cancelled"].includes(node.status));
  const dueText = node.due_date ? `${overdue ? "OVERDUE" : "DUE"} · ${node.due_date}` : "";
  return `<g class="map-node branch-${branch}${isRoot ? " project-root" : ""}${overdue ? " overdue" : ""}${selected}${dimmed}${matched && state.query ? " search-match" : ""}" data-node-id="${node.id}" transform="translate(${point.x} ${point.y})" tabindex="0" role="button" aria-label="${escapeHtml(`${node.title}, ${statusText}, ${Math.round(progress)} percent complete${node.due_date ? `, due ${node.due_date}` : ""}`)}">
    <rect class="map-card" width="${NODE_WIDTH}" height="${NODE_HEIGHT}" rx="11"></rect>
    <rect class="branch-accent" width="5" height="${NODE_HEIGHT}" rx="2"></rect>
    <text class="map-node-kind" x="18" y="23">${escapeHtml(isRoot ? "PROJECT ROOT" : node.node_type.toUpperCase())}</text>
    <text class="map-node-title" x="18" y="49">${title}</text>
    ${!isRoot ? `<g class="map-action map-check${node.status === "completed" ? " done" : ""}" data-action="complete" data-node-id="${node.id}" tabindex="0" role="button" aria-pressed="${node.status === "completed"}" aria-label="${node.status === "completed" ? "Reopen" : "Mark complete"} ${escapeHtml(node.title)}"><circle cx="26" cy="84" r="9"></circle><text x="26" y="88">✓</text></g>` : ""}
    <text class="map-node-status status-${node.status}" x="${isRoot ? 18 : 42}" y="88">${escapeHtml(statusText.toUpperCase())}</text>
    <text class="map-progress-value" x="${NODE_WIDTH - 17}" y="88" text-anchor="end">${Math.round(progress)}%</text>
    ${dueText ? `<text class="map-node-due${overdue ? " due-overdue" : ""}" x="18" y="108">${escapeHtml(dueText)}</text>` : ""}
    <rect class="map-progress-track" x="18" y="121" width="${NODE_WIDTH - 36}" height="5" rx="3"></rect>
    <rect class="map-progress-fill" x="18" y="121" width="${(NODE_WIDTH - 36) * progress / 100}" height="5" rx="3"></rect>
    ${children.length ? `<g class="map-action map-toggle" data-action="toggle" data-node-id="${node.id}" tabindex="0" role="button" aria-label="${collapsed ? "Expand" : "Collapse"} ${escapeHtml(node.title)}"><circle cx="${NODE_WIDTH - 18}" cy="18" r="22"></circle><text x="${NODE_WIDTH - 18}" y="23">${collapsed ? "+" : "−"}</text></g>` : ""}
    ${!isRoot ? `<g class="map-action map-add" data-action="add-child" data-node-id="${node.id}" tabindex="0" role="button" aria-label="Add child to ${escapeHtml(node.title)}"><circle cx="${NODE_WIDTH - 18}" cy="${NODE_HEIGHT - 17}" r="12"></circle><text x="${NODE_WIDTH - 18}" y="${NODE_HEIGHT - 13}">+</text></g>` : ""}
    <title>${escapeHtml(node.title)} — ${escapeHtml(statusText)} — ${Math.round(progress)}% complete${hasVisibleChildren ? ` — ${children.length} child blocks` : ""}</title>
  </g>`;
}

function renderMap() {
  const project = currentProject();
  const empty = !project;
  $("#map-empty").classList.toggle("hidden", !empty);
  $("#search-empty").classList.toggle("hidden", empty || !state.query || currentProjectNodes().some(nodeMatches));
  svg.classList.toggle("hidden", empty);
  if (empty) {
    world.innerHTML = "";
    state.layout = null;
    return;
  }
  state.layout = computeLayout(project);
  const positions = [...state.layout.positions.values()].sort((a, b) => a.y - b.y || a.x - b.x);
  const previousPositions = new Map(
    [...world.querySelectorAll(".map-node")].map((node) => [node.dataset.nodeId, node.getAttribute("transform")]),
  );
  const size = svgSize();
  state.viewportSize = size;
  svg.setAttribute("viewBox", `0 0 ${size.width} ${size.height}`);
  $("#map-title").textContent = `${project.title} progress map; ${currentProjectNodes().length} nodes`;
  world.classList.add("layout-animating");
  world.innerHTML = `${buildEdges(project)}${positions.map(({ node }) => renderMapNode(node)).join("")}`;
  for (const nodeElement of world.querySelectorAll(".map-node")) {
    const previous = previousPositions.get(nodeElement.dataset.nodeId)?.match(/translate\(([-\d.]+)\s+([-\d.]+)\)/);
    const next = nodeElement.getAttribute("transform")?.match(/translate\(([-\d.]+)\s+([-\d.]+)\)/);
    if (!previous || !next || (previous[1] === next[1] && previous[2] === next[2])) continue;
    const animation = document.createElementNS("http://www.w3.org/2000/svg", "animateTransform");
    animation.setAttribute("attributeName", "transform");
    animation.setAttribute("type", "translate");
    animation.setAttribute("from", `${previous[1]} ${previous[2]}`);
    animation.setAttribute("to", `${next[1]} ${next[2]}`);
    animation.setAttribute("dur", "220ms");
    animation.setAttribute("fill", "freeze");
    nodeElement.appendChild(animation);
    window.setTimeout(() => animation.remove(), 260);
  }
  window.setTimeout(() => world.classList.remove("layout-animating"), 280);
  if (state.fitPending) {
    fitMap({ fitEntireTree: false });
    state.fitPending = false;
  } else {
    applyWorldTransform();
  }
  const resultCount = currentProjectNodes().filter(nodeMatches).length;
  $("#map-result-count").textContent = state.query
    ? `${resultCount} matching ${resultCount === 1 ? "block" : "blocks"}`
    : `${currentProjectNodes().length - 1} progress blocks`;
}

function render() {
  renderProjects();
  renderOverview();
  renderFocus();
  renderInsights();
  if (state.view === "checklist") renderChecklist();
  else renderMap();
  $("#center-selected").disabled = !state.selectedId;
  const aggregationButton = $("#aggregation-toggle");
  aggregationButton.innerHTML = `${state.aggregation === "equal" ? "Equal weight" : "Priority weighted"} <span>⌄</span>`;
  aggregationButton.setAttribute("aria-pressed", String(state.aggregation === "weighted"));
  $("#undo-map").disabled = state.undoStack.length === 0;
}

function renderPlaceholder(message = "Select a block to see its details, progress, and history.") {
  panel.innerHTML = `<div class="detail-placeholder"><span class="placeholder-star">✳</span><h3>Your project, in focus.</h3><p>${escapeHtml(message)}</p></div>`;
}

async function refresh() {
  try {
    const [roots] = await Promise.all([
      request(`/nodes?aggregation=${state.aggregation}`),
      loadAgenda(),
      loadInsights(),
    ]);
    state.roots = roots;
    if (!Array.isArray(state.roots)) throw new Error("The project list returned an invalid hierarchy.");
    const hierarchyIndexes = new Map();
    const nodesById = new Map();
    const branchById = new Map();
    for (const root of state.roots) {
      const hierarchy = indexHierarchy(root);
      const directBranches = new Map((root.children || []).map((child, index) => [
        child.id,
        index % branchPalette.length,
      ]));
      for (const node of hierarchy.nodes) {
        if (nodesById.has(node.id)) {
          throw new Error(`The project list contains a duplicate node ID "${node.id}".`);
        }
        nodesById.set(node.id, node);
        const parentId = hierarchy.parentById.get(node.id);
        const branch = parentId === root.id ? directBranches.get(node.id) : branchById.get(parentId);
        branchById.set(node.id, Math.max(0, branch ?? 0) % branchPalette.length);
      }
      hierarchyIndexes.set(root.id, hierarchy);
    }
    state.hierarchyIndexes = hierarchyIndexes;
    state.nodesById = nodesById;
    state.branchById = branchById;
    state.layoutCache.clear();
    if (!state.roots.some((node) => node.id === state.projectId)) {
      state.projectId = state.roots[0]?.id || null;
      localStorage.setItem(PROJECT_PREFERENCE_KEY, state.projectId || "");
      state.fitPending = true;
    }
    if (!currentProjectNodes().some((node) => node.id === state.selectedId)) {
      state.selectedId = state.projectId;
    }
    render();
    if (state.selectedId) await showDetails(state.selectedId);
    else renderPlaceholder("Create a project to begin.");
  } catch (error) {
    world.innerHTML = "";
    $("#map-empty").classList.remove("hidden");
    svg.classList.add("hidden");
    $("#map-empty").innerHTML = `<h3>Could not load projects</h3><p>${escapeHtml(error.message)}</p><button id="retry-load" class="button button-quiet">Try again</button>`;
    $("#retry-load").addEventListener("click", refresh);
  }
}

function selectNode(id, { immediate = false } = {}) {
  if (!id) return;
  state.selectedId = id;
  $("#center-selected").disabled = false;
  world.querySelectorAll(".map-node.selected").forEach((node) => node.classList.remove("selected"));
  world.querySelector(`.map-node[data-node-id="${CSS.escape(id)}"]`)?.classList.add("selected");
  for (const row of document.querySelectorAll("#checklist .check-row.current")) row.classList.remove("current");
  document.querySelector(`#checklist .check-row[data-node-id="${CSS.escape(id)}"]`)?.classList.add("current");
  // Debounce detail loading so rapid keyboard navigation stays smooth.
  clearTimeout(detailsTimer);
  if (immediate) showDetails(id);
  else detailsTimer = setTimeout(() => showDetails(id), DETAILS_DEBOUNCE_MS);
}

function ensureNodeVisible(id) {
  const point = state.layout?.positions.get(id);
  if (!point) return;
  const size = svgSize();
  const left = state.panX + point.x * state.zoom;
  const top = state.panY + point.y * state.zoom;
  const right = left + NODE_WIDTH * state.zoom;
  const bottom = top + NODE_HEIGHT * state.zoom;
  const pad = 24;
  if (left >= pad && top >= pad && right <= size.width - pad && bottom <= size.height - pad) return;
  state.panX = size.width / 2 - (point.x + NODE_WIDTH / 2) * state.zoom;
  state.panY = size.height / 2 - (point.y + NODE_HEIGHT / 2) * state.zoom;
  applyWorldTransform();
}

function centerSelectedNode() {
  if (!state.selectedId) return;
  if (state.query && !nodeMatches(findNode(state.selectedId))) {
    state.query = "";
    $("#map-search").value = "";
  }
  const hierarchy = state.hierarchyIndexes.get(state.projectId);
  let parentId = hierarchy?.parentById.get(state.selectedId);
  let changed = false;
  while (parentId) {
    if (state.collapsed.delete(parentId)) changed = true;
    parentId = hierarchy.parentById.get(parentId);
  }
  if (changed) renderMap();
  const point = state.layout?.positions.get(state.selectedId);
  if (!point) return;
  const size = svgSize();
  state.panX = size.width / 2 - (point.x + NODE_WIDTH / 2) * state.zoom;
  state.panY = size.height / 2 - (point.y + NODE_HEIGHT / 2) * state.zoom;
  applyWorldTransform();
}

function prettyEvent(event) {
  const labels = {
    "node.created": "Created this block",
    "node.updated": "Updated block details",
    "node.moved": "Moved to another branch",
    "node.reordered": "Reordered this block",
    "status.changed": `Status changed${event.to_value ? ` to ${statusNames[event.to_value] || event.to_value}` : ""}`,
    "progress.updated": "Progress updated",
    "deadline.changed": "Deadline changed",
    "map.position.changed": "Moved on the progress map",
    "map.layout.reset": "Reset automatic layout",
    "dependency.added": "Added a separate dependency",
    "dependency.removed": "Removed a separate dependency",
    "node.deleted": "Deleted this block",
  };
  return labels[event.event_type] || event.event_type.replaceAll(".", " ");
}

async function showDetails(id) {
  const token = ++detailsRequest;
  try {
    const [node, history, insights] = await Promise.all([
      request(`/nodes/${id}?aggregation=${state.aggregation}`),
      request(`/nodes/${id}/history`),
      request(`/nodes/${id}/insights?${todayParams()}`).catch(() => null),
    ]);
    if (token !== detailsRequest) return; // a newer selection superseded this one
    const children = findNode(id)?.children || [];
    const siblings = node.parent_id ? (findNode(node.parent_id)?.children || []) : state.roots;
    const siblingIndex = siblings.findIndex((item) => item.id === node.id);
    const dependencies = node.dependencies || [];
    const root = node.id === state.projectId;
    const description = node.description
      ? `<p class="detail-description">${escapeHtml(node.description)}</p>`
      : '<p class="detail-description detail-description-empty">No description yet. Add one with Edit details.</p>';
    panel.innerHTML = `<div class="detail-header"><div><p class="detail-type">${escapeHtml(root ? "PROJECT ROOT" : node.node_type)} · PRIORITY ${node.priority}</p><h3 class="detail-title">${escapeHtml(node.title)}</h3></div><div class="detail-actions"><button class="icon-button" id="edit-node" title="Edit block" aria-label="Edit details">✎</button></div></div>
      ${description}
      <div class="quick-actions">${node.status === "completed"
        ? '<button id="quick-complete" class="button button-quiet" title="Reopen (C)">↺ Reopen</button>'
        : '<button id="quick-complete" class="button button-complete" title="Mark complete (C)">✓ Mark complete</button>'}${node.status !== "in_progress" && node.status !== "completed" ? '<button id="quick-start" class="button button-quiet">▶ Start</button>' : ""}<button id="ai-breakdown" class="button button-ai" type="button">✦ Break down</button></div>
      ${node.notes ? `<div class="detail-notes"><span class="detail-field-label">NOTES</span><p>${escapeHtml(node.notes)}</p></div>` : ""}
      <div class="detail-progress"><div class="detail-progress-top"><span>Progress</span><span>${Math.round(node.progress)}%</span></div><progress class="detail-progress-bar" value="${Math.round(node.progress)}" max="100" aria-label="Node progress"></progress><label class="progress-edit"><input id="progress-slider" type="range" min="0" max="100" step="1" value="${node.progress_override ?? node.progress}" aria-label="Set manual progress"><span id="progress-value">${node.progress_override === null ? "Auto from children" : `${Math.round(node.progress_override)}% manual`}</span></label><div class="progress-chips" role="group" aria-label="Set progress">${[0, 25, 50, 75, 100].map((value) => `<button type="button" class="progress-chip" data-progress="${value}" aria-pressed="${node.progress_override !== null && Math.round(node.progress_override) === value}">${value}%</button>`).join("")}</div><button class="small-action" id="clear-progress" ${node.progress_override === null ? "disabled" : ""}>Use child progress</button></div>
      <div class="detail-field-label">STATUS</div><div class="status-pills" role="group" aria-label="Status">${Object.entries(statusNames).map(([value, name]) => `<button type="button" class="status-choice pill-${value}" data-status="${value}" aria-pressed="${node.status === value}">${name}</button>`).join("")}</div><div class="detail-grid"><div><div class="detail-field-label">START</div><div class="detail-field-value">${node.start_date ? escapeHtml(node.start_date) : "Not set"}</div></div><div><div class="detail-field-label">DEADLINE</div><div class="detail-field-value">${node.due_date ? escapeHtml(node.due_date) : "Not set"}</div></div><div><div class="detail-field-label">TAGS</div><div class="tag-list">${node.tags.length ? node.tags.map((tag) => `<span class="tag">${escapeHtml(tag)}</span>`).join("") : '<span class="detail-field-value">None</span>'}</div></div></div>
      ${insightsSection(insights)}
      <section class="detail-section"><div class="detail-section-heading"><h4>PROGRESS BLOCKS · ${children.length}</h4><button id="detail-add-child" class="small-action">＋ Child</button></div>${children.length ? children.map((child) => `<button class="child-link" data-child-id="${child.id}"><span class="child-link-title">${escapeHtml(child.title)}</span><span class="child-link-meta">${Math.round(child.progress)}% · ${statusNames[child.status]}</span></button>`).join("") : '<div class="detail-field-value">No child blocks yet</div>'}</section>
      <section class="detail-section"><div class="detail-section-heading"><h4>SEPARATE DEPENDENCIES</h4><button id="add-dependency" class="small-action">＋ Link</button></div>${dependencies.length ? dependencies.map((dependency) => {const other = findNode(dependency.source_id === id ? dependency.target_id : dependency.source_id);const relation = dependency.kind === "related" ? "Related to" : dependency.kind === "depends_on" ? (dependency.source_id === id ? "Depends on" : "Required by") : (dependency.source_id === id ? "Blocks" : "Blocked by");return `<div class="dependency-item"><span>${relation} · ${escapeHtml(other?.title || "Other block")}</span><button class="danger-button unlink-dependency" data-source="${dependency.source_id}" data-target="${dependency.target_id}" data-kind="${dependency.kind}" aria-label="Remove dependency">×</button></div>`}).join("") : '<div class="detail-field-value">None. Map lines are containment only.</div>'}</section>
      <section class="detail-section"><div class="detail-section-heading"><h4>ACTIVITY · ${history.length}</h4></div><div class="history-list">${history.slice(0, 6).map((event) => `<div class="history-item"><div class="history-name">${escapeHtml(prettyEvent(event))}</div><div class="history-time">${new Date(event.created_at).toLocaleString()}</div></div>`).join("") || '<div class="detail-field-value">No activity yet</div>'}</div></section>
      <div class="detail-footer"><span>Created ${new Date(node.created_at).toLocaleDateString()}<br>Updated ${new Date(node.updated_at).toLocaleDateString()}</span><div class="reorder-controls"><button id="move-up" class="small-action" ${root || siblingIndex <= 0 ? "disabled" : ""} aria-label="Move block earlier">↑</button><button id="move-down" class="small-action" ${root || siblingIndex >= siblings.length - 1 ? "disabled" : ""} aria-label="Move block later">↓</button></div><button id="delete-node" class="danger-button">${root ? "Delete project" : "Delete block"}</button></div>
      <div class="detail-add-actions"><button id="add-child" class="button button-quiet">＋ Child</button><button id="add-sibling" class="button button-quiet" ${root ? "disabled" : ""}>＋ Sibling</button><button id="add-branch" class="button button-quiet">＋ Branch</button></div>`;

    $("#edit-node").addEventListener("click", () => openNodeDialog({ mode: "edit", node }));
    $("#quick-complete").addEventListener("click", () => toggleComplete(id));
    $("#quick-start")?.addEventListener("click", () => updateNode({ status: "in_progress" }, id));
    $("#add-child").addEventListener("click", () => openNodeDialog({ mode: "block", anchorId: id, placement: "child" }));
    $("#detail-add-child").addEventListener("click", () => openNodeDialog({ mode: "block", anchorId: id, placement: "child" }));
    $("#add-sibling").addEventListener("click", () => {
      if (!root) openNodeDialog({ mode: "block", anchorId: id, placement: "sibling" });
    });
    $("#add-branch").addEventListener("click", () => openNodeDialog({ mode: "block", anchorId: id, placement: "branch" }));
    panel.querySelectorAll(".status-choice").forEach((button) => button.addEventListener("click", () => {
      const status = button.dataset.status;
      if (status === node.status) return;
      if (status === "completed") markStatus([id], "completed");
      else setStatuses([{ id, status }], { message: `"${node.title}" → ${statusNames[status]}` });
    }));
    panel.querySelectorAll(".progress-chip").forEach((button) => button.addEventListener("click", () => {
      updateNode({ progress_override: Number(button.dataset.progress) }, id);
    }));
    $("#progress-slider").addEventListener("input", (event) => {
      $("#progress-value").textContent = `${event.target.value}% manual`;
    });
    $("#progress-slider").addEventListener("change", (event) => updateNode({ progress_override: Number(event.target.value) }));
    $("#clear-progress").addEventListener("click", () => updateNode({ progress_override: null }));
    $("#move-up").addEventListener("click", () => updateNode({ position: siblingIndex - 1 }));
    $("#move-down").addEventListener("click", () => updateNode({ position: siblingIndex + 1 }));
    $("#delete-node").addEventListener("click", async () => {
      const message = root
        ? `Delete project "${node.title}" and every block in it? Activity history is retained.`
        : `Delete "${node.title}" and all child blocks? Activity history is retained.`;
      if (!confirm(message)) return;
      try {
        await request(`/nodes/${id}`, { method: "DELETE" });
        const trash = await request("/trash").catch(() => []);
        const entry = trash.find((item) => item.node_id === id);
        if (entry) recordUndo({ kind: "restore", eventId: entry.event_id, id, wasProject: root });
        if (root) {
          state.projectId = state.roots.find((item) => item.id !== id)?.id || null;
          localStorage.setItem(PROJECT_PREFERENCE_KEY, state.projectId || "");
          state.selectedId = state.projectId;
        } else {
          state.selectedId = state.projectId;
        }
        state.fitPending = true;
        await refresh();
        toast(root ? "Project deleted — Ctrl+Z to undo" : "Block deleted — Ctrl+Z to undo");
      } catch (error) {
        toast(error.message);
      }
    });
    $("#add-dependency").addEventListener("click", () => openDependencyDialog(node));
    panel.querySelectorAll(".unlink-dependency").forEach((button) => button.addEventListener("click", async () => {
      try {
        await request(`/nodes/${button.dataset.source}/dependencies/${button.dataset.target}?kind=${button.dataset.kind}`, { method: "DELETE" });
        await refresh();
        toast("Dependency removed");
      } catch (error) {
        toast(error.message);
      }
    }));
    panel.querySelectorAll(".child-link").forEach((button) => button.addEventListener("click", () => selectNode(button.dataset.childId)));
    panel.querySelectorAll(".similar-link").forEach((button) => button.addEventListener("click", () => openNode(button.dataset.projectId, button.dataset.nodeId)));
    $("#ai-breakdown").addEventListener("click", () => openBreakdown(id));
    applyAiStatus();
  } catch (error) {
    toast(error.message);
  }
}

function recordUndo(action) {
  state.undoStack.push(action);
  $("#undo-map").disabled = false;
}

async function updateNode(changes, nodeId = state.selectedId, undoable = true) {
  const original = findNode(nodeId);
  if (!original) return;
  const previous = {};
  for (const key of Object.keys(changes)) previous[key] = original[key];
  try {
    await request(`/nodes/${nodeId}`, { method: "PATCH", body: JSON.stringify(changes) });
    if (undoable && Object.keys(previous).some((key) => previous[key] !== changes[key])) {
      recordUndo({ kind: "patch", id: nodeId, changes: previous });
    }
    if ("parent_id" in changes || "position" in changes || changes.canvas_x === null || changes.canvas_y === null) {
      state.fitPending = true;
    }
    await refresh();
    toast("Changes saved");
  } catch (error) {
    toast(error.message);
  }
}

function openNodeDialog({ mode = "block", node = null, anchorId = state.selectedId, placement = "child", draft = null } = {}) {
  const form = $("#node-form");
  form.reset();
  clearTimeout(suggestTimer);
  suggestRequest += 1;
  $("#dialog-suggestions").innerHTML = "";
  node = node || draft;
  form.elements.id.value = node?.id || "";
  form.elements.title.value = node?.title || "";
  form.elements.description.value = node?.description || "";
  form.elements.node_type.value = node?.node_type || (mode === "project" ? "project" : placement === "branch" ? "branch" : "progress");
  form.elements.priority.value = String(node?.priority || 3);
  form.elements.start_date.value = node?.start_date || "";
  form.elements.due_date.value = node?.due_date || "";
  form.elements.tags.value = (node?.tags || []).join(", ");
  form.elements.notes.value = node?.notes || "";
  form.elements.placement.value = placement;
  form.dataset.mode = mode;
  form.dataset.anchorId = anchorId || "";
  form.dataset.status = draft?.status && draft.status !== "not_started" ? draft.status : "";
  const isEditing = mode === "edit";
  $("#placement-field").classList.toggle("hidden", mode !== "block");
  const siblingOption = form.elements.placement.querySelector('option[value="sibling"]');
  siblingOption.disabled = !anchorId || anchorId === state.projectId;
  if (siblingOption.disabled && form.elements.placement.value === "sibling") form.elements.placement.value = "child";
  $("#dialog-eyebrow").textContent = isEditing ? "EDIT BLOCK" : mode === "project" ? "NEW PROJECT" : "ADD PROGRESS BLOCK";
  $("#dialog-title").textContent = isEditing ? "Update this block" : mode === "project" ? "What project are you working toward?" : "Add to your progress map";
  form.querySelector('button[type="submit"]').textContent = isEditing ? "Save changes" : "Create block";
  nodeDialog.showModal();
  form.elements.title.focus();
  if (draft) scheduleSuggestions();
}

async function submitNode(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const values = new FormData(form);
  const mode = form.dataset.mode;
  const title = String(values.get("title") || "").trim();
  const body = {
    title,
    description: values.get("description"),
    node_type: values.get("node_type"),
    priority: Number(values.get("priority")),
    start_date: values.get("start_date") || null,
    due_date: values.get("due_date") || null,
    tags: String(values.get("tags") || "").split(",").map((tag) => tag.trim()).filter(Boolean),
    notes: values.get("notes") || "",
  };
  try {
    if (mode === "edit") {
      const node = findNode(values.get("id"));
      const previous = node
        ? Object.fromEntries(Object.keys(body).map((key) => [key, node[key]]))
        : null;
      await request(`/nodes/${values.get("id")}`, { method: "PATCH", body: JSON.stringify(body) });
      if (previous) recordUndo({ kind: "patch", id: values.get("id"), changes: previous });
      state.selectedId = values.get("id");
    } else {
      let parentId = null;
      let position = null;
      const anchor = findNode(form.dataset.anchorId);
      if (mode === "block" && anchor) {
        const placement = values.get("placement");
        if (placement === "sibling") {
          parentId = anchor.parent_id;
          position = anchor.position + 1;
        } else if (placement === "branch") {
          parentId = anchor.id;
        } else {
          parentId = anchor.id;
        }
      }
      const status = form.dataset.status ? { status: form.dataset.status } : {};
      const created = await request("/nodes", {
        method: "POST",
        body: JSON.stringify({ ...body, ...status, parent_id: parentId, position }),
      });
      recordUndo({ kind: "delete", id: created.id });
      state.fitPending = true;
      if (mode === "project") {
        state.projectId = created.id;
        localStorage.setItem(PROJECT_PREFERENCE_KEY, created.id);
        state.fitPending = true;
      }
      state.selectedId = created.id;
    }
    nodeDialog.close();
    await refresh();
    toast(mode === "edit" ? "Block updated" : mode === "project" ? "Project created" : "Progress block added");
  } catch (error) {
    toast(error.message);
  }
}

async function undoLatest() {
  const action = state.undoStack[state.undoStack.length - 1];
  if (!action) return;
  try {
    if (action.kind === "delete") {
      const node = findNode(action.id);
      if (!node) {
        state.undoStack.pop();
        render();
        toast("That block no longer exists");
        return;
      }
      if (node.children?.length && !confirm(`Undo creation and delete "${node.title}" with its child blocks?`)) return;
      await request(`/nodes/${action.id}`, { method: "DELETE" });
      if (action.id === state.projectId) {
        state.projectId = null;
        state.selectedId = null;
      } else {
        state.selectedId = state.projectId;
      }
    } else if (action.kind === "bulk-status") {
      const changes = action.changes.filter((item) => findNode(item.id));
      if (changes.length) {
        await request("/bulk/status", { method: "POST", body: JSON.stringify({ changes }) });
      }
    } else if (action.kind === "delete-many") {
      const existing = action.ids.filter((id) => findNode(id));
      const withChildren = existing.filter((id) => findNode(id).children?.length);
      if (withChildren.length && !confirm(`Undo and delete ${existing.length} added blocks, including their child blocks?`)) return;
      for (const id of existing) await request(`/nodes/${id}`, { method: "DELETE" });
      if (existing.includes(state.selectedId)) state.selectedId = state.projectId;
    } else if (action.kind === "restore") {
      const restored = await request(`/trash/${action.eventId}/restore`, { method: "POST" });
      state.projectId = restored.project_id;
      localStorage.setItem(PROJECT_PREFERENCE_KEY, state.projectId);
      state.selectedId = restored.id;
    } else {
      await request(`/nodes/${action.id}`, { method: "PATCH", body: JSON.stringify(action.changes) });
      state.selectedId = action.id;
    }
    state.undoStack.pop();
    state.fitPending = true;
    await refresh();
    toast(action.kind === "restore" ? "Restored" : "Last change undone");
  } catch (error) {
    toast(error.message);
  }
}

function openDependencyDialog(node) {
  const select = $("#dependency-form").elements.target_id;
  const choices = currentProjectNodes().filter((item) => item.id !== node.id);
  if (!choices.length) return toast("Add another block before creating a dependency");
  select.innerHTML = choices.map((item) => `<option value="${item.id}">${escapeHtml(nodePath(item))}</option>`).join("");
  $("#dependency-form").dataset.nodeId = node.id;
  $("#dependency-form").elements.kind.value = "depends_on";
  $("#dependency-dialog").showModal();
}

async function submitDependency(event) {
  event.preventDefault();
  const form = event.currentTarget;
  try {
    await request(`/nodes/${form.dataset.nodeId}/dependencies`, {
      method: "POST",
      body: JSON.stringify({ target_id: form.elements.target_id.value, kind: form.elements.kind.value }),
    });
    $("#dependency-dialog").close();
    await refresh();
    toast("Dependency added (not drawn as a containment edge)");
  } catch (error) {
    toast(error.message);
  }
}

function toast(message) {
  const element = $("#toast");
  element.textContent = message;
  element.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => element.classList.remove("show"), 2800);
}

function handleMapClick(event) {
  const action = event.target.closest("[data-action]");
  if (action) {
    const id = action.dataset.nodeId;
    if (action.dataset.action === "toggle") {
      state.collapsed.has(id) ? state.collapsed.delete(id) : state.collapsed.add(id);
      renderMap();
    } else if (action.dataset.action === "add-child") {
      openNodeDialog({ mode: "block", anchorId: id, placement: "child" });
    } else if (action.dataset.action === "complete") {
      toggleComplete(id);
    }
    return;
  }
  const node = event.target.closest(".map-node");
  if (node) selectNode(node.dataset.nodeId);
}

function screenPoint(event) {
  const point = svg.createSVGPoint();
  point.x = event.clientX;
  point.y = event.clientY;
  return point.matrixTransform(svg.getScreenCTM().inverse());
}

function handlePointerDown(event) {
  if (event.button !== 0 || event.target.closest("[data-action]")) return;
  const nodeElement = event.target.closest(".map-node");
  if (nodeElement) {
    const point = state.layout.positions.get(nodeElement.dataset.nodeId);
    if (nodeElement.dataset.nodeId === state.projectId) {
      state.gesture = {
        kind: "pan",
        startClientX: event.clientX,
        startClientY: event.clientY,
        panX: state.panX,
        panY: state.panY,
      };
      svg.classList.add("panning");
      svg.setPointerCapture(event.pointerId);
      return;
    }
    const cursor = screenPoint(event);
    state.gesture = {
      kind: "node",
      id: nodeElement.dataset.nodeId,
      element: nodeElement,
      startClientX: event.clientX,
      startClientY: event.clientY,
      offsetX: (cursor.x - state.panX) / state.zoom - point.x,
      offsetY: (cursor.y - state.panY) / state.zoom - point.y,
      x: point.x,
      y: point.y,
      moved: false,
    };
  } else {
    state.gesture = {
      kind: "pan",
      startClientX: event.clientX,
      startClientY: event.clientY,
      panX: state.panX,
      panY: state.panY,
    };
    svg.classList.add("panning");
  }
  const captureTarget = state.gesture.kind === "node" ? state.gesture.element : svg;
  captureTarget.setPointerCapture(event.pointerId);
}

function handlePointerMove(event) {
  if (!state.gesture) return;
  const gesture = state.gesture;
  if (gesture.kind === "pan") {
    state.panX = gesture.panX + event.clientX - gesture.startClientX;
    state.panY = gesture.panY + event.clientY - gesture.startClientY;
    applyWorldTransform();
    return;
  }
  const cursor = screenPoint(event);
  gesture.x = Math.max(0, (cursor.x - state.panX) / state.zoom - gesture.offsetX);
  gesture.y = Math.max(0, (cursor.y - state.panY) / state.zoom - gesture.offsetY);
  const moved = Math.hypot(event.clientX - gesture.startClientX, event.clientY - gesture.startClientY) > 4;
  if (moved && !gesture.moved) gesture.element.classList.add("dragging");
  gesture.moved = gesture.moved || moved;
  gesture.element.setAttribute("transform", `translate(${gesture.x} ${gesture.y})`);
}

async function handlePointerUp(event) {
  const gesture = state.gesture;
  if (!gesture) return;
  state.gesture = null;
  svg.classList.remove("panning");
  if (gesture.kind === "pan") return;
  if (!gesture.moved) return;
  const targetElement = document.elementFromPoint(event.clientX, event.clientY)?.closest(".map-node");
  const targetId = targetElement?.dataset.nodeId;
  gesture.element.classList.remove("dragging");
  try {
    if (targetId && targetId !== gesture.id) {
      const node = findNode(gesture.id);
      await request(`/nodes/${gesture.id}`, {
        method: "PATCH",
        body: JSON.stringify({ parent_id: targetId, canvas_x: null, canvas_y: null }),
      });
      recordUndo({
        kind: "patch",
        id: gesture.id,
        changes: { parent_id: node.parent_id, position: node.position, canvas_x: node.canvas_x, canvas_y: node.canvas_y },
      });
      state.selectedId = gesture.id;
      state.fitPending = true;
      await refresh();
      toast("Block moved into a new branch");
    } else {
      const node = findNode(gesture.id);
      const parent = node?.parent_id ? findNode(node.parent_id) : null;
      const siblings = parent?.children || [];
      const orderedSiblings = siblings.filter((sibling) => sibling.id !== gesture.id);
      const cursor = screenPoint(event);
      const worldX = (cursor.x - state.panX) / state.zoom;
      const position = orderedSiblings.filter((sibling) => {
        const siblingPoint = state.layout.positions.get(sibling.id);
        return siblingPoint && siblingPoint.x + NODE_WIDTH / 2 < worldX;
      }).length;
      const previousPosition = siblings.findIndex((sibling) => sibling.id === gesture.id);
      if (position === previousPosition) {
        renderMap();
      } else {
        await updateNode({ position }, gesture.id);
      }
    }
  } catch (error) {
    toast(error.message);
    await refresh();
  }
}

function zoomAt(newZoom, clientX, clientY) {
  const nextZoom = Math.max(0.02, Math.min(2, newZoom));
  const rect = svg.getBoundingClientRect();
  const cursorX = clientX === undefined ? rect.width / 2 : clientX - rect.left;
  const cursorY = clientY === undefined ? rect.height / 2 : clientY - rect.top;
  const ratio = nextZoom / state.zoom;
  state.panX = cursorX - (cursorX - state.panX) * ratio;
  state.panY = cursorY - (cursorY - state.panY) * ratio;
  state.zoom = nextZoom;
  applyWorldTransform();
}

function resetProjectLayout() {
  const project = currentProject();
  if (!project) return;
  request(`/nodes/${project.id}/reset-layout`, { method: "POST" })
    .then(async (result) => {
      state.fitPending = true;
      await refresh();
      toast(`Automatic layout restored for ${result.nodes_reset} blocks`);
    })
    .catch((error) => toast(error.message));
}

function selectProject(id, selectedId = null) {
  state.projectId = id || null;
  state.selectedId = selectedId || state.projectId;
  state.query = "";
  $("#map-search").value = "";
  state.collapsed.clear();
  state.fitPending = true;
  localStorage.setItem(PROJECT_PREFERENCE_KEY, state.projectId || "");
  render();
  if (state.selectedId) selectNode(state.selectedId, { immediate: true });
  else renderPlaceholder("Create a project to begin.");
}

function openDescendants(nodes) {
  const ids = new Set();
  for (const node of nodes) {
    for (const child of flatten(node.children || [])) {
      if (OPEN_STATUSES.has(child.status)) ids.add(child.id);
    }
  }
  return ids;
}

function askCascade(nodes) {
  const open = openDescendants(nodes);
  if (!open.size) return false;
  const what = nodes.length === 1 ? `"${nodes[0].title}" has` : "The selected blocks have";
  return confirm(`${what} ${open.size} open sub-block${open.size === 1 ? "" : "s"}.\n\nOK: complete ${open.size === 1 ? "it" : "them"} too\nCancel: complete only what you marked`);
}

async function setStatuses(changes, { cascade = false, message = null } = {}) {
  try {
    const result = await request("/bulk/status", {
      method: "POST",
      body: JSON.stringify({ changes, cascade }),
    });
    if (result.changed.length) {
      recordUndo({ kind: "bulk-status", changes: result.changed.map((item) => ({ id: item.id, status: item.previous_status })) });
    }
    await refresh();
    toast(message || `Updated ${result.changed.length} ${result.changed.length === 1 ? "block" : "blocks"}`);
    return result.changed;
  } catch (error) {
    toast(error.message);
    return [];
  }
}

async function markStatus(ids, status) {
  const nodes = ids.map(findNode).filter(Boolean);
  if (!nodes.length) return;
  const cascade = status === "completed" && askCascade(nodes);
  const single = nodes.length === 1 ? nodes[0] : null;
  const message = single
    ? status === "completed" ? `✓ "${single.title}" completed` : `"${single.title}" → ${statusNames[status]}`
    : null;
  await setStatuses(nodes.map((node) => ({ id: node.id, status })), { cascade, message });
}

async function toggleComplete(id = state.selectedId) {
  const node = findNode(id);
  if (!node) return;
  if (node.status === "completed") {
    await setStatuses([{ id, status: "in_progress" }], { message: `"${node.title}" reopened` });
  } else {
    await markStatus([id], "completed");
  }
}

$("#top-new-project").addEventListener("click", () => openNodeDialog({ mode: "project" }));
$("#new-project").addEventListener("click", () => openNodeDialog({ mode: "project" }));
$("#empty-new-project").addEventListener("click", () => openNodeDialog({ mode: "project" }));
$("#project-select").addEventListener("change", (event) => selectProject(event.target.value));
$("#add-block").addEventListener("click", () => openNodeDialog({ mode: "block", anchorId: state.selectedId || state.projectId }));
$("#expand-all").addEventListener("click", () => { state.collapsed.clear(); renderMap(); });
$("#collapse-all").addEventListener("click", () => {
  currentProjectNodes().filter((node) => node.children.length).forEach((node) => state.collapsed.add(node.id));
  renderMap();
});
$("#auto-layout").addEventListener("click", resetProjectLayout);
$("#undo-map").addEventListener("click", undoLatest);
$("#zoom-in").addEventListener("click", () => zoomAt(state.zoom * 1.2));
$("#zoom-out").addEventListener("click", () => zoomAt(state.zoom / 1.2));
$("#fit-map").addEventListener("click", fitMap);
$("#center-selected").addEventListener("click", centerSelectedNode);
$("#map-search").addEventListener("input", (event) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.query = event.target.value.trim();
    renderMap();
  }, SEARCH_DEBOUNCE_MS);
});
$("#map-search").addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    event.target.value = "";
    state.query = "";
    renderMap();
    event.target.blur();
  } else if (event.key === "Enter") {
    clearTimeout(searchTimer);
    state.query = event.target.value.trim();
    renderMap();
    const first = currentProjectNodes().find((node) => state.query && nodeMatches(node));
    if (first) { selectNode(first.id, { immediate: true }); ensureNodeVisible(first.id); }
  }
});
$("#aggregation-toggle").addEventListener("click", async () => {
  state.aggregation = state.aggregation === "equal" ? "weighted" : "equal";
  localStorage.setItem(AGGREGATION_PREFERENCE_KEY, state.aggregation);
  state.fitPending = true;
  await refresh();
});
$("#node-form").addEventListener("submit", submitNode);
$("#login-form").addEventListener("submit", submitLogin);
$("#logout").addEventListener("click", signOut);
$("#node-form").elements.placement.addEventListener("change", (event) => {
  const typeInput = $("#node-form").elements.node_type;
  if (event.target.value === "branch") typeInput.value = "branch";
  else if (typeInput.value.trim().toLowerCase() === "branch") typeInput.value = "progress";
});
$("#close-dialog").addEventListener("click", () => nodeDialog.close());
$("#cancel-dialog").addEventListener("click", () => nodeDialog.close());
$("#dependency-form").addEventListener("submit", submitDependency);
$("#close-dependency-dialog").addEventListener("click", () => $("#dependency-dialog").close());
$("#cancel-dependency-dialog").addEventListener("click", () => $("#dependency-dialog").close());
svg.addEventListener("click", handleMapClick);
svg.addEventListener("pointerdown", handlePointerDown);
svg.addEventListener("pointermove", handlePointerMove);
svg.addEventListener("pointerup", handlePointerUp);
svg.addEventListener("pointercancel", handlePointerUp);
svg.addEventListener("wheel", (event) => {
  event.preventDefault();
  zoomAt(state.zoom * (event.deltaY < 0 ? 1.08 : 0.92), event.clientX, event.clientY);
}, { passive: false });
svg.addEventListener("keydown", (event) => {
  const action = event.target.closest("[data-action]");
  if (action && (event.key === "Enter" || event.key === " ")) {
    event.preventDefault();
    action.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  } else if (event.target.closest(".map-node") && (event.key === "Enter" || event.key === " ")) {
    event.preventDefault();
    selectNode(event.target.closest(".map-node").dataset.nodeId);
  }
});
window.addEventListener("resize", () => {
  if (state.fitPending) renderMap();
  else {
    const size = svgSize();
    const previousSize = state.viewportSize || size;
    state.panX += (size.width - previousSize.width) / 2;
    state.panY += (size.height - previousSize.height) / 2;
    state.viewportSize = size;
    svg.setAttribute("viewBox", `0 0 ${size.width} ${size.height}`);
    applyWorldTransform();
  }
});
function isTyping(target) {
  return target instanceof Element
    && (target.matches("input, textarea, select, [contenteditable='true']") || Boolean(target.closest("dialog[open]")));
}

function navigateSelection(key) {
  const hierarchy = state.hierarchyIndexes.get(state.projectId);
  const current = findNode(state.selectedId);
  if (!hierarchy || !current) return;
  let targetId = null;
  if (key === "ArrowUp") {
    targetId = hierarchy.parentById.get(current.id);
  } else if (key === "ArrowDown") {
    if (state.collapsed.has(current.id)) {
      state.collapsed.delete(current.id);
      renderMap();
    }
    targetId = getVisibleChildren(current)[0]?.id;
  } else {
    const parentId = hierarchy.parentById.get(current.id);
    const siblings = parentId ? getVisibleChildren(findNode(parentId)) : [];
    const index = siblings.findIndex((item) => item.id === current.id);
    const next = siblings[index + (key === "ArrowRight" ? 1 : -1)];
    targetId = next?.id;
  }
  if (targetId) {
    selectNode(targetId);
    ensureNodeVisible(targetId);
    world.querySelector(`.map-node[data-node-id="${CSS.escape(targetId)}"]`)?.focus({ preventScroll: true });
  }
}

function switchProject(step) {
  if (state.roots.length < 2) return;
  const index = state.roots.findIndex((root) => root.id === state.projectId);
  const next = state.roots[(index + step + state.roots.length) % state.roots.length];
  selectProject(next.id);
}

document.addEventListener("keydown", (event) => {
  const key = event.key;
  const modifier = event.metaKey || event.ctrlKey;
  if (modifier && key.toLowerCase() === "k") {
    event.preventDefault();
    $("#map-search").focus();
    $("#map-search").select();
    return;
  }
  if (modifier && key.toLowerCase() === "z" && !isTyping(event.target)) {
    event.preventDefault();
    undoLatest();
    return;
  }
  if (modifier || event.altKey || isTyping(event.target)) return;
  if ($(".app-shell").classList.contains("hidden")) return;
  const hasSelection = Boolean(state.selectedId && findNode(state.selectedId));
  const actions = {
    "/": () => { $("#map-search").focus(); $("#map-search").select(); },
    "?": () => $("#shortcuts-dialog").showModal(),
    p: () => openNodeDialog({ mode: "project" }),
    n: () => state.projectId && openNodeDialog({ mode: "block", anchorId: state.selectedId || state.projectId, placement: "child" }),
    s: () => hasSelection && state.selectedId !== state.projectId
      && openNodeDialog({ mode: "block", anchorId: state.selectedId, placement: "sibling" }),
    e: () => hasSelection && openNodeDialog({ mode: "edit", node: findNode(state.selectedId) }),
    c: () => hasSelection && toggleComplete(),
    f: () => fitMap(),
    ".": () => centerSelectedNode(),
    q: () => { $("#quick-add-input").focus(); },
    b: () => hasSelection && openBreakdown(),
    l: () => setView(state.view === "checklist" ? "map" : "checklist"),
    "[": () => switchProject(-1),
    "]": () => switchProject(1),
    Delete: () => hasSelection && $("#delete-node")?.click(),
    Backspace: () => hasSelection && $("#delete-node")?.click(),
  };
  const action = actions[key] || actions[key.toLowerCase()];
  if (action) {
    event.preventDefault();
    action();
  } else if (["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(key) && hasSelection) {
    event.preventDefault();
    navigateSelection(key);
  }
});

// ------------------------------------------------------------ insights (local ML)
function todayParams(extra = {}) {
  return new URLSearchParams({
    today: localToday(),
    tz_offset: String(new Date().getTimezoneOffset()),
    aggregation: state.aggregation,
    ...extra,
  });
}

async function loadInsights() {
  try {
    state.insights = await request(`/insights?${todayParams()}`);
  } catch {
    state.insights = null;
  }
}

function formatDays(days) {
  if (days === null || days === undefined) return "—";
  if (days < 1) return "under a day";
  return `${days} ${days === 1 ? "day" : "days"}`;
}

function riskBadge(risk) {
  return `<span class="risk risk-${escapeHtml(risk)}">${escapeHtml(RISK_LABELS[risk] || risk)}</span>`;
}

function shortDate(iso) {
  if (!iso) return "";
  const [year, month, day] = iso.split("-").map(Number);
  return new Date(year, month - 1, day).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function sparkline(weeks) {
  const width = 220;
  const height = 54;
  const barGap = 4;
  const barWidth = (width - barGap * (weeks.length - 1)) / weeks.length;
  const peak = Math.max(1, ...weeks.map((week) => week.completed));
  const bars = weeks.map((week, index) => {
    const barHeight = Math.max(2, (week.completed / peak) * (height - 16));
    const x = index * (barWidth + barGap);
    const y = height - 12 - barHeight;
    const current = index === weeks.length - 1 ? ' class="current"' : "";
    return `<rect${current} x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barWidth.toFixed(1)}" height="${barHeight.toFixed(1)}" rx="2"><title>Week of ${escapeHtml(shortDate(week.week_start))}: ${week.completed} completed</title></rect>`;
  }).join("");
  return `<svg class="sparkline" viewBox="0 0 ${width} ${height}" role="img" aria-label="Blocks completed per week, last 8 weeks">${bars}<text x="0" y="${height - 1}">8 wks ago</text><text x="${width}" y="${height - 1}" text-anchor="end">this week</text></svg>`;
}

function renderInsights() {
  const insights = state.insights;
  const actions = insights?.next_actions || [];
  $("#next-actions").innerHTML = actions.length
    ? actions.map((item, index) => `<li><button type="button" class="next-action" data-project-id="${escapeHtml(item.project_id)}" data-node-id="${escapeHtml(item.id)}"><span class="next-action-rank">${index + 1}</span><span><span class="next-action-title">${escapeHtml(item.title)}</span><span class="next-action-project">${escapeHtml(item.project_title)}${item.due_date ? ` · due ${escapeHtml(relativeDue(item.due_date))}` : ""}</span><span class="reason-list">${item.reasons.map((reason) => `<span class="reason">${escapeHtml(reason)}</span>`).join("")}</span></span></button></li>`).join("")
    : `<li class="insights-empty">${insights ? "No open, unblocked blocks. Add a block, or unblock one, to get suggestions." : "Insights are unavailable right now."}</li>`;

  const forecasts = (insights?.project_forecasts || []).filter((item) => item.risk !== "cancelled");
  $("#project-forecasts").innerHTML = forecasts.length
    ? forecasts.map((item) => {
      const progress = Math.round(item.progress);
      const parts = [`${progress}%`];
      if (item.risk !== "done") {
        if (item.eta) parts.push(`ETA ${shortDate(item.eta)}`);
        if (item.due_date) parts.push(`due ${shortDate(item.due_date)}`);
        if (item.velocity_per_week) parts.push(`${item.velocity_per_week}%/wk`);
      }
      const tip = item.method ? `Method: ${item.method}. Confidence: ${item.confidence}.` : "Complete a few blocks to unlock a forecast.";
      return `<li><button type="button" class="forecast" data-project-id="${escapeHtml(item.node_id)}" data-node-id="${escapeHtml(item.node_id)}" title="${escapeHtml(tip)}"><span class="forecast-top"><span>${escapeHtml(item.title)}</span>${riskBadge(item.risk)}</span><progress value="${progress}" max="100" aria-label="${escapeHtml(item.title)} progress"></progress><span class="forecast-meta">${escapeHtml(parts.join(" · "))}</span></button></li>`;
    }).join("")
    : '<li class="insights-empty">Create a project to see forecasts.</li>';

  const patterns = insights?.patterns;
  if (!patterns) {
    $("#patterns").innerHTML = '<p class="insights-empty">No pattern data yet.</p>';
    return;
  }
  const quality = insights.model?.duration;
  const rows = [
    ["Best day", patterns.best_weekday || "—"],
    ["On time", patterns.on_time_rate === null ? "—" : `${Math.round(patterns.on_time_rate * 100)}% of ${patterns.on_time_sample}`],
    ["Typical block", formatDays(patterns.median_days_to_complete)],
    ["Stale in progress", String(patterns.stale.length)],
  ];
  let note = "";
  if (quality?.knn_mae_days !== undefined) {
    note = `Duration model: off by ±${quality.knn_mae_days}d on average vs ±${quality.baseline_mae_days}d for a simple median (${quality.status}).`;
  } else if (quality?.status) {
    note = `Duration model is ${quality.status}.`;
  }
  $("#patterns").innerHTML = `${sparkline(patterns.weekly_completions)}${rows.map(([label, value]) => `<div class="pattern-row"><span>${escapeHtml(label)}</span><span>${escapeHtml(value)}</span></div>`).join("")}${note ? `<p class="pattern-note">${escapeHtml(note)}</p>` : ""}`;
}

function setInsightsCollapsed(collapsed) {
  $("#insights-panel").classList.toggle("collapsed", collapsed);
  $("#insights-toggle").textContent = collapsed ? "Show" : "Hide";
  $("#insights-toggle").setAttribute("aria-expanded", String(!collapsed));
  localStorage.setItem(INSIGHTS_COLLAPSED_KEY, collapsed ? "1" : "0");
}

function insightsSection(info) {
  if (!info) return "";
  const forecast = info.forecast;
  const lines = [];
  if (forecast && !["done", "cancelled"].includes(forecast.risk)) {
    lines.push(["Forecast", riskBadge(forecast.risk), true]);
    if (forecast.eta) lines.push(["Projected finish", escapeHtml(shortDate(forecast.eta))]);
    if (forecast.velocity_per_week) lines.push(["Recent pace", `${forecast.velocity_per_week}% / week`]);
  }
  if (info.duration_estimate) {
    lines.push(["Typical duration", formatDays(info.duration_estimate.days)]);
  }
  const similar = info.similar || [];
  if (!lines.length && !similar.length) return "";
  const method = info.duration_estimate
    ? `Duration from ${info.duration_estimate.based_on} ${escapeHtml(info.duration_estimate.method)}.`
    : forecast?.method ? `Forecast from ${escapeHtml(forecast.method)}.` : "";
  return `<section class="detail-section"><div class="detail-section-heading"><h4>INSIGHTS <span class="ml-badge">learned</span></h4></div><div class="insight-block">${lines.map(([label, value]) => `<div class="insight-line"><span>${label}</span><span>${value}</span></div>`).join("")}${method ? `<div class="pattern-note">${method}</div>` : ""}${similar.length ? `<div class="detail-field-label">SIMILAR BLOCKS</div>${similar.slice(0, 3).map((item) => `<button type="button" class="similar-link" data-project-id="${escapeHtml(item.project_id)}" data-node-id="${escapeHtml(item.id)}">${escapeHtml(item.title)} <span class="child-link-meta">· ${escapeHtml(statusNames[item.status] || item.status)}</span>${item.possible_duplicate ? ' <span class="duplicate-flag">possible duplicate</span>' : ""}</button>`).join("")}` : ""}</div></section>`;
}

// ------------------------------------------------------------ AI assistance (Claude or Groq)
async function loadAiStatus() {
  try {
    const status = await request("/ai/status");
    state.ai = { enabled: Boolean(status.enabled), reason: status.reason, model: status.model, label: status.label || "AI" };
  } catch {
    state.ai = { enabled: false, reason: "Could not check AI availability." };
  }
  applyAiStatus();
}

function applyAiStatus() {
  const enabled = state.ai.enabled;
  const name = state.ai.label || "AI";
  const tip = enabled ? ` (${name}${state.ai.model ? ` · ${state.ai.model}` : ""})` : ` (unavailable: ${state.ai.reason || "AI is off"})`;
  $("#breakdown-eyebrow").textContent = enabled ? `✦ AI BREAKDOWN · ${name.toUpperCase()}` : "✦ AI BREAKDOWN";
  $("#review-eyebrow").textContent = enabled ? `✦ WEEKLY REVIEW · ${name.toUpperCase()}` : "✦ WEEKLY REVIEW";
  const review = $("#open-review");
  review.disabled = !enabled;
  review.title = `${name} writes a weekly review from your tracker data${tip}`;
  const breakdown = $("#ai-breakdown");
  if (breakdown) {
    breakdown.disabled = !enabled;
    breakdown.title = `${name} proposes sub-blocks (B)${tip}`;
  }
  for (const id of ["plan-project", "empty-plan-project"]) {
    const button = $(`#${id}`);
    if (!button) continue;
    button.disabled = !enabled;
    button.title = `Describe a goal and let ${name} build the whole plan${tip}`;
  }
  $("#quick-add-input").title = enabled
    ? `Type a block in plain language and press Enter. ${name} fills in the details; you review before saving.`
    : "Type a block in plain language and press Enter. Parsed offline (dates like 'friday', 'in 3 days', #tags, !high).";
}

async function submitQuickAdd(event) {
  event.preventDefault();
  const form = $("#quick-add-form");
  const input = $("#quick-add-input");
  const text = input.value.trim();
  if (!text) return;
  if (!state.projectId) {
    toast("Create a project first");
    return;
  }
  form.classList.add("busy");
  input.disabled = true;
  try {
    const result = await request("/assist/parse", {
      method: "POST",
      body: JSON.stringify({ text, project_id: state.projectId, today: localToday(), use_ai: state.ai.enabled }),
    });
    const draft = result.draft;
    const anchorId = (draft.parent_id && findNode(draft.parent_id) ? draft.parent_id : null)
      || state.selectedId || state.projectId;
    input.value = "";
    openNodeDialog({ mode: "block", anchorId, placement: "child", draft });
    const where = findNode(anchorId)?.title;
    $("#dialog-eyebrow").textContent = result.source === "ai" ? `✦ DRAFTED BY ${(result.provider || "AI").toUpperCase()} · REVIEW AND SAVE` : "QUICK ADD · REVIEW AND SAVE";
    if (result.notice) toast(result.notice);
    else if (where) toast(`Will be added under “${where}”`);
  } catch (error) {
    toast(error.message);
  } finally {
    form.classList.remove("busy");
    input.disabled = false;
  }
}

function scheduleSuggestions() {
  clearTimeout(suggestTimer);
  suggestTimer = setTimeout(loadSuggestions, SUGGEST_DEBOUNCE_MS);
}

async function loadSuggestions() {
  const form = $("#node-form");
  const box = $("#dialog-suggestions");
  const title = form.elements.title.value.trim();
  const description = form.elements.description.value.trim();
  const token = ++suggestRequest;
  if (title.length < 3 && description.length < 3) {
    box.innerHTML = "";
    return;
  }
  const params = new URLSearchParams({ title, description: description.slice(0, 2000), tags: form.elements.tags.value });
  if (form.elements.id.value) params.set("exclude_id", form.elements.id.value);
  try {
    const result = await request(`/insights/suggest?${params}`);
    if (token !== suggestRequest || !nodeDialog.open) return;
    const duplicate = result.similar.find((item) => item.possible_duplicate);
    box.innerHTML = `${result.tags.length ? `<span>Suggested tags:</span>${result.tags.map((tag) => `<button type="button" class="suggest-chip" data-tag="${escapeHtml(tag)}">＋ ${escapeHtml(tag)}</button>`).join("")}` : ""}${duplicate ? `<span class="duplicate-warning">⚠ Looks like “${escapeHtml(duplicate.title)}” (${escapeHtml(statusNames[duplicate.status] || duplicate.status)}) — possible duplicate.</span>` : ""}`;
  } catch {
    if (token === suggestRequest) box.innerHTML = "";
  }
}

function addSuggestedTag(tag) {
  const field = $("#node-form").elements.tags;
  const tags = field.value.split(",").map((item) => item.trim()).filter(Boolean);
  if (!tags.some((item) => item.toLowerCase() === tag.toLowerCase())) tags.push(tag);
  field.value = tags.join(", ");
  scheduleSuggestions();
}

function openBreakdown(id = state.selectedId) {
  const node = findNode(id);
  if (!node) return;
  if (!state.ai.enabled) {
    toast(`AI breakdown is unavailable: ${state.ai.reason || "AI is off"}`);
    return;
  }
  state.breakdown = { nodeId: id, blocks: [] };
  const form = $("#breakdown-form");
  form.reset();
  $("#breakdown-title").textContent = `Break down “${node.title}”`;
  $("#breakdown-result").innerHTML = "";
  $("#accept-breakdown").disabled = true;
  $("#generate-breakdown").textContent = "Generate proposal";
  $("#breakdown-dialog").showModal();
  form.elements.guidance.focus();
}

async function generateBreakdown() {
  const breakdown = state.breakdown;
  if (!breakdown) return;
  const button = $("#generate-breakdown");
  const result = $("#breakdown-result");
  button.disabled = true;
  $("#accept-breakdown").disabled = true;
  result.innerHTML = `<p class="ai-status">✦ ${escapeHtml(state.ai.label || "AI")} is thinking about this goal…</p>`;
  try {
    const proposal = await request(`/ai/nodes/${breakdown.nodeId}/breakdown`, {
      method: "POST",
      body: JSON.stringify({ guidance: $("#breakdown-form").elements.guidance.value, today: localToday() }),
    });
    if (state.breakdown !== breakdown) return;
    breakdown.blocks = proposal.blocks;
    result.innerHTML = `${proposal.summary ? `<p class="breakdown-summary">${escapeHtml(proposal.summary)}</p>` : ""}${proposal.blocks.length
      ? proposal.blocks.map((block, index) => `<div class="proposal"><input type="checkbox" checked data-index="${index}" aria-label="Include block ${index + 1}"><div><input type="text" value="${escapeHtml(block.title)}" maxlength="300" data-title-index="${index}" aria-label="Title for block ${index + 1}"><div class="proposal-meta">${escapeHtml(block.node_type)} · priority ${block.priority}${block.estimated_days ? ` · ~${formatDays(block.estimated_days)}` : ""}</div>${block.description ? `<div class="proposal-description">${escapeHtml(block.description)}</div>` : ""}</div></div>`).join("")
      : '<p class="ai-status">No new blocks were proposed. Try giving some guidance.</p>'}`;
    $("#accept-breakdown").disabled = proposal.blocks.length === 0;
    button.textContent = "Regenerate";
  } catch (error) {
    result.innerHTML = `<p class="ai-status error">${escapeHtml(error.message)}</p>`;
  } finally {
    button.disabled = false;
  }
}

async function acceptBreakdown(event) {
  event.preventDefault();
  const breakdown = state.breakdown;
  if (!breakdown?.blocks.length) return;
  const result = $("#breakdown-result");
  const blocks = [];
  result.querySelectorAll('input[type="checkbox"][data-index]').forEach((checkbox) => {
    if (!checkbox.checked) return;
    const index = Number(checkbox.dataset.index);
    const block = breakdown.blocks[index];
    const title = result.querySelector(`input[data-title-index="${index}"]`).value.trim();
    if (block && title) blocks.push({ ...block, title });
  });
  if (!blocks.length) {
    toast("Select at least one block to add");
    return;
  }
  $("#accept-breakdown").disabled = true;
  try {
    const created = await request(`/nodes/${breakdown.nodeId}/children`, {
      method: "POST",
      body: JSON.stringify({ blocks, source: "ai" }),
    });
    recordUndo({ kind: "delete-many", ids: created.created });
    state.collapsed.delete(breakdown.nodeId);
    state.selectedId = breakdown.nodeId;
    state.fitPending = true;
    state.breakdown = null;
    $("#breakdown-dialog").close();
    await refresh();
    toast(`Added ${created.created.length} ${created.created.length === 1 ? "block" : "blocks"} — Ctrl+Z to undo`);
  } catch (error) {
    $("#accept-breakdown").disabled = false;
    toast(error.message);
  }
}

async function openReview() {
  if (!state.ai.enabled) {
    toast(`Weekly review is unavailable: ${state.ai.reason || "AI is off"}`);
    return;
  }
  const body = $("#review-body");
  body.innerHTML = `<p class="ai-status">✦ ${escapeHtml(state.ai.label || "AI")} is reading your week…</p>`;
  $("#review-dialog").showModal();
  try {
    const review = await request("/ai/review", {
      method: "POST",
      body: JSON.stringify({ today: localToday(), tz_offset: new Date().getTimezoneOffset() }),
    });
    const list = (items, empty) => (items.length
      ? `<ul>${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>`
      : `<p class="insights-empty">${empty}</p>`);
    body.innerHTML = `<p class="review-headline">${escapeHtml(review.headline)}</p>
      <h3>Wins</h3>${list(review.wins, "No completions this week yet.")}
      <h3>Needs attention</h3>${list(review.stuck, "Nothing stuck. Nice.")}
      <h3>Focus next</h3>${review.focus.length ? review.focus.map((item) => `<button type="button" class="review-focus" data-project-id="${escapeHtml(item.project_id)}" data-node-id="${escapeHtml(item.node_id)}">${escapeHtml(item.title)}<small>${escapeHtml(item.why)}</small></button>`).join("") : '<p class="insights-empty">No focus items suggested.</p>'}
      ${review.advice ? `<h3>Advice</h3><p class="breakdown-summary">${escapeHtml(review.advice)}</p>` : ""}
      ${review.reflection_question ? `<p class="review-question">${escapeHtml(review.reflection_question)}</p>` : ""}`;
  } catch (error) {
    body.innerHTML = `<p class="ai-status error">${escapeHtml(error.message)}</p>`;
  }
}

// ------------------------------------------------------------ AI settings
const aiSettingsForm = $("#ai-settings-form");
const KEY_FIELDS = { groq: "groq_api_key", anthropic: "anthropic_api_key" };
let aiSettingsView = null;

function renderAiSettings(view) {
  aiSettingsView = view;
  aiSettingsForm.elements.provider.value = view.provider;
  aiSettingsForm.elements.model.value = view.model;
  const status = view.status;
  const box = $("#ai-settings-status");
  box.classList.toggle("active", status.enabled);
  box.textContent = status.enabled ? `● Active: ${status.label} · ${status.model}` : `○ AI is off: ${status.reason}`;
  updateModelPlaceholder();
  for (const [provider, field] of Object.entries(KEY_FIELDS)) {
    const info = view.keys[provider];
    const label = $(`#${provider}-key-state`);
    let text = "Not set";
    let kind = "";
    if (info.source === "app") {
      text = `Saved in app ${info.hint}`;
      kind = "app";
    } else if (info.unreadable) {
      text = "Saved key can't be read; paste it again";
      kind = "unreadable";
    } else if (info.source === "environment") {
      text = "Set on the server";
      kind = "environment";
    }
    label.textContent = `· ${text}`;
    label.className = `label-note${kind ? ` key-state-${kind}` : ""}`;
    aiSettingsForm.elements[field].value = "";
    aiSettingsForm.querySelector(`.remove-key[data-provider="${provider}"]`)
      .classList.toggle("hidden", !(info.source === "app" || info.unreadable));
  }
}

function updateModelPlaceholder() {
  if (!aiSettingsView) return;
  const choice = aiSettingsForm.elements.provider.value;
  const provider = choice === "groq" || choice === "anthropic" ? choice : aiSettingsView.status.provider;
  const fallback = aiSettingsView.defaults[provider];
  aiSettingsForm.elements.model.placeholder = fallback ? `Default: ${fallback}` : "Provider default";
}

function setAiSettingsResult(message, kind = "") {
  const result = $("#ai-settings-result");
  result.textContent = message;
  result.className = `ai-status${kind ? ` ${kind}` : ""}`;
}

async function openAiSettings() {
  closeMenu();
  setAiSettingsResult("");
  $("#ai-settings-dialog").showModal();
  try {
    renderAiSettings(await request("/settings/ai"));
  } catch (error) {
    $("#ai-settings-status").textContent = error.message;
  }
}

async function saveAiSettings(changes) {
  const view = await request("/settings/ai", { method: "PUT", body: JSON.stringify(changes) });
  renderAiSettings(view);
  state.ai = {
    enabled: Boolean(view.status.enabled),
    reason: view.status.reason,
    model: view.status.model,
    label: view.status.label || "AI",
  };
  applyAiStatus();
  return view;
}

function pendingAiChanges() {
  const changes = {
    provider: aiSettingsForm.elements.provider.value,
    model: aiSettingsForm.elements.model.value.trim(),
  };
  for (const field of Object.values(KEY_FIELDS)) {
    const value = aiSettingsForm.elements[field].value.trim();
    if (value) changes[field] = value; // empty means "keep the saved key"
  }
  return changes;
}

async function submitAiSettings(event) {
  event.preventDefault();
  setAiSettingsResult("Saving…");
  try {
    await saveAiSettings(pendingAiChanges());
    setAiSettingsResult("Saved.", "success");
    toast("AI settings saved");
  } catch (error) {
    setAiSettingsResult(error.message, "error");
  }
}

async function testAiSettings() {
  const button = $("#test-ai-settings");
  button.disabled = true;
  setAiSettingsResult("Saving and contacting the provider…");
  try {
    const view = await saveAiSettings(pendingAiChanges());
    if (!view.status.enabled) {
      setAiSettingsResult(`Saved, but AI is off: ${view.status.reason}`, "error");
      return;
    }
    const result = await request("/settings/ai/test", { method: "POST" });
    setAiSettingsResult(`✓ Connected to ${result.provider} · ${result.model} in ${result.latency_ms} ms`, "success");
  } catch (error) {
    setAiSettingsResult(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

async function removeAiKey(provider) {
  const name = provider === "groq" ? "Groq" : "Anthropic";
  if (!confirm(`Remove the saved ${name} API key from DISCLOSURE?`)) return;
  try {
    await saveAiSettings({ [KEY_FIELDS[provider]]: null });
    setAiSettingsResult(`${name} key removed.`, "success");
  } catch (error) {
    setAiSettingsResult(error.message, "error");
  }
}

$("#open-ai-settings").addEventListener("click", openAiSettings);
$("#close-ai-settings").addEventListener("click", () => $("#ai-settings-dialog").close());
aiSettingsForm.addEventListener("submit", submitAiSettings);
aiSettingsForm.elements.provider.addEventListener("change", updateModelPlaceholder);
$("#test-ai-settings").addEventListener("click", testAiSettings);
aiSettingsForm.addEventListener("click", (event) => {
  const button = event.target.closest(".remove-key");
  if (button) removeAiKey(button.dataset.provider);
});
$("#ai-settings-dialog").addEventListener("close", () => {
  for (const field of Object.values(KEY_FIELDS)) aiSettingsForm.elements[field].value = "";
});

// ------------------------------------------------------------ checklist view
const checklist = $("#checklist");

function setView(view) {
  state.view = view === "checklist" ? "checklist" : "map";
  localStorage.setItem(VIEW_KEY, state.view);
  const isChecklist = state.view === "checklist";
  $("#view-map").setAttribute("aria-pressed", String(!isChecklist));
  $("#view-checklist").setAttribute("aria-pressed", String(isChecklist));
  $("#project-map-container").classList.toggle("hidden", isChecklist);
  $(".canvas-legend")?.classList.toggle("hidden", isChecklist);
  $(".tree-hint")?.classList.toggle("hidden", isChecklist);
  for (const id of ["expand-all", "collapse-all", "center-selected", "auto-layout"]) $(`#${id}`)?.classList.toggle("hidden", isChecklist);
  $("#checklist-view").classList.toggle("hidden", !isChecklist);
  if (isChecklist) renderChecklist();
  else if (currentProject()) {
    state.fitPending = true;
    renderMap();
  }
}

function checklistMatches(node) {
  if (state.query && !nodeMatches(node)) return false;
  const done = node.status === "completed" || node.status === "cancelled";
  if (state.checklistFilter === "open") return !done;
  if (state.checklistFilter === "done") return done;
  return true;
}

function checklistRows() {
  const root = currentProject();
  if (!root) return [];
  const rows = [];
  const pending = (root.children || []).map((child) => [child, 0]).reverse();
  while (pending.length) {
    const [node, depth] = pending.pop();
    rows.push({ node, depth });
    const children = node.children || [];
    for (let index = children.length - 1; index >= 0; index -= 1) pending.push([children[index], depth + 1]);
  }
  return rows;
}

function renderChecklist() {
  if (state.view !== "checklist") return;
  const all = checklistRows();
  const known = new Set(all.map((row) => row.node.id));
  for (const id of [...state.checklistSelected]) if (!known.has(id)) state.checklistSelected.delete(id);
  const rows = all.filter((row) => checklistMatches(row.node));
  const doneCount = all.filter((row) => row.node.status === "completed").length;
  const counted = all.filter((row) => row.node.status !== "cancelled").length;
  $("#checklist-count").textContent = counted
    ? `${doneCount} of ${counted} done · ${Math.round(currentProject()?.progress || 0)}% complete`
    : "No blocks yet";
  const today = localToday();
  checklist.innerHTML = rows.length
    ? rows.map(({ node, depth }) => {
      const done = node.status === "completed";
      const children = node.children || [];
      const childDone = children.filter((child) => child.status === "completed").length;
      const overdue = node.due_date && node.due_date < today && OPEN_STATUSES.has(node.status);
      const selected = state.checklistSelected.has(node.id);
      const title = escapeHtml(node.title);
      return `<li class="check-row depth-${Math.min(depth, 8)} st-${node.status}${node.id === state.selectedId ? " current" : ""}${selected ? " picked" : ""}" data-node-id="${escapeHtml(node.id)}">
        <input type="checkbox" class="row-select" ${selected ? "checked" : ""} aria-label="Select ${title}">
        <button type="button" class="row-done${done ? " done" : ""}" aria-pressed="${done}" aria-label="${done ? "Reopen" : "Mark complete"}: ${title}" title="${done ? "Reopen" : "Mark complete"} (X)">✓</button>
        <button type="button" class="row-title" title="Open details">${title}${children.length ? `<span class="row-children">${childDone}/${children.length}</span>` : ""}</button>
        <select class="row-status" aria-label="Status of ${title}">${Object.entries(statusNames).map(([value, name]) => `<option value="${value}" ${node.status === value ? "selected" : ""}>${name}</option>`).join("")}</select>
        <span class="row-progress"><progress value="${Math.round(node.progress)}" max="100" aria-hidden="true"></progress>${Math.round(node.progress)}%</span>
        <span class="row-due${overdue ? " overdue" : ""}">${node.due_date ? escapeHtml(relativeDue(node.due_date)) : ""}</span>
      </li>`;
    }).join("")
    : `<li class="checklist-empty">${all.length ? "Nothing matches this filter." : "This project has no blocks yet. Add one, or use ✦ Plan with AI."}</li>`;
  renderChecklistBulk(rows);
}

function renderChecklistBulk(rows = checklistRows().filter((row) => checklistMatches(row.node))) {
  const count = state.checklistSelected.size;
  $("#checklist-bulk").classList.toggle("hidden", count === 0);
  $("#checklist-selected-count").textContent = `${count} selected`;
  const visible = rows.map((row) => row.node.id);
  const selectAll = $("#checklist-select-all");
  selectAll.checked = visible.length > 0 && visible.every((id) => state.checklistSelected.has(id));
  selectAll.indeterminate = !selectAll.checked && visible.some((id) => state.checklistSelected.has(id));
}

function focusChecklistRow(row) {
  if (!row?.dataset.nodeId) return;
  row.querySelector(".row-title").focus();
  selectNode(row.dataset.nodeId);
}

checklist.addEventListener("click", (event) => {
  const row = event.target.closest(".check-row");
  if (!row) return;
  const id = row.dataset.nodeId;
  if (event.target.closest(".row-done")) toggleComplete(id);
  else if (event.target.closest(".row-title")) selectNode(id, { immediate: true });
});
checklist.addEventListener("change", (event) => {
  const row = event.target.closest(".check-row");
  if (!row) return;
  const id = row.dataset.nodeId;
  if (event.target.matches(".row-select")) {
    if (event.target.checked) state.checklistSelected.add(id);
    else state.checklistSelected.delete(id);
    row.classList.toggle("picked", event.target.checked);
    renderChecklistBulk();
  } else if (event.target.matches(".row-status")) {
    markStatus([id], event.target.value);
  }
});
checklist.addEventListener("keydown", (event) => {
  const row = event.target.closest(".check-row");
  if (!row || !event.target.matches(".row-title")) return;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    event.stopPropagation();
    focusChecklistRow(event.key === "ArrowDown" ? row.nextElementSibling : row.previousElementSibling);
  } else if (event.key === " " || event.key.toLowerCase() === "x") {
    event.preventDefault();
    event.stopPropagation();
    const id = row.dataset.nodeId;
    Promise.resolve(toggleComplete(id)).then(() => {
      checklist.querySelector(`.check-row[data-node-id="${CSS.escape(id)}"] .row-title`)?.focus();
    });
  }
});
$("#checklist-select-all").addEventListener("change", (event) => {
  const visible = checklistRows().filter((row) => checklistMatches(row.node)).map((row) => row.node.id);
  for (const id of visible) {
    if (event.target.checked) state.checklistSelected.add(id);
    else state.checklistSelected.delete(id);
  }
  renderChecklist();
});
document.querySelectorAll(".checklist-filter button").forEach((button) => button.addEventListener("click", () => {
  state.checklistFilter = button.dataset.filter;
  document.querySelectorAll(".checklist-filter button").forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
  renderChecklist();
}));
document.querySelectorAll(".bulk-action").forEach((button) => button.addEventListener("click", async () => {
  const ids = [...state.checklistSelected];
  if (!ids.length) return;
  const changed = await markStatus(ids, button.dataset.status);
  if (changed !== false) state.checklistSelected.clear();
  renderChecklist();
}));
$("#checklist-clear").addEventListener("click", () => {
  state.checklistSelected.clear();
  renderChecklist();
});
$("#view-map").addEventListener("click", () => setView("map"));
$("#view-checklist").addEventListener("click", () => setView("checklist"));

// ------------------------------------------------------------ AI project planner
const planForm = $("#plan-form");

function openPlanDialog({ nodeId = null } = {}) {
  if (!state.ai.enabled) {
    toast(`AI planning is unavailable: ${state.ai.reason || "AI is off"}`);
    return;
  }
  const node = nodeId ? findNode(nodeId) : null;
  state.plan = { nodeId: node?.id || null, result: null, request: null };
  planForm.reset();
  $("#plan-goal-field").classList.toggle("hidden", Boolean(node));
  $("#plan-title").textContent = node ? `Plan “${node.title}” in full` : "Plan a new project";
  $("#plan-eyebrow").textContent = `✦ AI PROJECT PLANNER · ${(state.ai.label || "AI").toUpperCase()}`;
  planForm.elements.start_date.value = node?.start_date || localToday();
  planForm.elements.due_date.value = node?.due_date || "";
  planForm.elements.description.placeholder = node
    ? "Anything the plan should know beyond the block's own description"
    : "Where you are now and what done looks like, e.g. I can run 5 km now and want to finish a half marathon.";
  $("#plan-preview").innerHTML = "";
  showPlanStep("setup");
  const status = $("#plan-status");
  status.textContent = node
    ? "The plan is added under this block. Existing sub-blocks are taken into account."
    : "The more you describe, the better the plan. You review everything before it's saved.";
  status.className = "ai-status";
  $("#plan-dialog").showModal();
  (node ? planForm.elements.description : planForm.elements.title).focus();
}

function showPlanStep(step) {
  const preview = step === "preview";
  $("#plan-setup").classList.toggle("hidden", preview);
  $("#plan-preview").classList.toggle("hidden", !preview);
  $("#plan-back").classList.toggle("hidden", !preview);
  $("#plan-apply").classList.toggle("hidden", !preview);
  $("#plan-generate").textContent = preview ? "↻ Regenerate" : "✦ Generate plan";
}

async function generatePlan() {
  const plan = state.plan;
  if (!plan) return;
  const values = new FormData(planForm);
  const title = String(values.get("title") || "").trim();
  if (!plan.nodeId && !title) {
    showPlanStep("setup");
    toast("Describe the goal first");
    planForm.elements.title.focus();
    return;
  }
  const start = values.get("start_date") || null;
  const due = values.get("due_date") || null;
  if (start && due && start > due) {
    showPlanStep("setup");
    toast("The start date must be on or before the deadline");
    return;
  }
  const hours = Number(values.get("hours_per_week"));
  const body = {
    node_id: plan.nodeId,
    title,
    description: String(values.get("description") || ""),
    start_date: start,
    due_date: due,
    hours_per_week: hours > 0 ? hours : null,
    guidance: String(values.get("guidance") || ""),
    today: localToday(),
  };
  const status = $("#plan-status");
  status.className = "ai-status";
  status.textContent = `✦ ${state.ai.label || "AI"} is planning every phase, task and step… this usually takes 10–60 seconds.`;
  for (const id of ["plan-generate", "plan-apply", "plan-back"]) $(`#${id}`).disabled = true;
  try {
    const result = await request("/ai/plan", { method: "POST", body: JSON.stringify(body) });
    if (state.plan !== plan) return;
    plan.result = result;
    plan.request = body;
    renderPlanPreview();
    showPlanStep("preview");
    status.textContent = "Review the plan: untick anything you don't want and edit any title. Nothing is saved until you create it.";
  } catch (error) {
    status.className = "ai-status error";
    status.textContent = error.message;
  } finally {
    for (const id of ["plan-generate", "plan-back"]) $(`#${id}`).disabled = false;
    if (state.plan === plan && plan.result) updatePlanCount();
  }
}

function planDates(start, due) {
  if (start && due) return `${shortDate(start)} → ${shortDate(due)}`;
  return due ? `due ${shortDate(due)}` : "";
}

function renderPlanPreview() {
  const result = state.plan.result;
  const tasks = result.phases.reduce((sum, phase) => sum + phase.tasks.length, 0);
  const steps = result.phases.reduce((sum, phase) => sum + phase.tasks.reduce((inner, task) => inner + task.subtasks.length, 0), 0);
  const meta = [
    `${result.phases.length} phases`, `${tasks} tasks`, steps ? `${steps} steps` : "",
    result.weekly_hours_assumed ? `~${result.weekly_hours_assumed} h/week` : "",
    planDates(result.start_date, result.due_date),
  ].filter(Boolean).join(" · ");
  $("#plan-preview").classList.remove("no-steps");
  $("#plan-preview").innerHTML = `
    ${result.summary ? `<p class="breakdown-summary">${escapeHtml(result.summary)}</p>` : ""}
    <p class="plan-meta-line">${escapeHtml(meta)}</p>
    ${result.risks.length ? `<details class="plan-risks"><summary>Risks to watch (${result.risks.length})</summary><ul>${result.risks.map((risk) => `<li>${escapeHtml(risk)}</li>`).join("")}</ul></details>` : ""}
    ${steps ? '<label class="plan-option"><input type="checkbox" id="plan-include-steps" checked> Include sub-steps under tasks</label>' : ""}
    <ol class="plan-tree">${result.phases.map((phase, p) => `
      <li class="plan-phase" data-path="${p}">
        <div class="plan-row"><input type="checkbox" checked data-path="${p}" aria-label="Include phase ${p + 1}"><input type="text" class="plan-title" data-path="${p}" value="${escapeHtml(phase.title)}" maxlength="300" aria-label="Phase ${p + 1} title"><span class="plan-meta">${escapeHtml([planDates(phase.start_date, phase.due_date), phase.depends_on_previous && p > 0 ? "after previous" : ""].filter(Boolean).join(" · "))}</span></div>
        ${phase.description ? `<p class="plan-description">${escapeHtml(phase.description)}</p>` : ""}
        <ol class="plan-tasks">${phase.tasks.map((task, t) => `
          <li class="plan-task" data-path="${p}.${t}">
            <div class="plan-row"><input type="checkbox" checked data-path="${p}.${t}" aria-label="Include task"><input type="text" class="plan-title" data-path="${p}.${t}" value="${escapeHtml(task.title)}" maxlength="300" aria-label="Task title"><span class="plan-meta">${escapeHtml([`P${task.priority}`, task.estimated_days ? `~${formatDays(task.estimated_days)}` : "", task.due_date ? `due ${shortDate(task.due_date)}` : ""].filter(Boolean).join(" · "))}</span></div>
            ${task.subtasks.length ? `<ul class="plan-steps">${task.subtasks.map((sub, k) => `<li><label><input type="checkbox" checked data-path="${p}.${t}.${k}"> ${escapeHtml(sub.title)}</label></li>`).join("")}</ul>` : ""}
          </li>`).join("")}
        </ol>
      </li>`).join("")}
    </ol>`;
  updatePlanCount();
}

function planPicked(path) {
  const box = $("#plan-preview").querySelector(`input[type="checkbox"][data-path="${path}"]`);
  return Boolean(box?.checked && !box.disabled);
}

function planTitle(path, fallback) {
  return $("#plan-preview").querySelector(`input.plan-title[data-path="${path}"]`)?.value.trim() || fallback;
}

function collectPlan() {
  const includeSteps = $("#plan-include-steps")?.checked ?? false;
  const phases = [];
  state.plan.result.phases.forEach((phase, p) => {
    if (!planPicked(p)) return;
    const tasks = [];
    phase.tasks.forEach((task, t) => {
      if (!planPicked(`${p}.${t}`)) return;
      const subtasks = includeSteps ? task.subtasks.filter((_, k) => planPicked(`${p}.${t}.${k}`)) : [];
      tasks.push({ ...task, title: planTitle(`${p}.${t}`, task.title), subtasks });
    });
    phases.push({ ...phase, title: planTitle(p, phase.title), tasks });
  });
  return phases;
}

function updatePlanCount() {
  const phases = collectPlan();
  const blocks = phases.reduce((sum, phase) => sum + 1 + phase.tasks.length
    + phase.tasks.reduce((inner, task) => inner + task.subtasks.length, 0), 0);
  const button = $("#plan-apply");
  button.textContent = state.plan.nodeId ? `Add ${blocks} blocks` : `Create project · ${blocks + 1} blocks`;
  button.disabled = phases.length === 0;
}

$("#plan-preview").addEventListener("change", (event) => {
  const box = event.target;
  if (box.id === "plan-include-steps") {
    $("#plan-preview").classList.toggle("no-steps", !box.checked);
  } else if (box.matches('input[type="checkbox"][data-path]')) {
    const item = box.closest(".plan-phase, .plan-task");
    if (item && item.dataset.path === box.dataset.path) {
      item.classList.toggle("excluded", !box.checked);
      item.querySelectorAll("input").forEach((input) => {
        if (input === box) return;
        if (!box.checked) {
          input.disabled = true;
          return;
        }
        const task = input.closest(".plan-task");
        const insideExcludedTask = task && task !== item && task.classList.contains("excluded");
        input.disabled = insideExcludedTask && !(input.type === "checkbox" && input.dataset.path === task.dataset.path);
      });
    }
  }
  updatePlanCount();
});

async function applyPlan(event) {
  event.preventDefault();
  const plan = state.plan;
  if (!plan?.result) return;
  const phases = collectPlan();
  if (!phases.length) return;
  const body = { phases, source: "ai" };
  if (plan.nodeId) {
    body.parent_id = plan.nodeId;
  } else {
    body.project = {
      title: plan.request.title,
      description: plan.request.description,
      start_date: plan.result.start_date,
      due_date: plan.result.due_date,
    };
  }
  const button = $("#plan-apply");
  button.disabled = true;
  try {
    const created = await request("/plans/apply", { method: "POST", body: JSON.stringify(body) });
    if (created.project_id) {
      recordUndo({ kind: "delete", id: created.project_id });
      state.projectId = created.project_id;
      localStorage.setItem(PROJECT_PREFERENCE_KEY, created.project_id);
    } else {
      recordUndo({ kind: "delete-many", ids: created.phase_ids });
      state.collapsed.delete(plan.nodeId);
    }
    state.selectedId = created.root_id;
    state.fitPending = true;
    state.plan = null;
    $("#plan-dialog").close();
    await refresh();
    toast(`✦ Created ${created.count} blocks. Ctrl+Z to undo`);
  } catch (error) {
    button.disabled = false;
    $("#plan-status").className = "ai-status error";
    $("#plan-status").textContent = error.message;
  }
}

$("#plan-project").addEventListener("click", () => openPlanDialog());
$("#empty-plan-project").addEventListener("click", () => openPlanDialog());
$("#plan-generate").addEventListener("click", generatePlan);
$("#plan-back").addEventListener("click", () => showPlanStep("setup"));
planForm.addEventListener("submit", applyPlan);
$("#close-plan").addEventListener("click", () => $("#plan-dialog").close());
$("#plan-dialog").addEventListener("close", () => { state.plan = null; });
$("#breakdown-to-plan").addEventListener("click", () => {
  const nodeId = state.breakdown?.nodeId;
  $("#breakdown-dialog").close();
  openPlanDialog({ nodeId });
});

// ------------------------------------------------------------ trash dialog
async function openTrash() {
  closeMenu();
  const list = $("#trash-list");
  list.innerHTML = '<li class="trash-empty">Loading…</li>';
  $("#trash-dialog").showModal();
  try {
    const items = await request("/trash");
    list.innerHTML = items.length
      ? items.map((item) => `<li class="trash-item"><div><div class="trash-item-title">${escapeHtml(item.title)}</div><div class="trash-item-meta">${item.was_project ? "Project" : "Block"} · ${item.node_count} ${item.node_count === 1 ? "block" : "blocks"} · deleted ${escapeHtml(new Date(item.deleted_at).toLocaleString())}${!item.was_project && !item.parent_exists ? " · restores as project" : ""}</div></div><button type="button" class="button button-quiet restore-item" data-event-id="${escapeHtml(item.event_id)}">Restore</button></li>`).join("")
      : '<li class="trash-empty">Nothing deleted recently.</li>';
  } catch (error) {
    list.innerHTML = `<li class="trash-empty">${escapeHtml(error.message)}</li>`;
  }
}

$("#trash-list").addEventListener("click", async (event) => {
  const button = event.target.closest(".restore-item");
  if (!button) return;
  button.disabled = true;
  try {
    const restored = await request(`/trash/${button.dataset.eventId}/restore`, { method: "POST" });
    state.projectId = restored.project_id;
    localStorage.setItem(PROJECT_PREFERENCE_KEY, state.projectId);
    state.selectedId = restored.id;
    state.fitPending = true;
    state.undoStack = state.undoStack.filter((action) => action.eventId !== button.dataset.eventId);
    $("#trash-dialog").close();
    await refresh();
    toast(`Restored ${restored.nodes_restored} ${restored.nodes_restored === 1 ? "block" : "blocks"}`);
  } catch (error) {
    button.disabled = false;
    toast(error.message);
  }
});

// ------------------------------------------------------------ export / import
function closeMenu() {
  $("#data-menu").removeAttribute("open");
}

async function exportData() {
  closeMenu();
  try {
    const response = await fetch(`${API}/export`, { credentials: "same-origin" });
    if (response.status === 401) return showLoginScreen("Your session expired. Sign in again to continue.");
    if (!response.ok) throw new Error(`Export failed (${response.status})`);
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `disclosure-export-${localToday()}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast("Export downloaded");
  } catch (error) {
    toast(error.message);
  }
}

async function importData(file) {
  if (!file) return;
  try {
    const data = JSON.parse(await file.text());
    const count = Array.isArray(data.nodes) ? data.nodes.length : 0;
    if (!count) throw new Error("That file has no DISCLOSURE nodes to import.");
    if (!confirm(`Import ${count} ${count === 1 ? "block" : "blocks"} as new project copies? Existing projects are not changed.`)) return;
    const result = await request("/import", {
      method: "POST",
      body: JSON.stringify({ format: data.format, nodes: data.nodes, dependencies: data.dependencies || [] }),
    });
    if (result.projects[0]) {
      state.projectId = result.projects[0];
      state.selectedId = result.projects[0];
      localStorage.setItem(PROJECT_PREFERENCE_KEY, state.projectId);
      state.fitPending = true;
    }
    await refresh();
    toast(`Imported ${result.nodes_imported} blocks into ${result.projects.length} ${result.projects.length === 1 ? "project" : "projects"}`);
  } catch (error) {
    toast(error instanceof SyntaxError ? "That file is not valid JSON." : error.message);
  } finally {
    $("#import-file").value = "";
  }
}

$("#open-trash").addEventListener("click", openTrash);
$("#close-trash").addEventListener("click", () => $("#trash-dialog").close());
$("#export-data").addEventListener("click", exportData);
$("#import-data").addEventListener("click", () => { closeMenu(); $("#import-file").click(); });
$("#import-file").addEventListener("change", (event) => importData(event.target.files[0]));
$("#open-shortcuts").addEventListener("click", () => { closeMenu(); $("#shortcuts-dialog").showModal(); });
$("#close-shortcuts").addEventListener("click", () => $("#shortcuts-dialog").close());
$("#logout").addEventListener("click", closeMenu);
document.addEventListener("click", (event) => {
  if (!event.target.closest("#data-menu")) closeMenu();
});
$("#focus-toggle").addEventListener("click", () => {
  setFocusCollapsed(!$("#focus-panel").classList.contains("collapsed"));
});
$("#focus-body").addEventListener("click", (event) => {
  const item = event.target.closest(".focus-item");
  if (item) openNode(item.dataset.projectId, item.dataset.nodeId);
});
setFocusCollapsed(localStorage.getItem(FOCUS_COLLAPSED_KEY) === "1");
$("#insights-toggle").addEventListener("click", () => {
  setInsightsCollapsed(!$("#insights-panel").classList.contains("collapsed"));
});
$("#insights-body").addEventListener("click", (event) => {
  const item = event.target.closest(".next-action, .forecast");
  if (item) openNode(item.dataset.projectId, item.dataset.nodeId);
});
setInsightsCollapsed(localStorage.getItem(INSIGHTS_COLLAPSED_KEY) === "1");
$("#quick-add-form").addEventListener("submit", submitQuickAdd);
$("#quick-add-input").addEventListener("keydown", (event) => {
  if (event.key === "Escape") event.target.blur();
});
for (const name of ["title", "description"]) {
  $("#node-form").elements[name].addEventListener("input", scheduleSuggestions);
}
$("#dialog-suggestions").addEventListener("click", (event) => {
  const chip = event.target.closest(".suggest-chip");
  if (chip) addSuggestedTag(chip.dataset.tag);
});
$("#open-review").addEventListener("click", openReview);
$("#close-review").addEventListener("click", () => $("#review-dialog").close());
$("#review-body").addEventListener("click", (event) => {
  const item = event.target.closest(".review-focus");
  if (!item) return;
  $("#review-dialog").close();
  openNode(item.dataset.projectId, item.dataset.nodeId);
});
$("#generate-breakdown").addEventListener("click", generateBreakdown);
$("#breakdown-form").addEventListener("submit", acceptBreakdown);
$("#close-breakdown").addEventListener("click", () => $("#breakdown-dialog").close());
$("#breakdown-form").elements.guidance.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    generateBreakdown();
  }
});
applyAiStatus();
setView(state.view);

bootstrapAuthentication();
