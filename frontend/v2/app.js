// App shell: sign-in, loading, project switching, view routing and keyboard.
import {
  $, $$, CHILD_TYPE, DONE_STATUSES, dayParams, emit, escapeHtml, inbox, isTyping, node, on, parentId, pct, projectOf, projects, recompute,
  request, authRequest, savePref, setCsrf, setRoots, state, toast, typeOf, undoLatest,
} from "./core.js";
import * as tree from "./tree-view.js";
import * as panel from "./panel.js";
import * as views from "./views.js";
import * as dialogs from "./dialogs.js";
import * as capture from "./capture.js";
import * as inboxView from "./inbox.js";

const VIEWS = ["workspace", "today", "week", "journal", "inbox"];
// Phones open the checklist (easier to tap) unless the user already picked a mode.
const savedMode = localStorage.getItem("disclosure-workspace-mode");
state.workspaceMode = savedMode ? (savedMode === "outline" ? "outline" : "tree") : (matchMedia("(max-width: 767px)").matches ? "outline" : "tree");

// ---------------------------------------------------------------- auth
async function bootstrap() {
  applyTheme();
  try {
    const csrf = await authRequest("/auth/csrf");
    setCsrf(csrf.csrf_token);
    const session = await authRequest("/auth/session");
    if (!session.authenticated) return showLogin();
    setCsrf(session.csrf_token);
    await showApp();
  } catch {
    showLogin("DISCLOSURE is temporarily unavailable. Please try again.");
  }
}

function showLogin(message = "") {
  $("#app").classList.add("hidden");
  $("#capture-fab").classList.add("hidden");
  $("#capture-dialog").close();
  $("#login-screen").classList.remove("hidden");
  $("#login-error").textContent = message;
  state.roots = [];
  state.loaded = false;
  $("#login-password").focus();
}

async function showApp() {
  $("#login-screen").classList.add("hidden");
  $("#app").classList.remove("hidden");
  $("#capture-fab").classList.remove("hidden");
  loadAiStatus();
  await refresh({ initial: true });
  setView(VIEWS.includes(state.view) ? state.view : "workspace", { initial: true });
  capture.refreshCount();
  capture.syncQueue();
}

async function submitLogin(event) {
  event.preventDefault();
  const button = $("#login-submit");
  const input = $("#login-password");
  button.disabled = true;
  $("#login-error").textContent = "";
  try {
    const csrf = await authRequest("/auth/csrf");
    const session = await authRequest("/auth/login", { method: "POST", headers: { "X-CSRF-Token": csrf.csrf_token }, body: JSON.stringify({ password: input.value }) });
    setCsrf(session.csrf_token);
    input.value = "";
    await showApp();
  } catch (error) {
    $("#login-error").textContent = error.message === "Invalid credentials" ? "Sign-in failed. Check your password and try again." : error.message;
  } finally {
    button.disabled = false;
  }
}

async function signOut() {
  try {
    await request("/auth/logout", { method: "POST" });
  } catch { /* already signed out */ }
  setCsrf("");
  showLogin();
}

async function loadAiStatus() {
  try {
    const status = await request("/ai/status");
    applyAi(status);
  } catch { /* offline: leave AI disabled */ }
}

function applyAi(status) {
  state.ai = { enabled: Boolean(status.enabled), reason: status.reason || "", label: status.label || "AI", model: status.model, backup: status.backup || null };
  for (const button of $$("[data-needs-ai]")) {
    button.disabled = !state.ai.enabled;
    button.title = state.ai.enabled ? `${state.ai.label} · ${state.ai.model}` : `AI is off: ${state.ai.reason}`;
  }
  // Every AI entry point also has a manual path, so these stay usable when AI is off.
  const empty = $("#empty-generate");
  if (empty) empty.textContent = state.ai.enabled ? "✦ Generate with AI" : "✎ Build from an outline";
  emit("ai-status-applied");
}

// ---------------------------------------------------------------- data
let refreshing = null;
async function refresh({ initial = false } = {}) {
  if (refreshing) return refreshing;
  refreshing = (async () => {
    try {
      const [roots, dependencies] = await Promise.all([request(`/nodes?aggregation=${state.mode}`), request("/dependencies")]);
      const keepSelection = state.selectedId;
      const previousProject = state.projectId;
      setRoots(roots);
      state.dependencies = dependencies;
      recompute();
      state.loaded = true;
      setTreeStatus(null);
      if (!node(state.projectId)) state.projectId = projects()[0]?.id || inbox()?.id || null;
      if (state.selectedId && !node(state.selectedId)) state.selectedId = null;
      if (!state.selectedId || projectOf(state.selectedId) !== state.projectId) state.selectedId = keepSelection && node(keepSelection) && projectOf(keepSelection) === state.projectId ? keepSelection : state.projectId;
      if (initial) tree.loadCollapsed();
      renderProjects();
      tree.scheduleRender();
      if (initial) panel.renderPanel(); else panel.refreshPanel();
      if (state.workspaceMode === "outline") views.renderOutline();
      // The open project can change here (it was deleted, or undone): refresh its summary strip too.
      if (!initial && state.projectId !== previousProject) views.loadResume();
      emit("tree-loaded");
      updateStats();
    } catch (error) {
      if (error.status !== 401) {
        if (state.loaded) toast(error.message); else setTreeStatus(error.status ? error.message : "Check your connection, then try again.");
      }
    } finally {
      refreshing = null;
    }
  })();
  return refreshing;
}

/** Loading skeleton until the first load, an error card with Retry if it fails, nothing after. */
function setTreeStatus(message) {
  const box = $("#tree-status");
  if (!box) return;
  if (message === null) { box.classList.add("hidden"); return; }
  box.classList.remove("hidden");
  box.classList.toggle("failed", Boolean(message));
  box.innerHTML = message
    ? `<p class="eyebrow">COULD NOT LOAD</p><h2>Your projects did not load</h2><p class="muted">${escapeHtml(message)}</p><div class="row"><button type="button" class="button primary" data-retry-load>Try again</button></div>`
    : '<div class="skeleton-tree" aria-hidden="true"><span></span><span></span><span></span><span></span><span></span></div><p class="muted small">Loading your projects…</p>';
}

async function updateStats() {
  try {
    const agenda = await request(`/agenda?${dayParams()}`);
    $("#header-stats").innerHTML = `<span title="Completed this week"><b>${agenda.stats.completed_this_week ?? 0}</b> done this week</span><span title="Days in a row with a completion"><b>${agenda.stats.streak_days ?? 0}</b>-day streak</span>${agenda.overdue?.length ? `<span class="overdue"><b>${agenda.overdue.length}</b> overdue</span>` : ""}`;
  } catch { /* stats are optional */ }
}

// ---------------------------------------------------------------- projects
function renderProjects() {
  const select = $("#project-select");
  const list = projects();
  const box = inbox();
  select.innerHTML = list.map((project) => `<option value="${escapeHtml(project.id)}"${project.id === state.projectId ? " selected" : ""}>${escapeHtml(project.title)} · ${pct(state.progress.get(project.id))}</option>`).join("")
    + (box ? `<option value="${escapeHtml(box.id)}"${box.id === state.projectId ? " selected" : ""}>📥 Inbox (${box.children.length})</option>` : "")
    + (list.length || box ? "" : '<option value="">No projects yet</option>');
  const project = node(state.projectId);
  updateInboxBadge();
  document.title = project ? `${project.title} · DISCLOSURE` : "DISCLOSURE";
}

/** Entries waiting to be organized, plus captured tasks that have no project yet. */
function updateInboxBadge() {
  const unfiled = (inbox()?.children || []).filter((item) => !DONE_STATUSES.has(item.status)).length;
  const count = state.inboxCount + unfiled + capture.queue.items().length;
  $("#inbox-badge").textContent = count ? String(count) : "";
  $("#inbox-badge").classList.toggle("hidden", !count);
  $("#inbox-button").setAttribute("aria-label", count ? `Open the Inbox, ${count} to organize` : "Open the Inbox");
}

function openProject(id, { keepSelection = false } = {}) {
  if (!node(id)) return;
  const changed = state.projectId !== id;
  state.projectId = id;
  savePref("disclosure-project", id);
  if (!keepSelection) state.selectedId = id;
  if (changed) {
    tree.loadCollapsed();
    tree.view.fitPending = true;
    tree.setQuery($("#tree-search").value);
  }
  renderProjects();
  tree.scheduleRender();
  panel.renderPanel();
  if (state.workspaceMode === "outline") views.renderOutline();
  views.loadResume();
}

function stepProject(direction) {
  const list = [...projects(), ...(inbox() ? [inbox()] : [])];
  if (!list.length) return;
  const index = list.findIndex((project) => project.id === state.projectId);
  openProject(list[(index + direction + list.length) % list.length].id);
}

async function newProject() {
  const title = prompt("Name the new project:");
  if (!title?.trim()) return;
  try {
    const created = await request("/nodes", { method: "POST", body: { title: title.trim(), parent_id: null, node_type: "project" } });
    await refresh();
    openProject(created.id);
    setView("workspace");
    toast("Project created. Press N to add its first phase, or use ✦ Generate to plan it with AI.");
  } catch (error) {
    toast(error.message);
  }
}

// ---------------------------------------------------------------- views
function setView(name, { initial = false } = {}) {
  if (!VIEWS.includes(name)) return;
  state.view = name;
  savePref("disclosure-view-v2", name);
  for (const button of $$("[data-view]")) {
    const active = button.dataset.view === name;
    button.classList.toggle("active", active);
    button.setAttribute("aria-current", active ? "page" : "false");
  }
  $("#workspace").classList.toggle("hidden", name !== "workspace");
  $("#inbox-button").classList.toggle("active", name === "inbox");
  for (const view of ["today", "week", "journal", "inbox"]) $(`#view-${view}`).classList.toggle("hidden", name !== view);
  $("#views").classList.toggle("hidden", name === "workspace");
  if (name === "workspace") {
    applyWorkspaceMode();
    views.loadResume();
    if (!initial) tree.scheduleRender();
  }
  if (name === "today") views.renderToday();
  if (name === "week") views.renderWeek();
  if (name === "journal") views.renderJournal();
  if (name === "inbox") inboxView.renderInbox();
}

function applyWorkspaceMode() {
  const outline = state.workspaceMode === "outline";
  $("#tree-container").classList.toggle("hidden", outline);
  $("#outline-view").classList.toggle("hidden", !outline);
  $("#mode-toggle").textContent = outline ? "◇ Tree" : "☰ Outline";
  $("#mode-toggle").setAttribute("aria-pressed", String(outline));
  $$(".tree-only").forEach((element) => element.classList.toggle("hidden", outline));
  if (outline) views.renderOutline(); else tree.scheduleRender();
}

function toggleWorkspaceMode() {
  state.workspaceMode = state.workspaceMode === "outline" ? "tree" : "outline";
  savePref("disclosure-workspace-mode", state.workspaceMode);
  applyWorkspaceMode();
}

function applyTheme() {
  const dark = state.theme === "dark" || (state.theme === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  $('meta[name="theme-color"]')?.setAttribute("content", dark ? "#0f1115" : "#f6f7f9");
  tree.scheduleRender();
}

// ---------------------------------------------------------------- open a node from anywhere
async function openNode({ projectId, nodeId, sync = false, focus = false, fit = false, stay = false }) {
  if (sync || !node(nodeId)) await refresh();
  if (!node(nodeId)) { toast("That block no longer exists"); return; }
  const project = projectId && node(projectId) && !parentId(projectId) ? projectId : projectOf(nodeId);
  if (project !== state.projectId) openProject(project, { keepSelection: true });
  if (fit) tree.view.fitPending = true;
  if (state.view !== "workspace" && !stay) setView("workspace");
  tree.select(nodeId);
  if (state.workspaceMode === "outline") views.renderOutline();
  if (focus) views.openFocus(nodeId);
}

// ---------------------------------------------------------------- keyboard navigation in the tree
function moveSelection(key) {
  const id = state.selectedId;
  const item = node(id);
  if (!item) { tree.select(state.projectId); return; }
  const order = state.workspaceMode === "outline" ? outlineOrder() : tree.visibleOrder();
  const parent = parentId(id);
  if (state.workspaceMode === "outline" && (key === "ArrowUp" || key === "ArrowDown")) {
    const index = order.indexOf(id);
    const next = order[index + (key === "ArrowDown" ? 1 : -1)];
    if (next) tree.select(next, { center: false });
    views.renderOutline();
    $(`[data-row="${CSS.escape(state.selectedId)}"]`)?.scrollIntoView({ block: "nearest" });
    return;
  }
  if (key === "ArrowRight") {
    if (item.children.length && tree.isCollapsed(id)) tree.toggleCollapse(id, false);
    else if (item.children.length) tree.select(item.children[0].id);
  } else if (key === "ArrowLeft") {
    if (item.children.length && !tree.isCollapsed(id)) tree.toggleCollapse(id, true);
    else if (parent) tree.select(parent);
  } else if (key === "ArrowDown" || key === "ArrowUp") {
    const siblings = parent ? node(parent).children : [];
    const index = siblings.indexOf(item);
    const next = siblings[index + (key === "ArrowDown" ? 1 : -1)];
    if (next) tree.select(next.id);
    else {
      // Jump to the visually adjacent block in the tree order.
      const position = order.indexOf(id);
      const target = order[position + (key === "ArrowDown" ? 1 : -1)];
      if (target) tree.select(target);
    }
  }
}

function outlineOrder() {
  return $$("[data-row]").map((row) => row.dataset.row);
}

let pendingG = 0;
function onKeydown(event) {
  const key = event.key;
  if ($("#app").classList.contains("hidden")) return; // signed out
  const mod = event.ctrlKey || event.metaKey;
  if ((mod && key.toLowerCase() === "k") || (mod && event.shiftKey && event.code === "Space")) { event.preventDefault(); if (!event.repeat) capture.openCapture(); return; }
  if ((event.ctrlKey || event.metaKey) && key.toLowerCase() === "z" && !isTyping(event.target)) { event.preventDefault(); undoLatest(); return; }
  if (document.querySelector("dialog[open]")) return;
  if (key === "Escape" && state.focusId) { views.closeFocus(); return; }
  if (isTyping(event.target) || event.ctrlKey || event.metaKey || event.altKey) {
    if (key === "Escape" && event.target.id === "tree-search") { event.target.value = ""; tree.setQuery(""); event.target.blur(); }
    return;
  }
  if (state.focusId) return;
  if (Date.now() - pendingG < 900) {
    pendingG = 0;
    const target = { t: "today", w: "week", j: "journal", i: "inbox", p: "workspace" }[key.toLowerCase()];
    if (target) { event.preventDefault(); setView(target); }
    return;
  }
  const lower = key.length === 1 ? key.toLowerCase() : key;
  if (lower === "g") { pendingG = Date.now(); return; }
  if (lower === "?") { dialogs.openShortcuts(); return; }
  if (lower === "q") { event.preventDefault(); capture.openCapture(); return; }
  if (state.view !== "workspace") return;
  const id = state.selectedId;
  const handled = () => event.preventDefault();
  // Structural keys act on the tree only when focus is not on another control.
  const inTree = event.target === document.body || Boolean(event.target.closest?.("#tree-svg, #outline-view .outline-row"));
  if (!inTree && ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Enter", "Tab", " ", "Delete", "Backspace"].includes(lower)) return;
  switch (lower) {
    case "ArrowUp": case "ArrowDown": case "ArrowLeft": case "ArrowRight": handled(); moveSelection(key); break;
    case "Enter": if (id && parentId(id)) { handled(); tree.startAdd(parentId(id), id); } else if (id) { handled(); tree.startAdd(id); } break;
    case "Tab": if (id) { handled(); tree.startAdd(id); } break;
    case "n": if (id) { handled(); tree.startAdd(id); } break;
    case "s": if (id && parentId(id)) { handled(); tree.startAdd(parentId(id), id); } break;
    case "e": case "F2": if (id) { handled(); if (state.workspaceMode === "tree") tree.startRename(id); else panelTitle(); } break;
    case "c": case "x": if (id) { handled(); tree.toggleComplete(id); } break;
    case " ": if (id) { handled(); if (state.workspaceMode === "outline") tree.toggleComplete(id); else tree.toggleCollapse(id); } break;
    case "Delete": case "Backspace": if (id) { handled(); tree.deleteNode(id); } break;
    case "f": if (id) { handled(); views.openFocus(id); } break;
    case "t": if (id && parentId(id)) { handled(); views.planToday(id); } break;
    case "b": if (id) { handled(); panel.setTab("assist"); requestAnimationFrame(() => (state.ai.enabled ? $('[data-assist="breakdown"]') : $("#manual-subtasks"))?.[state.ai.enabled ? "click" : "focus"]()); } break;
    case "/": handled(); $("#tree-search").focus(); break;
    case "0": handled(); tree.fit(); break;
    case "+": case "=": handled(); tree.zoomBy(1.2); break;
    case "-": handled(); tree.zoomBy(1 / 1.2); break;
    case "[": handled(); stepProject(-1); break;
    case "]": handled(); stepProject(1); break;
    case "l": handled(); toggleWorkspaceMode(); break;
    case "1": case "2": case "3": case "4": handled(); panel.setTab(["overview", "dependencies", "activity", "assist"][Number(lower) - 1]); break;
    default: break;
  }
}

function panelTitle() {
  const input = $(".title-input");
  input?.focus();
  input?.select();
}

// ---------------------------------------------------------------- wiring
function install() {
  $("#login-form").addEventListener("submit", submitLogin);
  tree.install();
  panel.install();
  views.install();
  dialogs.install();
  capture.install();
  inboxView.install();

  document.addEventListener("keydown", onKeydown);
  $("#project-select").addEventListener("change", (event) => { openProject(event.target.value); setView("workspace"); });
  $("#inbox-button").addEventListener("click", () => setView("inbox"));
  $$("[data-view]").forEach((button) => button.addEventListener("click", () => setView(button.dataset.view)));
  $("#nav-capture").addEventListener("click", () => capture.openCapture());
  $("#header-capture").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = $("#header-capture-input");
    const text = input.value;
    if (!text.trim()) { capture.openCapture(); return; }
    input.value = "";
    input.blur();
    capture.saveEntry(text);
  });
  $("#header-capture-input").addEventListener("keydown", (event) => { if (event.key === "Escape") event.target.blur(); });
  $("#tree-status").addEventListener("click", (event) => {
    if (!event.target.closest("[data-retry-load]")) return;
    setTreeStatus("");
    refresh({ initial: true });
  });
  $("#generate-button").addEventListener("click", () => dialogs.openGenerate());
  $("#new-project-button").addEventListener("click", newProject);
  $("#empty-generate").addEventListener("click", () => dialogs.openGenerate());
  $("#empty-new").addEventListener("click", newProject);
  $("#mode-toggle").addEventListener("click", toggleWorkspaceMode);

  let searchTimer;
  $("#tree-search").addEventListener("input", (event) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => tree.setQuery(event.target.value), 160);
  });
  $("#tree-search").addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); tree.nextMatch(event.shiftKey ? -1 : 1); }
  });

  $("#tree-tools").addEventListener("click", (event) => {
    const action = event.target.closest("button")?.dataset.tool;
    if (action === "zoom-in") tree.zoomBy(1.2);
    if (action === "zoom-out") tree.zoomBy(1 / 1.2);
    if (action === "fit") tree.fit();
    if (action === "collapse") tree.setAllCollapsed("all");
    if (action === "expand") tree.setAllCollapsed(false);
    if (action === "deps") {
      tree.view.showAllDeps = !tree.view.showAllDeps;
      event.target.closest("button").setAttribute("aria-pressed", String(tree.view.showAllDeps));
      tree.scheduleRender();
    }
    if (action === "plan-branch" && state.selectedId) dialogs.openGenerate({ parentId: state.selectedId });
  });

  const menu = $("#more-menu");
  $("#more-button").addEventListener("click", (event) => {
    event.stopPropagation();
    menu.classList.toggle("hidden");
    $("#more-button").setAttribute("aria-expanded", String(!menu.classList.contains("hidden")));
  });
  document.addEventListener("click", (event) => { if (!event.target.closest("#more-menu")) menu.classList.add("hidden"); });
  menu.addEventListener("click", (event) => {
    if (event.target.closest("a")) { menu.classList.add("hidden"); return; }
    const action = event.target.closest("[data-menu]")?.dataset.menu;
    if (!action) return;
    menu.classList.add("hidden");
    ({
      settings: dialogs.openSettings, ai: dialogs.openAiSettings, trash: dialogs.openTrash, export: dialogs.exportData,
      import: () => $("#import-input").click(), shortcuts: dialogs.openShortcuts, signout: signOut,
    })[action]?.();
  });

  $("#focus-overlay").addEventListener("keydown", (event) => { if (event.key === "Escape") views.closeFocus(); });

  on("unauthorized", () => { if (state.loaded) showLogin("Your session ended. Sign in again."); });
  on("sync", () => { if (!tree.view.editing && !tree.view.drag) refresh(); });
  on("sync-now", () => refresh());
  on("open-node", openNode);
  on("toggle-complete", (id) => tree.toggleComplete(id));
  on("add-child", (id) => { if (state.workspaceMode === "outline") toggleWorkspaceMode(); tree.startAdd(id); });
  on("add-sibling", (id) => { if (state.workspaceMode === "outline") toggleWorkspaceMode(); tree.startAdd(parentId(id), id); });
  on("delete-node", (id) => tree.deleteNode(id));
  on("focus-mode", (id) => views.openFocus(id));
  on("plan-today", (id) => views.planToday(id));
  on("selected", () => { if (state.workspaceMode === "outline") views.renderOutline(); });
  on("project-removed", () => { state.projectId = projects()[0]?.id || null; refresh(); });
  on("undo", (action) => undoLatest(action));
  on("open-inbox", () => setView("inbox"));
  on("inbox-count", updateInboxBadge);
  on("captures-changed", updateInboxBadge);
  on("theme", applyTheme);
  on("mode", () => refresh());
  on("ai-status", applyAi);
  on("changed", () => { renderProjects(); });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { if (state.theme === "system") applyTheme(); });
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && state.loaded) { refresh(); capture.syncQueue(); } });
}

install();
bootstrap();

export { CHILD_TYPE, typeOf };
