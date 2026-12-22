// Dialogs: AI tree generation (preview → edit → approve), quick capture,
// AI settings, workspace settings, recently deleted, export/import, shortcuts.
import {
  $, $$, STATUS_NAMES, TYPE_NAMES, currentProject, emit, escapeHtml, hours, localToday, node, on, projects, pushUndo,
  request, savePref, shortDate, state, toast, tzOffset,
} from "./core.js";
import { outlineStats, parseOutline } from "./outline.mjs";

const TYPES = ["phase", "milestone", "task", "subtask"];

// ================================================================ generate tree
const generator = { proposal: null, request: null, busy: false, mode: "ai" };

export function openGenerate({ parentId = null, mode = null } = {}) {
  const dialog = $("#generate-dialog");
  const form = $("#generate-form");
  generator.proposal = null;
  generator.request = null;
  generator.parentId = parentId;
  form.reset();
  form.elements.start_date.value = localToday();
  const parent = parentId ? node(parentId) : null;
  $("#generate-title-field").classList.toggle("hidden", Boolean(parent));
  if (parent) form.elements.description.value = parent.description || parent.title;
  showGenerateStep("form");
  // AI is the default when it is available; the outline is always there as the manual path.
  dialog.showModal();
  setGenerateMode(mode || (state.ai.enabled ? "ai" : "outline"));
}

function setGenerateMode(mode) {
  const form = $("#generate-form");
  const parent = generator.parentId ? node(generator.parentId) : null;
  generator.mode = mode === "ai" && state.ai.enabled ? "ai" : "outline";
  const ai = generator.mode === "ai";
  $$(".gen-modes [data-gen-mode]").forEach((button) => {
    const on = button.dataset.genMode === generator.mode;
    button.classList.toggle("on", on);
    button.setAttribute("aria-selected", String(on));
  });
  const aiTab = $('.gen-modes [data-gen-mode="ai"]');
  aiTab.disabled = !state.ai.enabled;
  aiTab.title = state.ai.enabled ? `${state.ai.label} · ${state.ai.model}` : `AI is off: ${state.ai.reason}`;
  $$(".gen-ai-only", form).forEach((element) => element.classList.toggle("hidden", !ai));
  $$(".gen-outline-only", form).forEach((element) => element.classList.toggle("hidden", ai));
  const off = $("#generate-ai-off");
  off.classList.toggle("hidden", state.ai.enabled);
  off.textContent = state.ai.enabled ? "" : `AI is unavailable (${state.ai.reason}). Write the plan as an outline instead; it gets the same preview and one-step save.`;
  $("#generate-heading").textContent = parent
    ? (ai ? `Plan “${parent.title}” with AI` : `Add an outline under “${parent.title}”`)
    : (ai ? "Generate a project with AI" : "Build a project from an outline");
  const submit = $("#generate-submit");
  submit.textContent = ai ? "✦ Generate tree" : "Preview tree";
  submit.classList.toggle("ai", ai);
  submit.classList.toggle("primary", !ai);
  $("#generate-provider").textContent = ai
    ? `Uses ${state.ai.label}${state.ai.backup ? `, with ${state.ai.backup} as backup` : ""}. Nothing is saved until you approve the preview.`
    : "No AI involved. Nothing is saved until you approve the preview.";
  (ai ? form.elements.description : form.elements.outline).focus();
}

function previewOutline() {
  const form = $("#generate-form");
  const { nodes, warnings } = parseOutline(form.elements.outline.value);
  if (!nodes.length) { toast("Write at least one line in the outline"); return; }
  const title = form.elements.title.value.trim();
  if (!generator.parentId && !title) { toast("Give the project a name"); form.elements.title.focus(); return; }
  const start = form.elements.start_date.value || null;
  const due = form.elements.due_date.value || null;
  if (start && due && start > due) { toast("The deadline is before the start date"); return; }
  generator.proposal = {
    project: { title, overview: "", objectives: [], risks: [] },
    nodes, stats: outlineStats(nodes), warnings, start_date: start, due_date: due,
    provider: null, source: "manual", parent_id: generator.parentId,
  };
  renderPreview();
  showGenerateStep("preview");
}

function showGenerateStep(step) {
  $("#generate-form").classList.toggle("hidden", step !== "form");
  $("#generate-preview").classList.toggle("hidden", step !== "preview");
  $("#generate-wait").classList.toggle("hidden", step !== "wait");
}

async function runGenerate(feedback = null) {
  const form = $("#generate-form");
  const body = generator.request && feedback !== null ? { ...generator.request, feedback } : {
    description: form.elements.description.value.trim(),
    title: form.elements.title.value.trim() || null,
    parent_id: generator.parentId,
    start_date: form.elements.start_date.value || null,
    due_date: form.elements.due_date.value || null,
    hours_per_week: form.elements.hours_per_week.value ? Number(form.elements.hours_per_week.value) : null,
    detail: form.elements.detail.value,
    today: localToday(),
    tz_offset: tzOffset(),
  };
  if (!body.description || body.description.length < 10) { toast("Describe the project in at least a sentence"); form.elements.description.focus(); return; }
  generator.request = { ...body, feedback: null };
  showGenerateStep("wait");
  $("#generate-wait-text").textContent = `✦ ${state.ai.label} is designing the execution tree… this can take 10–30 seconds.`;
  try {
    const proposal = await request("/ai/generate-tree", { method: "POST", body });
    generator.proposal = proposal;
    renderPreview();
    showGenerateStep("preview");
  } catch (error) {
    showGenerateStep(generator.proposal ? "preview" : "form");
    if (generator.proposal) { toast(error.message); return; }
    // The AI could not answer: keep what was typed and offer the manual path right there.
    const off = $("#generate-ai-off");
    off.classList.remove("hidden");
    off.innerHTML = `${escapeHtml(error.message)}. <button type="button" class="text-link" data-gen-switch="outline">Write it as an outline instead</button>`;
  }
}

function renderPreview() {
  const proposal = generator.proposal;
  const parent = generator.parentId ? node(generator.parentId) : null;
  const titles = new Map();
  const walk = (nodes) => { for (const item of nodes) { titles.set(item.ref, item.title); walk(item.children); } };
  walk(proposal.nodes);
  const stats = proposal.stats;
  $("#preview-summary").innerHTML = `
    ${parent ? `<p class="eyebrow">NEW BLOCKS UNDER “${escapeHtml(parent.title.toUpperCase())}”</p>` : '<p class="eyebrow">NEW PROJECT · NOTHING SAVED YET</p>'}
    ${parent ? "" : `<input id="preview-title" class="preview-title" value="${escapeHtml(proposal.project.title)}" maxlength="300" aria-label="Project title">`}
    <p class="muted">${escapeHtml(proposal.project.overview || "")}</p>
    ${proposal.project.objectives?.length ? `<details open><summary>Objectives</summary><ul>${proposal.project.objectives.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul></details>` : ""}
    <div class="preview-stats">${Object.entries(stats.by_type).map(([type, count]) => `<span class="type-chip type-${type}">${count} ${escapeHtml(TYPE_NAMES[type] || type)}${count === 1 ? "" : "s"}</span>`).join("")}<span class="pill">${stats.dependencies} dependencies</span>${stats.estimate_hours ? `<span class="pill">${hours(Math.round(stats.estimate_hours))} estimated</span>` : ""}${proposal.due_date ? `<span class="pill">${escapeHtml(shortDate(proposal.start_date))} → ${escapeHtml(shortDate(proposal.due_date))}</span>` : ""}</div>
    ${proposal.warnings?.length ? `<details class="warnings"><summary>${proposal.warnings.length} automatic fix${proposal.warnings.length === 1 ? "" : "es"} applied</summary><ul>${proposal.warnings.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul></details>` : ""}
    ${proposal.project.risks?.length ? `<details><summary>Risks</summary><ul>${proposal.project.risks.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul></details>` : ""}`;
  const rows = [];
  const stack = proposal.nodes.map((item) => [item, 0]).reverse();
  while (stack.length) {
    const [item, depth] = stack.pop();
    rows.push(`<li class="preview-row depth-${Math.min(depth, 8)}" data-ref="${escapeHtml(item.ref)}">
      <input type="checkbox" data-include="${escapeHtml(item.ref)}" checked aria-label="Include ${escapeHtml(item.title)}">
      <select data-type="${escapeHtml(item.ref)}" aria-label="Type">${TYPES.map((type) => `<option value="${type}"${item.type === type ? " selected" : ""}>${TYPE_NAMES[type]}</option>`).join("")}</select>
      <input class="preview-node-title" data-title="${escapeHtml(item.ref)}" value="${escapeHtml(item.title)}" maxlength="300" aria-label="Title">
      <span class="preview-meta">${item.priority >= 4 ? `<span class="pill prio-${item.priority}">P${item.priority}</span>` : ""}${item.estimate_hours ? `<span class="pill">${hours(item.estimate_hours)}</span>` : ""}${item.due_date ? `<span class="pill">${escapeHtml(shortDate(item.due_date))}</span>` : ""}${item.depends_on.length ? `<span class="pill dep" title="${escapeHtml(item.depends_on.map((ref) => titles.get(ref)).join(", "))}">needs ${item.depends_on.length}</span>` : ""}</span>
      ${item.description ? `<small class="preview-desc">${escapeHtml(item.description)}</small>` : ""}
    </li>`);
    for (let index = item.children.length - 1; index >= 0; index -= 1) stack.push([item.children[index], depth + 1]);
  }
  $("#preview-tree").innerHTML = rows.join("");
  $("#preview-provider").textContent = `${proposal.source === "manual" ? "From your outline" : `Drafted by ${proposal.provider}`}. Untick anything you don't want; unticking a block drops its sub-blocks too.`;
  if (proposal.notice) toast(proposal.notice);
  $(".regenerate-row").classList.toggle("hidden", proposal.source === "manual");
}

function collectApproved() {
  const included = new Set($$("[data-include]").filter((box) => box.checked).map((box) => box.dataset.include));
  const edit = (item) => ({
    ref: item.ref,
    title: ($(`[data-title="${CSS.escape(item.ref)}"]`)?.value || item.title).trim() || item.title,
    description: item.description,
    type: $(`[data-type="${CSS.escape(item.ref)}"]`)?.value || item.type,
    priority: item.priority,
    estimate_hours: item.estimate_hours,
    due_date: item.due_date,
    depends_on: item.depends_on,
    children: item.children.filter((child) => included.has(child.ref)).map(edit),
  });
  const nodes = generator.proposal.nodes.filter((item) => included.has(item.ref)).map(edit);
  const kept = new Set();
  const gather = (items) => { for (const item of items) { kept.add(item.ref); gather(item.children); } };
  gather(nodes);
  const prune = (items) => { for (const item of items) { item.depends_on = item.depends_on.filter((ref) => kept.has(ref)); prune(item.children); } };
  prune(nodes);
  return nodes;
}

async function approveTree(button) {
  const nodes = collectApproved();
  if (!nodes.length) { toast("Tick at least one block"); return; }
  const proposal = generator.proposal;
  const body = generator.parentId
    ? { parent_id: generator.parentId, nodes, source: proposal.source === "manual" ? "manual" : "ai" }
    : { project: { title: $("#preview-title").value.trim() || proposal.project.title, description: [proposal.project.overview, ...(proposal.project.objectives || []).map((item) => `• ${item}`)].filter(Boolean).join("\n"), start_date: proposal.start_date, due_date: proposal.due_date }, nodes, source: proposal.source === "manual" ? "manual" : "ai" };
  button.disabled = true;
  try {
    const saved = await request("/trees/apply", { method: "POST", body });
    $("#generate-dialog").close();
    if (generator.parentId) {
      pushUndo(`${body.source === "manual" ? "Outline" : "AI plan"} (${saved.count} blocks)`, async () => {
        for (const id of saved.created) await request(`/nodes/${id}`, { method: "DELETE" }).catch(() => {});
        emit("sync-now");
      });
      emit("open-node", { projectId: saved.project_id, nodeId: generator.parentId, sync: true });
    } else {
      pushUndo(`${body.source === "manual" ? "Project" : "AI project"} “${body.project.title}”`, async () => {
        await request(`/nodes/${saved.root_id}`, { method: "DELETE" });
        emit("sync-now");
      });
      emit("open-node", { projectId: saved.project_id, nodeId: saved.root_id, sync: true, fit: true });
    }
    toast(`Saved ${saved.count} blocks and ${saved.dependencies} dependencies — Ctrl+Z to undo`);
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
}

// ================================================================ quick capture
const capture = { draft: null, response: null };

export function openCapture(prefill = "", { review = false } = {}) {
  const dialog = $("#capture-dialog");
  const form = $("#capture-form");
  form.reset();
  form.elements.text.value = prefill;
  capture.draft = null;
  $("#capture-review").classList.add("hidden");
  $("#capture-review").innerHTML = "";
  form.elements.use_ai.checked = state.ai.enabled && localStorage.getItem("disclosure-capture-ai") !== "off";
  form.elements.use_ai.disabled = !state.ai.enabled;
  $("#capture-ai-label").textContent = state.ai.enabled ? `Understand with ${state.ai.label}` : "AI off: offline parser";
  dialog.showModal();
  form.elements.text.focus();
  // From the header field: the text is already typed, so go straight to the review.
  if (review && prefill.trim()) draftCapture();
}

async function draftCapture() {
  const form = $("#capture-form");
  const text = form.elements.text.value.trim();
  if (!text) return;
  const useAi = form.elements.use_ai.checked;
  savePref("disclosure-capture-ai", useAi ? "on" : "off");
  const button = form.querySelector("[data-capture-draft]");
  button.disabled = true;
  button.textContent = useAi ? "✦ Reading…" : "Reading…";
  try {
    const project = currentProject();
    const response = await request("/ai/quick-task", { method: "POST", body: {
      text, use_ai: useAi, project_id: project && project.node_type !== "inbox" ? project.id : null,
      selected_id: state.selectedId && node(state.selectedId) ? state.selectedId : null, today: localToday(), tz_offset: tzOffset(),
    } });
    capture.response = response;
    capture.draft = { ...response.draft };
    renderCaptureReview();
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
    button.textContent = "Review ↵";
  }
}

function placeOptions(selected) {
  const options = ['<option value="">📥 Inbox (organize later)</option>'];
  for (const root of projects()) {
    const stack = [[root, 0]];
    while (stack.length) {
      const [item, depth] = stack.pop();
      if (depth > 3) continue;
      options.push(`<option value="${escapeHtml(item.id)}"${item.id === selected ? " selected" : ""}>${"\u00a0\u00a0".repeat(depth)}${depth ? "└ " : ""}${escapeHtml(item.title)}</option>`);
      for (let index = item.children.length - 1; index >= 0; index -= 1) if (item.children[index].children !== undefined) stack.push([item.children[index], depth + 1]);
    }
  }
  return options.join("");
}

function renderCaptureReview() {
  const box = $("#capture-review");
  const { response, draft } = capture;
  box.classList.remove("hidden");
  const clarify = response.needs_clarification;
  box.innerHTML = `
    ${response.notice ? `<p class="banner">${escapeHtml(response.notice)}</p>` : ""}
    ${clarify ? `<div class="banner ask"><strong>${escapeHtml(response.question || "Where should this go?")}</strong><div class="candidate-row">${response.candidates.map((candidate) => `<button type="button" class="chip-button" data-candidate="${escapeHtml(candidate.id)}">${escapeHtml(candidate.path)}</button>`).join("")}<button type="button" class="chip-button" data-candidate="">📥 Inbox</button></div></div>` : ""}
    <div class="capture-grid">
      <label class="wide"><span class="field-label">Title</span><input name="c_title" value="${escapeHtml(draft.title)}" maxlength="300"></label>
      <label class="wide"><span class="field-label">Where</span><select name="c_parent">${placeOptions(draft.parent_id)}</select></label>
      <label><span class="field-label">Priority</span><select name="c_priority">${[1, 2, 3, 4, 5].map((value) => `<option value="${value}"${draft.priority === value ? " selected" : ""}>P${value}${value === 5 ? " · urgent" : value === 1 ? " · low" : ""}</option>`).join("")}</select></label>
      <label><span class="field-label">Deadline</span><input type="date" name="c_due" value="${escapeHtml(draft.due_date || "")}"></label>
      <label><span class="field-label">Estimate (h)</span><input type="number" min="0" step="0.5" name="c_estimate" value="${draft.estimate_hours ?? ""}"></label>
      <label class="inline-check"><input type="checkbox" name="c_today"${draft.plan_today ? " checked" : ""}> Add to today's plan</label>
      ${draft.description ? `<label class="wide"><span class="field-label">Description</span><textarea name="c_description" rows="2">${escapeHtml(draft.description)}</textarea></label>` : ""}
      ${response.depends_on.length ? `<div class="wide"><span class="field-label">Needs first</span>${response.depends_on.map((item) => `<label class="inline-check"><input type="checkbox" name="c_dep" value="${escapeHtml(item.id)}" checked> ${escapeHtml(item.path)}</label>`).join("")}</div>` : ""}
    </div>
    <div class="dialog-actions"><span class="muted small">${response.source === "ai" ? `✦ Drafted by ${escapeHtml(response.provider)}` : "Offline parser"} · nothing is saved until you confirm</span><button type="button" class="button primary" data-capture-save>Save task</button></div>`;
  if (!clarify) box.querySelector("[data-capture-save]").focus();
}

async function saveCapture() {
  const box = $("#capture-review");
  const value = (name) => box.querySelector(`[name="${name}"]`);
  const title = value("c_title").value.trim();
  if (!title) { toast("Give the task a title"); return; }
  const parent = value("c_parent").value || null;
  const body = {
    title, parent_id: parent, priority: Number(value("c_priority").value), due_date: value("c_due").value || null,
    estimate_hours: value("c_estimate").value ? Number(value("c_estimate").value) : null,
    description: value("c_description")?.value.trim() || "",
    depends_on: $$('[name="c_dep"]', box).filter((input) => input.checked).map((input) => input.value),
    plan_date: value("c_today").checked ? localToday() : null,
    node_type: parent && node(parent) && ["task", "subtask"].includes(node(parent).node_type) ? "subtask" : "task",
    source: capture.response.source,
  };
  try {
    const saved = await request("/capture", { method: "POST", body });
    $("#capture-dialog").close();
    pushUndo(`Capture “${title}”`, async () => { await request(`/nodes/${saved.node.id}`, { method: "DELETE" }); emit("sync-now"); });
    emit("captured", saved);
    toast(parent ? `Added “${title}” to ${node(parent)?.title || "the project"}` : `Added “${title}” to the Inbox`, {
      label: "Show", run: () => emit("open-node", { projectId: saved.project_id, nodeId: saved.node.id }),
    });
  } catch (error) {
    toast(error.message);
  }
}

// ================================================================ AI settings
const KEY_FIELDS = { groq: "groq_api_key", anthropic: "anthropic_api_key" };
let aiView = null;

export async function openAiSettings() {
  $("#ai-settings-result").textContent = "";
  $("#ai-settings-dialog").showModal();
  try { renderAiSettings(await request("/settings/ai")); } catch (error) { $("#ai-settings-status").textContent = error.message; }
}

function renderAiSettings(view) {
  aiView = view;
  const form = $("#ai-settings-form");
  form.elements.provider.value = view.provider;
  form.elements.model.value = view.model;
  const status = view.status;
  const box = $("#ai-settings-status");
  box.classList.toggle("active", status.enabled);
  box.textContent = status.enabled ? `● Active: ${status.label} · ${status.model}` : `○ AI is off: ${status.reason}`;
  updateModelPlaceholder();
  for (const [provider, field] of Object.entries(KEY_FIELDS)) {
    const info = view.keys[provider];
    let text = "Not set";
    if (info.source === "app") text = `Saved in app ${info.hint}`;
    else if (info.unreadable) text = "Saved key can't be read; paste it again";
    else if (info.source === "environment") text = "Set on the server";
    $(`#${provider}-key-state`).textContent = `· ${text}`;
    form.elements[field].value = "";
    form.querySelector(`[data-remove-key="${provider}"]`).classList.toggle("hidden", !(info.source === "app" || info.unreadable));
  }
}

function updateModelPlaceholder() {
  if (!aiView) return;
  const form = $("#ai-settings-form");
  const choice = form.elements.provider.value;
  const provider = choice === "groq" || choice === "anthropic" ? choice : aiView.status.provider;
  const fallback = aiView.defaults[provider];
  form.elements.model.placeholder = fallback ? `Default: ${fallback}` : "Provider default";
}

async function saveAiSettings(changes) {
  const view = await request("/settings/ai", { method: "PUT", body: changes });
  renderAiSettings(view);
  emit("ai-status", view.status);
  return view;
}

function pendingAiChanges() {
  const form = $("#ai-settings-form");
  const changes = { provider: form.elements.provider.value, model: form.elements.model.value.trim() };
  for (const field of Object.values(KEY_FIELDS)) {
    const value = form.elements[field].value.trim();
    if (value) changes[field] = value;
  }
  return changes;
}

function aiResult(message, kind = "") {
  const result = $("#ai-settings-result");
  result.textContent = message;
  result.className = `ai-result${kind ? ` ${kind}` : ""}`;
}

// ================================================================ settings
export function openSettings() {
  const form = $("#settings-form");
  form.elements.theme.value = state.theme;
  form.elements.mode.value = state.mode;
  $("#settings-dialog").showModal();
}

// ================================================================ trash
export async function openTrash() {
  const list = $("#trash-list");
  list.innerHTML = '<li class="muted">Loading…</li>';
  $("#trash-dialog").showModal();
  try {
    const items = await request("/trash");
    list.innerHTML = items.length ? items.map((item) => `<li><div><strong>${escapeHtml(item.title)}</strong><small>${item.was_project ? "Project" : "Block"} · ${item.node_count} block${item.node_count === 1 ? "" : "s"} · deleted ${escapeHtml(new Date(item.deleted_at).toLocaleString())}${!item.was_project && !item.parent_exists ? " · parent gone, restores as a project" : ""}</small></div><button type="button" class="button small" data-restore="${escapeHtml(item.event_id)}">Restore</button></li>`).join("") : '<li class="muted">Nothing deleted in the last 30 days.</li>';
  } catch (error) {
    list.innerHTML = `<li class="error">${escapeHtml(error.message)}</li>`;
  }
}

// ================================================================ export / import
export async function exportData() {
  try {
    const response = await fetch("/api/export", { credentials: "same-origin" });
    if (!response.ok) throw new Error(`Export failed (${response.status})`);
    const blob = await response.blob();
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `disclosure-export-${localToday()}.json`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 2000);
    toast("Export downloaded");
  } catch (error) {
    toast(error.message);
  }
}

async function importFile(file) {
  try {
    const data = JSON.parse(await file.text());
    const result = await request("/import", { method: "POST", body: data });
    toast(`Imported ${result.projects ?? 0} project${result.projects === 1 ? "" : "s"}, ${result.nodes_imported} blocks${result.journal_imported ? `, ${result.journal_imported} journal entries` : ""}`);
    emit("sync-now");
  } catch (error) {
    toast(error instanceof SyntaxError ? "That file isn't valid JSON" : error.message);
  }
}

// ================================================================ shortcuts
export const SHORTCUTS = [
  ["Workspace", [["↑ ↓ ← →", "Move through the tree"], ["Enter", "Add a sibling"], ["Tab", "Add a child"], ["N", "Add a child"], ["S", "Add a sibling"], ["E / F2", "Rename"], ["C / X", "Complete or reopen"], ["Delete", "Delete (with undo)"], ["Space", "Expand or collapse"], ["F", "Focus mode"], ["T", "Add to today's plan"], ["B", "Break into subtasks (AI, or manual tools)"]]],
  ["Navigate", [["/", "Search the tree"], ["0", "Fit tree to screen"], ["+ / −", "Zoom"], ["[ ]", "Previous / next project"], ["L", "Tree ↔ outline"], ["1 2 3 4", "Panel tabs"], ["G then T/W/J/P", "Today, Week, Journal, Projects"]]],
  ["Anywhere", [["Q", "Quick capture"], ["Ctrl+K", "Quick capture"], ["Ctrl+Z", "Undo"], ["Esc", "Close / exit focus"], ["?", "This help"]]],
];

export function openShortcuts() {
  $("#shortcuts-body").innerHTML = SHORTCUTS.map(([group, items]) => `<section><h3>${group}</h3><dl>${items.map(([keys, label]) => `<div><dt>${keys.split(" ").map((key) => (key === "/" || key === "then" ? key : `<kbd>${escapeHtml(key)}</kbd>`)).join(" ")}</dt><dd>${label}</dd></div>`).join("")}</dl></section>`).join("");
  $("#shortcuts-dialog").showModal();
}

// ================================================================ wiring
export function install() {
  $("#generate-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (generator.mode === "outline") previewOutline(); else runGenerate();
  });
  $("#generate-form").addEventListener("click", (event) => {
    const target = event.target.closest("[data-gen-mode], [data-gen-switch]");
    if (!target) return;
    if (target.dataset.genSwitch) $("#generate-ai-off").classList.add("hidden");
    setGenerateMode(target.dataset.genMode || target.dataset.genSwitch);
  });
  $("#generate-preview").addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.gen === "approve") approveTree(button);
    if (button.dataset.gen === "back") showGenerateStep("form");
    if (button.dataset.gen === "regenerate") runGenerate($("#regenerate-feedback").value.trim() || "Try a different structure.");
  });
  $("#preview-tree").addEventListener("change", (event) => {
    const box = event.target.closest("[data-include]");
    if (!box) return;
    const row = box.closest(".preview-row");
    const depth = Number(row.className.match(/depth-(\d+)/)[1]);
    let next = row.nextElementSibling;
    while (next && Number(next.className.match(/depth-(\d+)/)[1]) > depth) {
      next.querySelector("[data-include]").checked = box.checked;
      next.classList.toggle("excluded", !box.checked);
      next = next.nextElementSibling;
    }
    row.classList.toggle("excluded", !box.checked);
  });

  const captureForm = $("#capture-form");
  captureForm.addEventListener("submit", (event) => { event.preventDefault(); if (capture.draft && !$("#capture-review").classList.contains("hidden")) saveCapture(); else draftCapture(); });
  captureForm.addEventListener("input", (event) => { if (event.target.name === "text") { capture.draft = null; $("#capture-review").classList.add("hidden"); } });
  captureForm.querySelector("[data-capture-draft]").addEventListener("click", draftCapture);
  $("#capture-review").addEventListener("click", (event) => {
    if (event.target.closest("[data-capture-save]")) return saveCapture();
    const candidate = event.target.closest("[data-candidate]");
    if (candidate) {
      $('[name="c_parent"]', $("#capture-review")).value = candidate.dataset.candidate;
      candidate.closest(".banner").classList.add("answered");
      candidate.closest(".banner").innerHTML = `✓ ${candidate.dataset.candidate ? `Going to ${escapeHtml(candidate.textContent)}` : "Going to the Inbox"}`;
      $("[data-capture-save]").focus();
    }
  });
  $("#capture-review").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.target.matches("textarea, button")) { event.preventDefault(); saveCapture(); }
  });

  const aiForm = $("#ai-settings-form");
  aiForm.elements.provider.addEventListener("change", updateModelPlaceholder);
  aiForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    aiResult("Saving…");
    try { await saveAiSettings(pendingAiChanges()); aiResult("Saved.", "success"); } catch (error) { aiResult(error.message, "error"); }
  });
  $("#test-ai-settings").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    aiResult("Saving and contacting the provider…");
    try {
      const view = await saveAiSettings(pendingAiChanges());
      if (!view.status.enabled) { aiResult(`Saved, but AI is off: ${view.status.reason}`, "error"); return; }
      const result = await request("/settings/ai/test", { method: "POST" });
      aiResult(`✓ Connected to ${result.provider} · ${result.model} in ${result.latency_ms} ms`, "success");
    } catch (error) {
      aiResult(error.message, "error");
    } finally {
      button.disabled = false;
    }
  });
  aiForm.addEventListener("click", async (event) => {
    const provider = event.target.closest("[data-remove-key]")?.dataset.removeKey;
    if (!provider) return;
    const name = provider === "groq" ? "Groq" : "Anthropic";
    if (!confirm(`Remove the saved ${name} API key from DISCLOSURE?`)) return;
    try { await saveAiSettings({ [KEY_FIELDS[provider]]: null }); aiResult(`${name} key removed.`, "success"); } catch (error) { aiResult(error.message, "error"); }
  });

  $("#settings-form").addEventListener("change", (event) => {
    const field = event.target.name;
    if (field === "theme") { state.theme = event.target.value; savePref("disclosure-theme", state.theme); emit("theme"); }
    if (field === "mode") { state.mode = event.target.value; savePref("disclosure-progress-mode", state.mode); emit("mode"); }
  });

  $("#trash-list").addEventListener("click", async (event) => {
    const id = event.target.closest("[data-restore]")?.dataset.restore;
    if (!id) return;
    try {
      const restored = await request(`/trash/${id}/restore`, { method: "POST" });
      toast(`Restored ${restored.nodes_restored} block${restored.nodes_restored === 1 ? "" : "s"}`);
      $("#trash-dialog").close();
      emit("open-node", { projectId: restored.project_id, nodeId: restored.id, sync: true });
    } catch (error) {
      toast(error.message);
    }
  });

  $("#import-input").addEventListener("change", (event) => {
    const file = event.target.files[0];
    event.target.value = "";
    if (file) importFile(file);
  });

  $$("dialog").forEach((dialog) => {
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
      if (event.target.closest("[data-close]")) dialog.close();
    });
  });

  on("open-ai-settings", openAiSettings);
  void STATUS_NAMES;
}
