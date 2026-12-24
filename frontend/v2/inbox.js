// Inbox (everything captured and not yet organized) and Timeline (everything
// recorded, by day, with finished work kept apart from planned work).
import {
  $, $$, DONE_STATUSES, JOURNAL_KINDS, emit, escapeHtml, inbox, on, patchNode, projects, pushUndo, relativeTime, request, state, toast,
} from "./core.js";
import { describeEvent } from "./panel.js";
import {
  KIND_NAMES, acceptSuggestion, applyEntry, createTask, deleteEntries, interpretEntry, placeOptions, planEntry, queue,
  reopenEntries, suggestionLabel,
} from "./capture.js";

const STATES = { inbox: "To organize", processed: "Organized", archived: "Archived" };
const OUTCOMES = { all: "All", completed: "Completed", planned: "Planned", blocked: "Blocked", note: "Notes & ideas" };
const OUTCOME_NAMES = { completed: "Completed", planned: "Planned", blocked: "Blocked", note: "Note" };
const ACTIONS = {
  create_task: "Task created in", complete_node: "Completed", block_node: "Marked blocked", update_node: "Updated",
  link: "Linked to", journal: "In the journal of", planned: "Planned as", archive: "Archived",
};
const QUESTIONS = {
  completed: "Which one did you finish?", blocker: "Which one is this about?", task: "Where does this belong?",
};

const view = { tab: "inbox", state: "inbox", kind: "", project: "", q: "", outcome: "all", timelineProject: "" };
let items = new Map();
const selected = new Set();
let open = null; // { id, mode: "file" | "edit" }
let token = 0;

const root = () => $("#view-inbox");
const visible = () => state.view === "inbox";
const options = (entries, current) => Object.entries(entries).map(([value, label]) => `<option value="${value}"${value === current ? " selected" : ""}>${escapeHtml(label)}</option>`).join("");
const projectOptions = (current) => `<option value="">All projects</option>${projects().map((project) => `<option value="${escapeHtml(project.id)}"${project.id === current ? " selected" : ""}>${escapeHtml(project.title)}</option>`).join("")}`;

export function renderInbox(tab = view.tab) {
  view.tab = tab;
  selected.clear();
  open = null;
  const onInbox = tab === "inbox";
  root().innerHTML = `
    <header class="view-head"><div><p class="eyebrow">${onInbox ? "RECORD FIRST, ORGANIZE LATER" : "WHAT YOU PLANNED AND WHAT YOU DID"}</p><h1>${onInbox ? "Inbox" : "Timeline"}</h1></div>
      <div class="view-actions"><div class="segmented" role="group" aria-label="View"><button type="button" class="seg${onInbox ? " on" : ""}" data-inbox-tab="inbox" aria-pressed="${onInbox}">Inbox</button><button type="button" class="seg${onInbox ? "" : " on"}" data-inbox-tab="timeline" aria-pressed="${!onInbox}">Timeline</button></div></div></header>
    ${onInbox ? `<div class="inbox-filters">
        <input type="search" id="inbox-search" placeholder="Search entries" aria-label="Search entries" value="${escapeHtml(view.q)}" maxlength="200">
        <select data-inbox-filter="state" aria-label="State">${options(STATES, view.state)}</select>
        <select data-inbox-filter="kind" aria-label="Category">${options({ "": "All categories", ...KIND_NAMES }, view.kind)}</select>
        <select data-inbox-filter="project" aria-label="Project">${projectOptions(view.project)}</select>
      </div><div id="inbox-bulk"></div>`
    : `<div class="inbox-filters timeline-filters"><div class="segmented small" role="group" aria-label="Show">${Object.entries(OUTCOMES).map(([value, label]) => `<button type="button" class="seg${view.outcome === value ? " on" : ""}" data-outcome="${value}" aria-pressed="${view.outcome === value}">${label}</button>`).join("")}</div>
        <select data-inbox-filter="timelineProject" aria-label="Project">${projectOptions(view.timelineProject)}</select></div>`}
    <div id="inbox-list"><p class="muted">Loading…</p></div>`;
  if (onInbox) loadEntries(); else loadTimeline();
}

// ---------------------------------------------------------------- inbox
async function loadEntries() {
  const current = ++token;
  const params = new URLSearchParams({ state: view.state, limit: "500" });
  if (view.kind) params.set("kind", view.kind);
  if (view.project) params.set("project_id", view.project);
  if (view.q.trim()) params.set("q", view.q.trim());
  let failure = "";
  try {
    const data = await request(`/captures?${params}`);
    if (current !== token) return;
    items = new Map(data.items.map((item) => [item.id, item]));
  } catch (error) {
    if (current !== token) return;
    failure = error.status ? error.message : "You are offline. Entries saved on this device are listed below.";
  }
  for (const id of selected) if (!items.has(id)) selected.delete(id);
  if (open && !items.has(open.id)) open = null;
  drawEntries(failure);
}

function drawEntries(failure = "") {
  const list = $("#inbox-list");
  if (!list || view.tab !== "inbox") return;
  const waiting = view.state === "inbox" ? queue.items() : [];
  const filtered = view.kind || view.project || view.q.trim();
  const blocks = view.state === "inbox" && !filtered ? (inbox()?.children || []).filter((item) => !DONE_STATUSES.has(item.status)) : [];
  const empty = filtered ? "Nothing matches these filters."
    : view.state === "inbox" ? "Nothing to organize. Capture anything from anywhere; it lands here until you file it." : "Nothing here yet.";
  list.innerHTML = `
    ${failure ? `<p class="banner">${escapeHtml(failure)}</p>` : ""}
    ${waiting.length ? `<ul class="entry-list">${waiting.map((entry) => `<li class="entry waiting"><div class="entry-main"><p class="entry-text">${escapeHtml(entry.text)}</p><p class="entry-meta">${entry.error ? `<span class="error">Could not be saved: ${escapeHtml(entry.error)}</span>` : "On this device, waiting to sync"}</p></div>${entry.error ? `<button type="button" class="text-link small" data-drop-waiting="${escapeHtml(entry.id)}">Discard</button>` : ""}</li>`).join("")}</ul>` : ""}
    ${items.size ? `<ul class="entry-list">${[...items.values()].map(entryMarkup).join("")}</ul>` : !waiting.length && !blocks.length && !failure ? `<p class="muted inbox-empty">${empty}</p>` : ""}
    ${blocks.length ? `<section class="plan-section"><h3>Tasks without a project <span class="count">${blocks.length}</span></h3><ul class="entry-list flat">${blocks.map((item) => `<li class="entry"><button type="button" class="entry-main link" data-open="${escapeHtml(item.id)}" data-project="${escapeHtml(inbox().id)}">${escapeHtml(item.title)}</button><select data-move-block="${escapeHtml(item.id)}" aria-label="Move ${escapeHtml(item.title)} to a project">${placeOptions(null, { empty: "Move to…" })}</select></li>`).join("")}</ul></section>` : ""}`;
  drawBulk();
}

function entryMarkup(item) {
  const editable = item.state === "inbox";
  const label = suggestionLabel(item);
  const proposal = item.proposal;
  const candidates = !label && proposal?.candidates?.length ? proposal.candidates : [];
  const editing = open?.id === item.id && open.mode === "edit";
  const id = escapeHtml(item.id);
  return `<li class="entry kind-${escapeHtml(item.kind)}" data-entry-id="${id}">
    ${editable ? `<input type="checkbox" data-pick="${id}"${selected.has(item.id) ? " checked" : ""} aria-label="Select this entry">` : ""}
    <div class="entry-main">
      ${editing ? `<textarea class="entry-editor" data-edit-text rows="3" maxlength="5000" aria-label="Entry text">${escapeHtml(item.text)}</textarea><div class="entry-row"><button type="button" class="button primary small" data-entry="save">Save</button><button type="button" class="button quiet small" data-entry="cancel">Cancel</button></div>`
    : `<p class="entry-text">${escapeHtml(item.text)}</p>`}
      <p class="entry-meta">${editable ? `<select class="kind-select" data-kind aria-label="Category">${options(KIND_NAMES, item.kind)}</select>` : `<span class="kind-badge">${KIND_NAMES[item.kind]}</span>`}
        <time title="${escapeHtml(new Date(item.captured_at).toLocaleString())}">${escapeHtml(relativeTime(item.captured_at))}</time>
        ${item.ai_state === "done" ? '<span class="ai-mark">✦ AI</span>' : item.ai_state === "failed" ? `<span title="${escapeHtml(item.ai_note)}">AI could not answer</span>` : ""}
        ${item.original_text.trim() !== item.text ? `<span title="${escapeHtml(item.original_text)}">edited</span>` : ""}
        ${editable ? "" : resultMarkup(item)}</p>
      ${editable && label ? `<div class="entry-row"><button type="button" class="button small suggestion" data-entry="accept">${escapeHtml(label)}</button><span class="muted small">${escapeHtml(proposal.reason)}</span></div>` : ""}
      ${candidates.length && editable ? `<div class="entry-row"><span class="small">${escapeHtml(proposal.question || QUESTIONS[item.kind] || "Related to one of these?")}</span>${candidates.map((place) => `<button type="button" class="chip-button small" data-candidate-id="${escapeHtml(place.id)}" title="${escapeHtml(place.path)}">${escapeHtml(place.title)}</button>`).join("")}</div>` : ""}
      ${open?.id === item.id && open.mode === "file" ? fileMarkup(item) : ""}
      <div class="entry-actions">${editable
    ? `<button type="button" class="text-link small" data-entry="file" aria-expanded="${open?.id === item.id && open.mode === "file"}">File…</button><button type="button" class="text-link small" data-entry="edit">Edit</button>${state.ai.enabled ? '<button type="button" class="text-link small" data-entry="ai">✦ Ask AI</button>' : ""}<button type="button" class="text-link small" data-entry="archive">Archive</button>`
    : '<button type="button" class="text-link small" data-entry="reopen">Back to Inbox</button>'}<button type="button" class="text-link small danger" data-entry="delete">Delete</button></div>
    </div></li>`;
}

function resultMarkup(item) {
  if (!item.action) return "";
  const target = item.node ? `<button type="button" class="text-link small" data-open="${escapeHtml(item.node.id)}" data-project="${escapeHtml(item.node.project_id)}" title="${escapeHtml(item.node.path)}">${escapeHtml(item.action === "create_task" ? item.node.path : item.node.title)}</button>` : item.action === "archive" ? "" : "a block that was deleted";
  return `<span>${ACTIONS[item.action] || item.action} ${target}</span>`;
}

function fileMarkup(item) {
  const proposal = item.proposal || {};
  const choices = {
    create_task: "Create a task in", journal: "Add to the journal of", link: "Link to", complete_node: "Mark completed:",
    block_node: "Mark blocked:", plan: "Plan as a new project",
  };
  const fallback = item.kind === "task" ? "create_task" : "journal";
  return `<div class="entry-row file-row"><select data-file-action aria-label="What to do">${options(choices, choices[proposal.action] ? proposal.action : fallback)}</select>
    <select data-file-place aria-label="Project or block">${placeOptions(proposal.node_id || proposal.parent_id, { empty: "Choose a place…" })}</select>
    <button type="button" class="button primary small" data-entry="apply">Apply</button></div>`;
}

function drawBulk() {
  const bar = $("#inbox-bulk");
  if (!bar) return;
  if (view.state !== "inbox" || !items.size) { bar.innerHTML = ""; return; }
  const all = selected.size === items.size;
  bar.innerHTML = `<div class="bulk-bar"><label class="inline-check"><input type="checkbox" data-pick-all${all ? " checked" : ""}> ${selected.size ? `${selected.size} selected` : "Select all"}</label>
    ${selected.size ? `<select data-bulk-file aria-label="File the selected entries">${placeOptions(null, { empty: "File to…" })}</select>
    <select data-bulk-kind aria-label="Change category">${options({ "": "Set category…", ...KIND_NAMES }, "")}</select>
    <button type="button" class="chip-button small" data-bulk-op="archive">Archive</button><button type="button" class="chip-button small danger" data-bulk-op="delete">Delete</button>` : ""}</div>`;
}

async function bulk(op, extra = {}) {
  const ids = [...selected];
  if (!ids.length) return;
  try {
    if (op === "delete") { await deleteEntries(ids); return; }
    const result = await request("/captures/bulk", { method: "POST", body: { ids, op, ...extra } });
    state.inboxCount = result.inbox_count;
    emit("inbox-count");
    if (op !== "kind") {
      const action = pushUndo(`Organize ${ids.length} entries`, () => reopenEntries(ids));
      toast(`${op === "file" ? "Filed" : "Archived"} ${ids.length} entr${ids.length === 1 ? "y" : "ies"}`, { label: "Undo", run: () => emit("undo", action) });
    }
    if (op === "file") emit("sync-now");
    selected.clear();
    emit("captures-changed");
  } catch (error) {
    toast(error.message);
  }
}

function useCandidate(item, placeId) {
  const place = item.proposal.candidates.find((candidate) => candidate.id === placeId);
  if (item.kind === "task") return createTask(item, placeId);
  const finishes = item.kind === "completed" && !DONE_STATUSES.has(place.status) && place.id !== place.project_id;
  return applyEntry(item, { action: finishes ? "complete_node" : "journal", node_id: placeId });
}

async function onEntryAction(action, item, row) {
  if (action === "accept") return acceptSuggestion(item);
  if (action === "file" || action === "edit") {
    open = open?.id === item.id && open.mode === action ? null : { id: item.id, mode: action };
    drawEntries();
    $(`[data-entry-id="${CSS.escape(item.id)}"] ${action === "edit" ? "[data-edit-text]" : "[data-file-place]"}`)?.focus();
    return undefined;
  }
  if (action === "cancel") { open = null; return drawEntries(); }
  if (action === "save") return saveEdit(item, { text: $("[data-edit-text]", row).value });
  if (action === "ai") {
    toast("✦ Reading the entry…");
    return interpretEntry(item.id);
  }
  if (action === "archive") return applyEntry(item, { action: "archive" });
  if (action === "delete") return deleteEntries([item.id]).catch((error) => toast(error.message));
  if (action === "reopen") {
    await request(`/captures/${item.id}/reopen`, { method: "POST", body: {} }).catch((error) => toast(error.message));
    emit("captures-recount");
    return emit("captures-changed");
  }
  if (action === "apply") {
    const chosen = $("[data-file-action]", row).value;
    const place = $("[data-file-place]", row).value;
    if (chosen === "plan") return planEntry({ ...item, proposal: { ...item.proposal, action: "plan", parent_id: null } });
    if (!place) { toast("Choose a project or a block"); return undefined; }
    stopEditing();
    return chosen === "create_task" ? createTask(item, place) : applyEntry(item, { action: chosen, node_id: place });
  }
  return undefined;
}

/** A focused field keeps the list from redrawing, so leave it once its value is saved. */
function stopEditing() {
  open = null;
  if (document.activeElement?.closest?.("#inbox-list")) document.activeElement.blur();
}

async function saveEdit(item, changes) {
  try {
    await request(`/captures/${item.id}`, { method: "PATCH", body: changes });
    stopEditing();
    emit("captures-changed");
  } catch (error) {
    toast(error.message);
  }
}

// ---------------------------------------------------------------- timeline
async function loadTimeline(before = null) {
  const current = ++token;
  const list = $("#inbox-list");
  const params = new URLSearchParams({ outcome: view.outcome });
  if (view.timelineProject) params.set("project_id", view.timelineProject);
  if (before) params.set("before", before);
  try {
    const data = await request(`/timeline?${params}`);
    if (current !== token) return;
    if (!before) list.innerHTML = data.items.length ? "" : '<p class="muted inbox-empty">Nothing recorded here yet.</p>';
    $("[data-more]", list)?.remove();
    for (const item of data.items) {
      const day = new Date(item.at).toDateString();
      let group = list.lastElementChild;
      if (group?.dataset.day !== day) {
        list.insertAdjacentHTML("beforeend", `<section class="plan-section" data-day="${escapeHtml(day)}"><h3>${escapeHtml(dayName(item.at))}</h3><ol class="record-list"></ol></section>`);
        group = list.lastElementChild;
      }
      $("ol", group).insertAdjacentHTML("beforeend", recordMarkup(item));
    }
    if (data.next_before) list.insertAdjacentHTML("beforeend", `<button type="button" class="button quiet" data-more="${escapeHtml(data.next_before)}">Show earlier</button>`);
  } catch (error) {
    if (current === token) list.innerHTML = `<p class="error">${escapeHtml(error.status ? error.message : "Could not load the timeline. Check your connection.")}</p>`;
  }
}

function dayName(at) {
  const day = new Date(at);
  const days = Math.round((new Date().setHours(12, 0, 0, 0) - new Date(day).setHours(12, 0, 0, 0)) / 86400000);
  return days === 0 ? "Today" : days === 1 ? "Yesterday" : day.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
}

function recordMarkup(item) {
  const capture = item.type === "capture";
  const what = capture ? (item.state === "inbox" ? "In the Inbox" : ACTIONS[item.action] || "Organized")
    : item.type === "journal" ? `Journal · ${JOURNAL_KINDS[item.journal_kind]}` : describeEvent(item);
  const place = item.node && (item.type !== "event" || item.project_id !== item.node.id) ? item.node : null;
  const link = place ? (item.type === "event" ? item.project_title : place.path) : "";
  return `<li class="record outcome-${escapeHtml(item.outcome)}"><span class="outcome">${item.kind === "idea" ? "Idea" : OUTCOME_NAMES[item.outcome]}</span>
    <div class="entry-main"><p class="entry-text">${escapeHtml(item.text)}</p>
    <p class="entry-meta"><span>${escapeHtml(what)}</span>${place ? `<button type="button" class="text-link small" data-open="${escapeHtml(place.id)}" data-project="${escapeHtml(place.project_id)}">${escapeHtml(link)}</button>` : ""}${capture && item.ai_state === "done" ? '<span class="ai-mark">✦ AI</span>' : ""}</p></div>
    <time title="${escapeHtml(new Date(item.at).toLocaleString())}">${escapeHtml(new Date(item.at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }))}</time></li>`;
}

// ---------------------------------------------------------------- wiring
/** True while a field in the list holds something the user has not saved yet. */
const busy = () => Boolean(open) || document.activeElement?.matches?.("#inbox-list textarea, #inbox-list select");

export function install() {
  const host = root();
  host.addEventListener("click", (event) => {
    const target = event.target;
    const tab = target.closest("[data-inbox-tab]")?.dataset.inboxTab;
    if (tab) return renderInbox(tab);
    const outcome = target.closest("[data-outcome]")?.dataset.outcome;
    if (outcome) { view.outcome = outcome; return renderInbox(); }
    const more = target.closest("[data-more]")?.dataset.more;
    if (more) return loadTimeline(more);
    const discard = target.closest("[data-drop-waiting]")?.dataset.dropWaiting;
    if (discard) return queue.remove(discard);
    const op = target.closest("[data-bulk-op]")?.dataset.bulkOp;
    if (op) return bulk(op);
    const row = target.closest("[data-entry-id]");
    const item = row && items.get(row.dataset.entryId);
    if (!item) return undefined;
    const candidate = target.closest("[data-candidate-id]")?.dataset.candidateId;
    if (candidate) return useCandidate(item, candidate);
    const action = target.closest("[data-entry]")?.dataset.entry;
    return action ? onEntryAction(action, item, row) : undefined;
  });
  host.addEventListener("change", (event) => {
    const target = event.target;
    if (target.dataset.inboxFilter) { view[target.dataset.inboxFilter] = target.value; return renderInbox(); }
    if (target.matches("[data-pick]")) { if (target.checked) selected.add(target.dataset.pick); else selected.delete(target.dataset.pick); return drawBulk(); }
    if (target.matches("[data-pick-all]")) {
      selected.clear();
      if (target.checked) for (const id of items.keys()) selected.add(id);
      $$("[data-pick]", host).forEach((box) => { box.checked = target.checked; });
      return drawBulk();
    }
    if (target.matches("[data-bulk-file]") && target.value) return bulk("file", { target_id: target.value });
    if (target.matches("[data-bulk-kind]") && target.value) return bulk("kind", { kind: target.value });
    if (target.matches("[data-move-block]") && target.value) return patchNode(target.dataset.moveBlock, { parent_id: target.value }, { undoLabel: "Move" }).then(() => emit("sync-now")).catch(() => {});
    if (target.matches("[data-kind]")) { target.blur(); return saveEdit(items.get(target.closest("[data-entry-id]").dataset.entryId), { kind: target.value }); }
    return undefined;
  });
  host.addEventListener("keydown", (event) => {
    if (!event.target.matches("[data-edit-text]")) return;
    const row = event.target.closest("[data-entry-id]");
    if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); onEntryAction("save", items.get(row.dataset.entryId), row); }
    if (event.key === "Escape") { open = null; drawEntries(); }
  });
  let searchTimer;
  host.addEventListener("input", (event) => {
    if (event.target.id !== "inbox-search") return;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { view.q = event.target.value; loadEntries(); }, 160);
  });
  let refreshTimer;
  on("captures-changed", () => {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => {
      if (!visible() || busy()) return;
      if (view.tab === "inbox") loadEntries(); else loadTimeline();
    }, 60);
  });
  // The project tree reloaded: names, places and the unfiled tasks may differ.
  on("tree-loaded", () => { if (visible() && view.tab === "inbox" && !busy()) drawEntries(); });
}
