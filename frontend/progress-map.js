const API = "/api";
const NODE_WIDTH = 228;
const NODE_HEIGHT = 122;
const COLUMN_GAP = 118;
const ROW_GAP = 68;
const MAP_MARGIN = 54;
const PROJECT_PREFERENCE_KEY = "disclosure-project";
const AGGREGATION_PREFERENCE_KEY = "disclosure-aggregation";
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
  layout: new Map(),
  gesture: null,
  undoStack: [],
};
const $ = (selector) => document.querySelector(selector);
const svg = $("#project-map");
const world = $("#map-world");
const panel = $("#detail-panel");
const nodeDialog = $("#node-dialog");
let toastTimer;
let csrfToken = "";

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
    throw new Error(body.detail || `Request failed (${response.status})`);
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
    throw new Error(body.detail || `Request failed (${response.status})`);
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
  for (const node of nodes) {
    result.push(node);
    flatten(node.children || [], result);
  }
  return result;
}

function findNode(id) {
  return flatten().find((node) => node.id === id);
}

function currentProject() {
  return findNode(state.projectId);
}

function currentProjectNodes() {
  return currentProject() ? flatten([currentProject()]) : [];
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
  return nodeMatches(node) || (node.children || []).some(nodeOrDescendantMatches);
}

function getVisibleChildren(node) {
  if (state.collapsed.has(node.id) && !state.query) return [];
  return (node.children || []).filter(nodeOrDescendantMatches);
}

function computeLayout(root) {
  const result = new Map();
  let nextLeafY = MAP_MARGIN;
  function visit(node, depth) {
    const children = getVisibleChildren(node);
    const childYs = children.map((child) => visit(child, depth + 1));
    const automaticY = childYs.length
      ? (childYs[0] + childYs[childYs.length - 1]) / 2
      : nextLeafY;
    if (!childYs.length) nextLeafY += NODE_HEIGHT + ROW_GAP;
    const x = node.canvas_x ?? MAP_MARGIN + depth * (NODE_WIDTH + COLUMN_GAP);
    const y = node.canvas_y ?? automaticY;
    result.set(node.id, { x, y, node });
    return y;
  }
  visit(root, 0);
  return result;
}

function branchFor(node) {
  let current = node;
  while (current.parent_id && current.parent_id !== state.projectId) {
    current = findNode(current.parent_id);
    if (!current) break;
  }
  if (!current || current.id === state.projectId) return 0;
  const root = currentProject();
  const index = root?.children.findIndex((child) => child.id === current.id) ?? 0;
  return Math.max(0, index) % branchPalette.length;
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
  $("#goal-count").textContent = state.roots.length;
  $("#active-count").textContent = nodes.filter((node) => node.status === "in_progress").length;
  $("#complete-count").textContent = nodes.filter((node) => node.status === "completed").length;
}

function layoutBounds() {
  const positions = [...state.layout.values()];
  if (!positions.length) return { minX: 0, minY: 0, width: 900, height: 600 };
  const minX = Math.min(...positions.map((point) => point.x));
  const minY = Math.min(...positions.map((point) => point.y));
  const maxX = Math.max(...positions.map((point) => point.x + NODE_WIDTH));
  const maxY = Math.max(...positions.map((point) => point.y + NODE_HEIGHT));
  return { minX, minY, width: maxX - minX + MAP_MARGIN * 2, height: maxY - minY + MAP_MARGIN * 2 };
}

function svgSize() {
  const rect = svg.getBoundingClientRect();
  return { width: Math.max(rect.width, 320), height: Math.max(rect.height, 320) };
}

function applyWorldTransform() {
  world.setAttribute("transform", `translate(${state.panX} ${state.panY}) scale(${state.zoom})`);
  $("#zoom-level").textContent = `${Math.round(state.zoom * 100)}%`;
}

function fitMap() {
  const bounds = layoutBounds();
  const size = svgSize();
  const usableWidth = Math.max(100, size.width - 80);
  const usableHeight = Math.max(100, size.height - 80);
  state.zoom = Math.max(0.25, Math.min(1.3, usableWidth / bounds.width, usableHeight / bounds.height));
  state.panX = (size.width - bounds.width * state.zoom) / 2 - bounds.minX * state.zoom + MAP_MARGIN * state.zoom;
  state.panY = (size.height - bounds.height * state.zoom) / 2 - bounds.minY * state.zoom + MAP_MARGIN * state.zoom;
  applyWorldTransform();
}

function buildEdges(root) {
  const paths = [];
  function visit(node) {
    const source = state.layout.get(node.id);
    for (const child of getVisibleChildren(node)) {
      const target = state.layout.get(child.id);
      const forward = target.x >= source.x;
      const startX = source.x + (forward ? NODE_WIDTH : 0);
      const endX = target.x + (forward ? 0 : NODE_WIDTH);
      const startY = source.y + NODE_HEIGHT / 2;
      const endY = target.y + NODE_HEIGHT / 2;
      const bend = Math.max(40, Math.abs(endX - startX) * 0.45);
      const branch = branchFor(child);
      paths.push(`<path class="containment-edge branch-${branch}" d="M ${startX} ${startY} C ${startX + (forward ? bend : -bend)} ${startY}, ${endX - (forward ? bend : -bend)} ${endY}, ${endX} ${endY}" aria-hidden="true"></path>`);
      visit(child);
    }
  }
  visit(root);
  return paths.join("");
}

function renderMapNode(node) {
  const point = state.layout.get(node.id);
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
  return `<g class="map-node branch-${branch}${isRoot ? " project-root" : ""}${selected}${dimmed}${matched && state.query ? " search-match" : ""}" data-node-id="${node.id}" transform="translate(${point.x} ${point.y})" tabindex="0" role="button" aria-label="${escapeHtml(`${node.title}, ${statusText}, ${Math.round(progress)} percent complete`)}">
    <rect class="map-card" width="${NODE_WIDTH}" height="${NODE_HEIGHT}" rx="12"></rect>
    <rect class="branch-accent" width="5" height="${NODE_HEIGHT}" rx="2"></rect>
    <text class="map-node-kind" x="18" y="23">${escapeHtml(isRoot ? "PROJECT ROOT" : node.node_type.toUpperCase())}</text>
    <text class="map-node-title" x="18" y="49">${title}</text>
    <text class="map-node-status status-${node.status}" x="18" y="83">${escapeHtml(statusText.toUpperCase())}</text>
    <text class="map-progress-value" x="${NODE_WIDTH - 17}" y="83" text-anchor="end">${Math.round(progress)}%</text>
    <rect class="map-progress-track" x="18" y="96" width="${NODE_WIDTH - 36}" height="5" rx="3"></rect>
    <rect class="map-progress-fill" x="18" y="96" width="${(NODE_WIDTH - 36) * progress / 100}" height="5" rx="3"></rect>
    ${children.length ? `<g class="map-action map-toggle" data-action="toggle" data-node-id="${node.id}" tabindex="0" role="button" aria-label="${collapsed ? "Expand" : "Collapse"} ${escapeHtml(node.title)}"><circle cx="${NODE_WIDTH - 38}" cy="18" r="13"></circle><text x="${NODE_WIDTH - 38}" y="22">${collapsed ? "+" : "−"}</text></g>` : ""}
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
    return;
  }
  state.layout = computeLayout(project);
  const positions = [...state.layout.values()].sort((a, b) => a.x - b.x || a.y - b.y);
  const size = svgSize();
  svg.setAttribute("viewBox", `0 0 ${size.width} ${size.height}`);
  $("#map-title").textContent = `${project.title} progress map; ${currentProjectNodes().length} nodes`;
  world.innerHTML = `${buildEdges(project)}${positions.map(({ node }) => renderMapNode(node)).join("")}`;
  if (state.fitPending) {
    fitMap();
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
  renderMap();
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
    state.roots = await request(`/nodes?aggregation=${state.aggregation}`);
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
    $("#map-empty").innerHTML = `<h3>Could not load projects</h3><p>${escapeHtml(error.message)}</p><button id="retry-load" class="button button-quiet">Try again</button>`;
    $("#retry-load").addEventListener("click", refresh);
  }
}

function selectNode(id) {
  state.selectedId = id;
  renderMap();
  showDetails(id);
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
  try {
    const [node, history] = await Promise.all([
      request(`/nodes/${id}?aggregation=${state.aggregation}`),
      request(`/nodes/${id}/history`),
    ]);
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
      ${node.notes ? `<div class="detail-notes"><span class="detail-field-label">NOTES</span><p>${escapeHtml(node.notes)}</p></div>` : ""}
      <div class="detail-progress"><div class="detail-progress-top"><span>Progress</span><span>${Math.round(node.progress)}%</span></div><progress class="detail-progress-bar" value="${Math.round(node.progress)}" max="100" aria-label="Node progress"></progress><label class="progress-edit"><input id="progress-slider" type="range" min="0" max="100" step="1" value="${node.progress_override ?? node.progress}" aria-label="Set manual progress"><span id="progress-value">${node.progress_override === null ? "Auto from children" : `${Math.round(node.progress_override)}% manual`}</span></label><button class="small-action" id="clear-progress" ${node.progress_override === null ? "disabled" : ""}>Use child progress</button></div>
      <div class="detail-grid"><div><div class="detail-field-label">STATUS</div><select id="status-select" class="detail-status-select">${Object.entries(statusNames).map(([value, name]) => `<option value="${value}" ${node.status === value ? "selected" : ""}>${name}</option>`).join("")}</select></div><div><div class="detail-field-label">START</div><div class="detail-field-value">${node.start_date ? escapeHtml(node.start_date) : "Not set"}</div></div><div><div class="detail-field-label">DEADLINE</div><div class="detail-field-value">${node.due_date ? escapeHtml(node.due_date) : "Not set"}</div></div><div><div class="detail-field-label">TAGS</div><div class="tag-list">${node.tags.length ? node.tags.map((tag) => `<span class="tag">${escapeHtml(tag)}</span>`).join("") : '<span class="detail-field-value">None</span>'}</div></div></div>
      <section class="detail-section"><div class="detail-section-heading"><h4>PROGRESS BLOCKS · ${children.length}</h4><button id="detail-add-child" class="small-action">＋ Child</button></div>${children.length ? children.map((child) => `<button class="child-link" data-child-id="${child.id}"><span class="child-link-title">${escapeHtml(child.title)}</span><span class="child-link-meta">${Math.round(child.progress)}% · ${statusNames[child.status]}</span></button>`).join("") : '<div class="detail-field-value">No child blocks yet</div>'}</section>
      <section class="detail-section"><div class="detail-section-heading"><h4>SEPARATE DEPENDENCIES</h4><button id="add-dependency" class="small-action">＋ Link</button></div>${dependencies.length ? dependencies.map((dependency) => {const other = findNode(dependency.source_id === id ? dependency.target_id : dependency.source_id);const relation = dependency.kind === "related" ? "Related to" : dependency.kind === "depends_on" ? (dependency.source_id === id ? "Depends on" : "Required by") : (dependency.source_id === id ? "Blocks" : "Blocked by");return `<div class="dependency-item"><span>${relation} · ${escapeHtml(other?.title || "Other block")}</span><button class="danger-button unlink-dependency" data-source="${dependency.source_id}" data-target="${dependency.target_id}" data-kind="${dependency.kind}" aria-label="Remove dependency">×</button></div>`}).join("") : '<div class="detail-field-value">None. Map lines are containment only.</div>'}</section>
      <section class="detail-section"><div class="detail-section-heading"><h4>ACTIVITY · ${history.length}</h4></div><div class="history-list">${history.slice(0, 6).map((event) => `<div class="history-item"><div class="history-name">${escapeHtml(prettyEvent(event))}</div><div class="history-time">${new Date(event.created_at).toLocaleString()}</div></div>`).join("") || '<div class="detail-field-value">No activity yet</div>'}</div></section>
      <div class="detail-footer"><span>Created ${new Date(node.created_at).toLocaleDateString()}<br>Updated ${new Date(node.updated_at).toLocaleDateString()}</span><div class="reorder-controls"><button id="move-up" class="small-action" ${root || siblingIndex <= 0 ? "disabled" : ""} aria-label="Move block earlier">↑</button><button id="move-down" class="small-action" ${root || siblingIndex >= siblings.length - 1 ? "disabled" : ""} aria-label="Move block later">↓</button></div><button id="delete-node" class="danger-button">${root ? "Delete project" : "Delete block"}</button></div>
      <div class="detail-add-actions"><button id="add-child" class="button button-quiet">＋ Child</button><button id="add-sibling" class="button button-quiet" ${root ? "disabled" : ""}>＋ Sibling</button><button id="add-branch" class="button button-quiet">＋ Branch</button></div>`;

    $("#edit-node").addEventListener("click", () => openNodeDialog({ mode: "edit", node }));
    $("#add-child").addEventListener("click", () => openNodeDialog({ mode: "block", anchorId: id, placement: "child" }));
    $("#detail-add-child").addEventListener("click", () => openNodeDialog({ mode: "block", anchorId: id, placement: "child" }));
    $("#add-sibling").addEventListener("click", () => {
      if (!root) openNodeDialog({ mode: "block", anchorId: id, placement: "sibling" });
    });
    $("#add-branch").addEventListener("click", () => openNodeDialog({ mode: "block", anchorId: id, placement: "branch" }));
    $("#status-select").addEventListener("change", (event) => updateNode({ status: event.target.value }));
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
        if (root) {
          state.projectId = state.roots.find((item) => item.id !== id)?.id || null;
          localStorage.setItem(PROJECT_PREFERENCE_KEY, state.projectId || "");
          state.selectedId = state.projectId;
        } else {
          state.selectedId = state.projectId;
        }
        state.fitPending = true;
        await refresh();
        toast(root ? "Project deleted" : "Block deleted");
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

function openNodeDialog({ mode = "block", node = null, anchorId = state.selectedId, placement = "child" } = {}) {
  const form = $("#node-form");
  form.reset();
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
      const created = await request("/nodes", {
        method: "POST",
        body: JSON.stringify({ ...body, parent_id: parentId, position }),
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
    } else {
      await request(`/nodes/${action.id}`, { method: "PATCH", body: JSON.stringify(action.changes) });
      state.selectedId = action.id;
    }
    state.undoStack.pop();
    state.fitPending = true;
    await refresh();
    toast("Last map change undone");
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
    const point = state.layout.get(nodeElement.dataset.nodeId);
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
      await updateNode({ canvas_x: Math.round(gesture.x), canvas_y: Math.round(gesture.y) }, gesture.id);
    }
  } catch (error) {
    toast(error.message);
    await refresh();
  }
}

function zoomAt(newZoom, clientX, clientY) {
  const nextZoom = Math.max(0.25, Math.min(2, newZoom));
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

function selectProject(id) {
  state.projectId = id || null;
  state.selectedId = state.projectId;
  state.query = "";
  $("#map-search").value = "";
  state.collapsed.clear();
  state.fitPending = true;
  localStorage.setItem(PROJECT_PREFERENCE_KEY, state.projectId || "");
  render();
  if (state.selectedId) showDetails(state.selectedId);
  else renderPlaceholder("Create a project to begin.");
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
$("#map-search").addEventListener("input", (event) => {
  state.query = event.target.value.trim();
  renderMap();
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
    svg.setAttribute("viewBox", `0 0 ${size.width} ${size.height}`);
    applyWorldTransform();
  }
});
document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    $("#map-search").focus();
  }
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "z" && !event.target.matches("input,textarea,select")) {
    event.preventDefault();
    undoLatest();
  }
});

bootstrapAuthentication();
