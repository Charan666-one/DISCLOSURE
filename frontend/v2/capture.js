// Quick capture: one input, Enter, done. The text is stored first; sorting it
// out (offline rules, or AI in the background) happens afterwards and only ever
// ends in a suggestion that the user approves.
import {
  $, $$, DONE_STATUSES, currentProject, emit, escapeHtml, localToday, node, on, projects, pushUndo, relativeTime,
  request, savePref, shortDate, state, subtree, toast, tzOffset,
} from "./core.js";
import { createQueue } from "./capture-queue.mjs";
import { openGenerate } from "./dialogs.js";

export const KIND_NAMES = { task: "Task", idea: "Idea", completed: "Completed", blocker: "Blocker", note: "Note" };
const clip = (text, length = 42) => (text.length > length ? `${text.slice(0, length - 1).trimEnd()}…` : text);
const mac = /Mac|iPhone|iPad/.test(globalThis.navigator?.platform || "");
export const CAPTURE_KEYS = mac ? "⌘ ⇧ Space" : "Ctrl ⇧ Space";

export const queue = createQueue({
  storage: {
    getItem: (key) => localStorage.getItem(key),
    setItem: (key, value) => localStorage.setItem(key, value),
  },
  send: (entry) => {
    const { error, ...body } = entry;
    return request("/captures", { method: "POST", body });
  },
  onChange: () => emit("captures-changed", { queue: true }),
});

// ---------------------------------------------------------------- saving
function newId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  return [...crypto.getRandomValues(new Uint8Array(16))].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

const aiWanted = () => state.ai.enabled && localStorage.getItem("disclosure-capture-ai") !== "off";

/** Save an entry. Returns at once; everything after the local write runs in the background. */
export async function saveEntry(text, kind = null) {
  const project = currentProject();
  const id = newId();
  const result = await queue.add({
    id, text, kind, project_id: project && project.node_type !== "inbox" ? project.id : null,
    captured_at: new Date().toISOString(), today: localToday(), tz_offset: tzOffset(),
  });
  if (!result) {
    const refused = queue.items().find((entry) => entry.id === id)?.error;
    toast(refused ? `Kept on this device: ${refused}` : "Saved on this device. It will sync when the connection is back.");
    return;
  }
  setCount(result.inbox_count);
  emit("captures-changed");
  if (result.duplicate) { toast("Already captured a moment ago"); return; }
  const capture = result.capture;
  const useAi = result.needs_ai && aiWanted();
  toast(`Saved · ${KIND_NAMES[capture.kind]}${useAi ? " · ✦ reading it" : ""}`, useAi ? null : suggestionButton(capture));
  if (useAi) interpretEntry(capture.id, { background: true });
}

/** Ask the AI about a saved entry. Its answer is a suggestion; a failure changes nothing. */
export async function interpretEntry(id, { background = false } = {}) {
  try {
    const { capture, notice } = await request(`/captures/${id}/interpret`, { method: "POST" });
    emit("captures-changed");
    if (notice) { if (!background) toast(`${notice}. Your entry is safe in the Inbox.`); return; }
    if (capture.state !== "inbox" || capture.deleted) return;
    const button = suggestionButton(capture);
    toast(button ? `✦ ${clip(capture.text, 48)}` : `✦ ${capture.proposal?.question || "No matching block. It is in the Inbox."}`,
      button || { label: "Open Inbox", run: () => emit("open-inbox") });
  } catch (error) {
    if (!background) toast(error.message);
  }
}

// ---------------------------------------------------------------- suggestions
/** What accepting the proposal would do, in words. Empty when there is nothing to accept. */
export function suggestionLabel(capture) {
  const proposal = capture.proposal;
  if (!proposal) return "";
  const target = clip(proposal.node?.title || "", 32);
  const parent = clip(proposal.parent?.title || "", 32);
  const details = [proposal.due_date && `due ${shortDate(proposal.due_date)}`, proposal.priority !== 3 && `P${proposal.priority}`,
    proposal.estimate_hours && `${proposal.estimate_hours}h`].filter(Boolean).join(", ");
  switch (proposal.action) {
    case "complete_node": return `Mark “${target}” completed`;
    case "block_node": return `Mark “${target}” blocked`;
    case "update_node": return `Update “${target}”: ${details}`;
    case "link": return `Link to “${target}”`;
    case "journal": return `${capture.kind === "blocker" ? "Record blocker on" : capture.kind === "completed" ? "Record progress on" : "Add to the journal of"} “${target}”`;
    case "create_task": return parent ? `Add task to “${parent}”` : "";
    case "plan": return parent ? `Plan it under “${parent}”` : "Plan it as a project";
    default: return "";
  }
}

function suggestionButton(capture) {
  const label = suggestionLabel(capture);
  return label ? { label, run: () => acceptSuggestion(capture) } : null;
}

export function acceptSuggestion(capture) {
  const proposal = capture.proposal;
  if (proposal.action === "plan") return planEntry(capture);
  if (proposal.action === "create_task") return createTask(capture, proposal.parent_id);
  const body = { action: proposal.action, node_id: proposal.node_id };
  if (proposal.action === "update_node") {
    if (proposal.due_date) body.due_date = proposal.due_date;
    if (proposal.priority !== 3) body.priority = proposal.priority;
    if (proposal.estimate_hours) body.estimate_hours = proposal.estimate_hours;
  }
  return applyEntry(capture, body);
}

/** A large goal goes through the existing plan → preview → approve dialog. */
export function planEntry(capture) {
  const parentId = capture.proposal?.action === "plan" ? capture.proposal.parent_id : null;
  openGenerate({ parentId, description: capture.text, title: capture.proposal?.title || "", captureId: capture.id });
}

export function createTask(capture, parentId) {
  const proposal = capture.proposal || {};
  const parent = parentId ? node(parentId) : null;
  return applyEntry(capture, { action: "create_task", task: {
    title: proposal.title || capture.text.slice(0, 300), description: proposal.description || "", parent_id: parentId || null,
    priority: proposal.priority || 3, due_date: proposal.due_date || null, estimate_hours: proposal.estimate_hours ?? null,
    tags: (proposal.tags || []).slice(0, 20),
    node_type: ["task", "subtask"].includes(parent?.node_type) ? "subtask" : "task",
    source: proposal.source === "ai" ? "ai" : "rules",
  } });
}

export async function applyEntry(capture, body) {
  if (body.action === "complete_node") {
    const open = node(body.node_id) ? subtree(body.node_id).slice(1).filter((item) => !DONE_STATUSES.has(item.status)).length : 0;
    if (open) body.cascade = confirm(`“${node(body.node_id).title}” has ${open} open sub-blocks. Complete them too?\n\nOK completes everything; Cancel completes only this block.`);
  }
  try {
    const result = await request(`/captures/${capture.id}/apply`, { method: "POST", body });
    setCount(result.inbox_count);
    const action = pushUndo(`Organize “${clip(capture.text)}”`, () => reopenEntries([capture.id]));
    emit("captures-changed");
    if (body.action !== "archive") emit("sync-now");
    const place = result.capture.node;
    toast({
      create_task: `Added to ${place?.path.split(" / ").at(-2) || "the project"}`, complete_node: `Completed “${place?.title}”`,
      block_node: `“${place?.title}” is blocked`, update_node: `Updated “${place?.title}”`, link: `Linked to “${place?.title}”`,
      journal: `Added to the journal of “${place?.title}”`, archive: "Archived",
    }[body.action], { label: "Undo", run: () => emit("undo", action) });
    return result.capture;
  } catch (error) {
    toast(error.message);
    emit("captures-changed");
    return null;
  }
}

/** Undo: entries go back to the Inbox and whatever filing them changed is reverted. */
export async function reopenEntries(ids) {
  const result = await request("/captures/bulk", { method: "POST", body: { ids, op: "reopen" } });
  setCount(result.inbox_count);
  emit("captures-changed");
  emit("sync-now");
}

export async function deleteEntries(ids) {
  const result = await request("/captures/bulk", { method: "POST", body: { ids, op: "delete" } });
  setCount(result.inbox_count);
  const action = pushUndo(ids.length === 1 ? "Delete entry" : `Delete ${ids.length} entries`, () => reopenEntries(ids));
  emit("captures-changed");
  toast(ids.length === 1 ? "Entry deleted" : `${ids.length} entries deleted`, { label: "Undo", run: () => emit("undo", action) });
}

function setCount(count) {
  state.inboxCount = count;
  emit("inbox-count");
}

// ---------------------------------------------------------------- dialog
const detail = { response: null, draft: null, id: null };
let chosenKind = null;

export function openCapture(prefill = "") {
  const dialog = $("#capture-dialog");
  const form = $("#capture-form");
  const input = form.elements.text;
  if (!dialog.open) {
    // Whatever was typed and not saved last time is still there.
    if (prefill) input.value = prefill;
    hideDetails();
    form.elements.use_ai.checked = aiWanted();
    $("#capture-ai").classList.toggle("hidden", !state.ai.enabled);
    $("#capture-ai-label").textContent = `Let ${state.ai.label} read entries the offline rules can't place`;
    dialog.showModal();
    loadRecent();
  }
  input.focus();
  input.select();
}

function setKind(kind) {
  chosenKind = kind;
  $$("[data-capture-kind]").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.captureKind === kind)));
}

function submitCapture() {
  const input = $("#capture-form").elements.text;
  const text = input.value;
  if (!text.trim()) { input.focus(); return; }
  const kind = chosenKind;
  input.value = "";
  setKind(null);
  $("#capture-dialog").close();
  saveEntry(text, kind);
}

async function loadRecent() {
  const list = $("#capture-recent");
  const waiting = queue.items().slice(-3).reverse().map((entry) => ({ ...entry, waiting: true }));
  let recent = [];
  try { recent = (await request("/captures?state=all&limit=3")).items; } catch { /* offline: show what is on this device */ }
  const rows = [...waiting, ...recent].slice(0, 3);
  $("#capture-recent-box").classList.toggle("hidden", !rows.length);
  list.innerHTML = rows.map((item) => `<li><span class="capture-dot kind-${escapeHtml(item.kind || "note")}"></span><span class="clip-line">${escapeHtml(item.text)}</span><small>${item.waiting ? "waiting to sync" : escapeHtml(relativeTime(item.captured_at))}</small></li>`).join("");
}

// ---------------------------------------------------------------- details (place, priority, deadline before saving)
function hideDetails() {
  detail.draft = null;
  detail.response = null;
  $("#capture-review").classList.add("hidden");
  $("#capture-review").innerHTML = "";
}

async function draftCapture() {
  const form = $("#capture-form");
  const text = form.elements.text.value.trim();
  if (!text) { form.elements.text.focus(); return; }
  const button = $("[data-capture-draft]", form);
  button.disabled = true;
  button.textContent = "Reading…";
  try {
    const project = currentProject();
    const response = await request("/ai/quick-task", { method: "POST", body: {
      text, use_ai: aiWanted(), project_id: project && project.node_type !== "inbox" ? project.id : null,
      selected_id: state.selectedId && node(state.selectedId) ? state.selectedId : null, today: localToday(), tz_offset: tzOffset(),
    } });
    if (form.elements.text.value.trim() !== text) return; // edited meanwhile
    detail.response = response;
    detail.draft = { ...response.draft };
    renderCaptureReview();
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
    button.textContent = "Add details…";
  }
}

/** Every place an entry can go, indented like the tree. */
export function placeOptions(selected, { empty = "📥 Inbox (organize later)" } = {}) {
  const options = [`<option value="">${escapeHtml(empty)}</option>`];
  for (const root of projects()) {
    const stack = [[root, 0]];
    while (stack.length) {
      const [item, depth] = stack.pop();
      if (depth > 3 && item.id !== selected) continue;
      options.push(`<option value="${escapeHtml(item.id)}"${item.id === selected ? " selected" : ""}>${"\u00a0\u00a0".repeat(depth)}${depth ? "└ " : ""}${escapeHtml(item.title)}</option>`);
      for (let index = item.children.length - 1; index >= 0; index -= 1) stack.push([item.children[index], depth + 1]);
    }
  }
  return options.join("");
}

function renderCaptureReview() {
  const box = $("#capture-review");
  const { response, draft } = detail;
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
      <label><span class="field-label">Estimate (h)</span><input type="number" min="0" step="any" name="c_estimate" value="${draft.estimate_hours ?? ""}"></label>
      <label class="inline-check"><input type="checkbox" name="c_today"${draft.plan_today ? " checked" : ""}> Add to today's plan</label>
      ${draft.description ? `<label class="wide"><span class="field-label">Description</span><textarea name="c_description" rows="2">${escapeHtml(draft.description)}</textarea></label>` : ""}
      ${response.depends_on.length ? `<div class="wide"><span class="field-label">Needs first</span>${response.depends_on.map((item) => `<label class="inline-check"><input type="checkbox" name="c_dep" value="${escapeHtml(item.id)}" checked> ${escapeHtml(item.path)}</label>`).join("")}</div>` : ""}
    </div>
    <div class="dialog-actions"><span class="muted small">${response.source === "ai" ? `✦ Drafted by ${escapeHtml(response.provider)}` : "Offline parser"} · nothing is saved until you confirm</span><button type="button" class="button primary" data-capture-save>Save task</button></div>`;
  if (!clarify) box.querySelector("[data-capture-save]").focus();
}

async function saveDetailed() {
  const box = $("#capture-review");
  const value = (name) => box.querySelector(`[name="${name}"]`);
  const title = value("c_title").value.trim();
  if (!title) { toast("Give the task a title"); return; }
  const parent = value("c_parent").value || null;
  const task = {
    title, parent_id: parent, priority: Number(value("c_priority").value), due_date: value("c_due").value || null,
    estimate_hours: value("c_estimate").value ? Number(value("c_estimate").value) : null,
    description: value("c_description")?.value.trim() || "",
    depends_on: $$('[name="c_dep"]', box).filter((input) => input.checked).map((input) => input.value),
    plan_date: value("c_today").checked ? localToday() : null,
    node_type: ["task", "subtask"].includes(node(parent)?.node_type) ? "subtask" : "task",
    source: detail.response.source,
  };
  const button = $("[data-capture-save]", box);
  button.disabled = true;
  // The words themselves are recorded first, like any other entry; then the task is made from them.
  detail.id ||= newId();
  try {
    const text = $("#capture-form").elements.text.value;
    const saved = await request("/captures", { method: "POST", body: { id: detail.id, text, kind: "task", captured_at: new Date().toISOString(), today: localToday(), tz_offset: tzOffset() } });
    const applied = await applyEntry(saved.capture, { action: "create_task", task });
    if (!applied) return;
    detail.id = null;
    $("#capture-form").elements.text.value = "";
    setKind(null);
    $("#capture-dialog").close();
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
}

// ---------------------------------------------------------------- wiring
export async function refreshCount() {
  try { setCount((await request("/captures?limit=1")).inbox_count); } catch { /* the badge is optional */ }
}

/** Send whatever is waiting on this device; safe to call at any time. */
export async function syncQueue() {
  if (!state.loaded || !queue.items().some((entry) => !entry.error)) return;
  const sent = await queue.flush();
  if (!sent) return;
  toast(`Synced ${sent} saved entr${sent === 1 ? "y" : "ies"}`);
  refreshCount();
  emit("captures-changed");
}

export function install() {
  const form = $("#capture-form");
  $$(".capture-keys").forEach((element) => { element.textContent = CAPTURE_KEYS; });
  form.addEventListener("submit", (event) => { event.preventDefault(); if (detail.draft) saveDetailed(); else submitCapture(); });
  form.elements.text.addEventListener("input", () => { hideDetails(); detail.id = null; });
  form.elements.use_ai.addEventListener("change", (event) => savePref("disclosure-capture-ai", event.target.checked ? "on" : "off"));
  $("[data-capture-draft]", form).addEventListener("click", draftCapture);
  form.addEventListener("click", (event) => {
    const kind = event.target.closest("[data-capture-kind]")?.dataset.captureKind;
    if (kind) { setKind(kind === chosenKind ? null : kind); form.elements.text.focus(); }
    if (event.target.closest("[data-open-inbox]")) { $("#capture-dialog").close(); emit("open-inbox"); }
  });
  $("#capture-review").addEventListener("click", (event) => {
    if (event.target.closest("[data-capture-save]")) { saveDetailed(); return; }
    const candidate = event.target.closest("[data-candidate]");
    if (candidate) {
      $('[name="c_parent"]', $("#capture-review")).value = candidate.dataset.candidate;
      candidate.closest(".banner").classList.add("answered");
      candidate.closest(".banner").innerHTML = `✓ ${candidate.dataset.candidate ? `Going to ${escapeHtml(candidate.textContent)}` : "Going to the Inbox"}`;
      $("[data-capture-save]").focus();
    }
  });
  $("#capture-fab").addEventListener("click", () => openCapture());
  addEventListener("online", syncQueue);
  setInterval(syncQueue, 30000);
  on("captures-recount", refreshCount);
  on("capture-planned", async ({ captureId, nodeId }) => {
    // The plan itself is saved; this only files the entry that started it.
    try {
      const result = await request(`/captures/${captureId}/apply`, { method: "POST", body: { action: "planned", node_id: nodeId } });
      setCount(result.inbox_count);
      emit("captures-changed");
    } catch (error) { toast(error.message); }
  });
}
