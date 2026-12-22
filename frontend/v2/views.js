// Execution views: project resume strip, focus mode, Today, Week, Journal and
// the Outline (checklist) view. All data comes from ordinary endpoints; none
// of these call an AI model except the explicit "Weekly review" button.
import {
  $, $$, DONE_STATUSES, JOURNAL_KINDS, OPEN_STATUSES, STATUS_NAMES, TYPE_NAMES, currentProject, dayParams, dueClass,
  emit, escapeHtml, hours, isLeaf, localToday, node, on, parentId, pathOf, pct, prerequisitesOf, projects, relativeDue,
  relativeTime, request, savePref, setStatuses, shortDate, state, toast, typeOf, tzOffset,
} from "./core.js";
import { describeEvent } from "./panel.js";

// ---------------------------------------------------------------- shared item markup
function itemRow(item, { plan = true, unplan = null, extra = "" } = {}) {
  const done = item.status === "completed";
  return `<li class="task-row status-${escapeHtml(item.status)}" data-node="${escapeHtml(item.id)}" data-project="${escapeHtml(item.project_id)}">
    <button type="button" class="tick-mini${done ? " on" : ""}" data-tick="${escapeHtml(item.id)}" aria-label="${done ? "Reopen" : "Complete"} ${escapeHtml(item.title)}"></button>
    <button type="button" class="task-open" data-open="${escapeHtml(item.id)}" data-project="${escapeHtml(item.project_id)}">
      <span class="task-title">${escapeHtml(item.title)}</span>
      <span class="task-meta">${escapeHtml(item.project_title)}${item.path ? ` / ${escapeHtml(item.path)}` : ""}${item.reason ? ` · ${escapeHtml(item.reason)}` : ""}</span>
    </button>
    <span class="task-tags">${item.priority >= 4 ? `<span class="pill prio-${item.priority}">P${item.priority}</span>` : ""}${item.due_date && !DONE_STATUSES.has(item.status) ? `<span class="pill due ${dueClass(item)}">${escapeHtml(relativeDue(item.due_date))}</span>` : ""}${item.estimate_hours ? `<span class="pill">${hours(item.estimate_hours)}</span>` : ""}${item.status === "blocked" ? '<span class="pill blocked">blocked</span>' : ""}</span>
    ${extra}
    ${unplan ? `<button type="button" class="icon-button" data-unplan="${escapeHtml(unplan)}" aria-label="Remove from plan" title="Remove from plan">×</button>` : ""}
    ${plan && !unplan && !DONE_STATUSES.has(item.status) ? `<button type="button" class="chip-button small" data-plan="${escapeHtml(item.id)}" title="Add to today's plan">＋ Today</button>` : ""}
  </li>`;
}

function section(title, items, options = {}, empty = "") {
  if (!items.length && !empty) return "";
  return `<section class="plan-section${options.tone ? ` tone-${options.tone}` : ""}"><h3>${title} <span class="count">${items.length}</span>${options.action || ""}</h3>${items.length ? `<ul class="task-list">${items.map((item) => itemRow(item, options)).join("")}</ul>` : `<p class="muted small">${empty}</p>`}</section>`;
}

// ---------------------------------------------------------------- resume strip ("Next up" bar)
const RESUME_SKELETON = `<div class="resume-cell skeleton" aria-hidden="true"><span></span><span></span></div>`.repeat(4);
let resumeToken = 0;
export async function loadResume() {
  const strip = $("#resume-strip");
  const project = currentProject();
  if (!project || project.node_type === "inbox") { strip.classList.add("hidden"); return; }
  const token = ++resumeToken;
  // Reserve the bar's space straight away so the tree never jumps when the data arrives.
  if (strip.classList.contains("hidden") || strip.dataset.project !== project.id) {
    strip.classList.remove("hidden");
    strip.classList.add("loading");
    strip.dataset.project = project.id;
    strip.innerHTML = RESUME_SKELETON;
  }
  try {
    const data = await request(`/projects/${project.id}/resume?${dayParams()}`);
    if (token !== resumeToken || state.projectId !== project.id) return;
    strip.classList.remove("loading");
    strip.innerHTML = resumeMarkup(project, data);
  } catch (error) {
    if (token !== resumeToken) return;
    strip.classList.remove("loading");
    strip.innerHTML = `<div class="resume-cell failed"><span class="resume-label">Summary</span><strong>Could not load</strong><small>${escapeHtml(error.status ? error.message : "Check your connection")}</small></div><div class="resume-cell"><button type="button" class="button small" data-resume-retry>Try again</button></div>`;
  }
}

/** Phases of the open project with their progress, for the segmented bar. */
function phaseSegments(project) {
  const phases = project.children.filter((child) => child.status !== "cancelled");
  if (!phases.length || phases.length > 12) return "";
  return `<span class="phase-bars" aria-hidden="true">${phases.map((phase) => {
    const value = Math.round((state.progress.get(phase.id) ?? 0) / 5) * 5;
    return `<span class="phase-bar${phase.status === "completed" ? " done" : ""}"><span class="w-${value}"></span></span>`;
  }).join("")}</span>`;
}

/** Open work items due within the next 7 days (today included). */
function dueThisWeek(project) {
  const today = localToday();
  const limit = localToday(6);
  let count = 0;
  const stack = [...project.children];
  while (stack.length) {
    const item = stack.pop();
    stack.push(...item.children);
    if (!OPEN_STATUSES.has(item.status) || !item.due_date || !isLeaf(item)) continue;
    if (item.due_date >= today && item.due_date <= limit) count += 1;
  }
  return count;
}

function resumeMarkup(project, data) {
  const next = data.next_action;
  const nextNode = next ? node(next.id) : null;
  const pid = escapeHtml(project.id);
  const phases = project.children.filter((child) => child.status !== "cancelled");
  const phaseIndex = data.current_phase ? phases.findIndex((phase) => phase.id === data.current_phase.id) : -1;
  const week = dueThisWeek(project);
  const nextMeta = nextNode ? [
    nextNode.priority ? `<span class="prio-chip p${nextNode.priority}">P${nextNode.priority}</span>` : "",
    nextNode.due_date ? `<span class="num ${dueClass(nextNode)}">due ${escapeHtml(relativeDue(nextNode.due_date))}</span>` : "",
    nextNode.estimate_hours ? `<span class="num">${escapeHtml(hours(nextNode.estimate_hours))}</span>` : "",
  ].filter(Boolean).join("") : "";
  return `
    <div class="resume-cell progress-cell"><span class="resume-label">Progress</span>
      <span class="progress-head"><strong class="num">${pct(data.progress)}</strong><small class="num">${data.work_items.done} of ${data.work_items.total} done</small></span>
      ${phaseSegments(project)}
      ${data.current_phase ? `<small>${phaseIndex >= 0 ? `Phase ${phaseIndex + 1} of ${phases.length}: ` : ""}<button type="button" class="link inline" data-open="${escapeHtml(data.current_phase.id)}" data-project="${pid}">${escapeHtml(data.current_phase.title)}</button> · <span class="num">${pct(data.current_phase.progress)}</span></small>` : "<small>All phases done</small>"}
    </div>
    <div class="resume-cell next"><span class="resume-label">Next up</span>${next ? `
      <button type="button" class="link strong" data-open="${escapeHtml(next.id)}" data-project="${pid}">${escapeHtml(next.title)}</button>
      ${nextMeta ? `<span class="next-meta">${nextMeta}</span>` : ""}
      <small>${escapeHtml(next.reason)}</small>
      <span class="resume-actions"><button type="button" class="button primary small" data-start="${escapeHtml(next.id)}">▶ Start</button><button type="button" class="button small" data-focus="${escapeHtml(next.id)}">◎ Focus <kbd>F</kbd></button></span>`
      : "<strong>Nothing open</strong><small>Add work or reopen a block</small>"}
    </div>
    <div class="resume-cell"><span class="resume-label">Last worked on</span>${data.last_active_task ? `<button type="button" class="link" data-open="${escapeHtml(data.last_active_task.id)}" data-project="${pid}">${escapeHtml(data.last_active_task.title)}</button><small>${data.last_activity ? `${escapeHtml(describeEvent(data.last_activity))} · ${escapeHtml(relativeTime(data.last_activity.created_at))}` : ""}</small>` : "<strong>—</strong><small>No activity yet</small>"}</div>
    <div class="resume-cell${data.blocker_count ? " warn" : ""}"><span class="resume-label">Blocked</span>${data.blockers.length ? `<button type="button" class="link" data-open="${escapeHtml(data.blockers[0].id)}" data-project="${pid}"><span class="num">${data.blocker_count}</span> waiting or blocked</button><small>${escapeHtml(data.blockers[0].title)}: ${escapeHtml(data.blockers[0].reason)}</small>` : "<strong>None</strong><small>Nothing is blocked</small>"}</div>
    <div class="resume-cell${data.overdue_count ? " warn" : ""}"><span class="resume-label">Due this week</span><strong class="num">${week} task${week === 1 ? "" : "s"}</strong>${data.overdue_count ? `<small class="overdue">${data.overdue_count} overdue</small>` : "<small>Nothing overdue</small>"}</div>
    ${data.last_journal ? `<div class="resume-cell journal"><span class="resume-label">Last note</span><small>${escapeHtml(JOURNAL_KINDS[data.last_journal.kind])} · ${escapeHtml(relativeTime(data.last_journal.created_at))}</small><span class="clip">${escapeHtml(data.last_journal.body)}</span></div>` : ""}`;
}

// ---------------------------------------------------------------- focus mode
export function openFocus(id) {
  const item = node(id);
  if (!item) return;
  state.focusId = id;
  document.body.classList.add("focus-mode");
  renderFocus();
  $("#focus-overlay").classList.remove("hidden");
  $("#focus-overlay").focus();
}

export function closeFocus() {
  state.focusId = null;
  document.body.classList.remove("focus-mode");
  $("#focus-overlay").classList.add("hidden");
}

export function renderFocus() {
  const item = node(state.focusId);
  const box = $("#focus-card");
  if (!item) { closeFocus(); return; }
  const prerequisites = prerequisitesOf(item.id).map(node).filter(Boolean);
  const children = item.children;
  const done = item.status === "completed";
  box.innerHTML = `
    <p class="eyebrow">FOCUS · ${escapeHtml(pathOf(item.id).slice(0, -1).join(" / "))}</p>
    <h1>${escapeHtml(item.title)}</h1>
    <div class="focus-meta"><span class="status-chip status-${item.status}">${STATUS_NAMES[item.status]}</span>${item.due_date ? `<span class="pill due ${dueClass(item)}">${escapeHtml(relativeDue(item.due_date))}</span>` : ""}${item.estimate_hours ? `<span class="pill">${hours(item.estimate_hours)} estimated</span>` : ""}<span class="pill">${pct(state.progress.get(item.id))}</span></div>
    ${item.description ? `<p class="focus-description">${escapeHtml(item.description)}</p>` : '<p class="muted">No description. Add one in the Overview tab to define “done”.</p>'}
    ${prerequisites.length ? `<section><h3>Needs first</h3><ul class="focus-list">${prerequisites.map((other) => `<li class="${DONE_STATUSES.has(other.status) ? "met" : "pending"}">${DONE_STATUSES.has(other.status) ? "✓" : "⧗"} ${escapeHtml(other.title)}</li>`).join("")}</ul></section>` : ""}
    ${children.length ? `<section><h3>Steps <span class="muted">${children.filter((child) => child.status === "completed").length}/${children.length}</span></h3><ul class="focus-steps">${children.map((child) => `<li><button type="button" class="tick-mini${child.status === "completed" ? " on" : ""}" data-tick="${escapeHtml(child.id)}" aria-label="Toggle ${escapeHtml(child.title)}"></button><span class="${child.status === "completed" ? "done" : ""}">${escapeHtml(child.title)}</span></li>`).join("")}</ul></section>` : ""}
    <form class="focus-note" id="focus-note"><textarea name="body" rows="2" placeholder="Quick note for the journal (Ctrl+Enter)"></textarea><button type="submit" class="button small">Save note</button></form>
    <div class="focus-actions">
      ${item.status !== "in_progress" && !done ? `<button type="button" class="button" data-focus-status="in_progress">▶ Start</button>` : ""}
      <button type="button" class="button primary" data-tick="${escapeHtml(item.id)}">${done ? "↺ Reopen" : "✓ Mark complete"}</button>
      ${!done && item.status !== "blocked" ? '<button type="button" class="button" data-focus-status="blocked">Mark blocked</button>' : ""}
      <button type="button" class="button quiet" data-close-focus>Exit focus (Esc)</button>
    </div>`;
}

// ---------------------------------------------------------------- Today
let todayToken = 0;
export async function renderToday() {
  const root = $("#view-today");
  const token = ++todayToken;
  root.innerHTML = '<p class="muted">Loading today…</p>';
  try {
    const [plan, agenda, insights] = await Promise.all([
      request(`/plan/day?date=${localToday()}&tz_offset=${tzOffset()}`),
      request(`/agenda?${dayParams({ aggregation: state.mode })}`),
      request(`/insights?${dayParams({ aggregation: state.mode })}`).catch(() => null),
    ]);
    if (token !== todayToken) return;
    const focus = plan.focus;
    root.innerHTML = `
      <header class="view-head"><div><p class="eyebrow">${escapeHtml(new Date().toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" }))}</p><h1>Today</h1></div>
        <div class="stat-row"><div><strong>${plan.planned.length}</strong><span>planned${plan.planned_hours ? ` · ${hours(plan.planned_hours)}` : ""}</span></div><div><strong>${plan.completed.length}</strong><span>done today</span></div><div><strong>${agenda.stats.completed_this_week ?? "—"}</strong><span>done this week</span></div><div><strong>${agenda.stats.streak_days ?? 0}</strong><span>day streak</span></div></div></header>
      ${focus ? `<section class="focus-banner"><div><span class="eyebrow">CURRENT FOCUS</span><strong>${escapeHtml(focus.title)}</strong><small>${escapeHtml(focus.project_title)}${focus.path ? ` / ${escapeHtml(focus.path)}` : ""}</small></div><button type="button" class="button primary" data-focus="${escapeHtml(focus.id)}">◎ Focus mode</button></section>` : ""}
      <div class="today-grid">
        <div class="today-main">
          <section class="plan-section primary"><h3>Today's plan <span class="count">${plan.planned.length}</span></h3>
            ${plan.planned.length ? `<ol class="task-list sortable">${plan.planned.map((item, index) => itemRow(item, { unplan: item.plan_item_id, extra: `<span class="reorder"><button type="button" class="icon-button" data-move-plan="${escapeHtml(item.plan_item_id)}" data-dir="-1" aria-label="Move up"${index === 0 ? " disabled" : ""}>↑</button><button type="button" class="icon-button" data-move-plan="${escapeHtml(item.plan_item_id)}" data-dir="1" aria-label="Move down"${index === plan.planned.length - 1 ? " disabled" : ""}>↓</button></span>` })).join("")}</ol>` : '<p class="muted">Nothing planned yet. Add blocks from the lists on the right, or press ☀ in the control panel.</p>'}
          </section>
          ${plan.carryover.length ? section("Unfinished from earlier days", plan.carryover, { tone: "warn", action: '<button type="button" class="text-link small" data-rollover>Move all to today</button>' }) : ""}
          ${section("Completed today", plan.completed, { plan: false })}
        </div>
        <aside class="today-side">
          ${section("Overdue", plan.overdue, { tone: "danger" })}
          ${section("Due today", plan.due_today, { tone: "warn" })}
          ${section("Suggested next", plan.suggested, {}, "Nothing actionable right now.")}
          ${section("High priority", plan.high_priority)}
          ${radar(agenda)}
          ${insightsMarkup(insights)}
        </aside>
      </div>`;
  } catch (error) {
    root.innerHTML = `<p class="error">${escapeHtml(error.message)}</p>`;
  }
}

function radar(agenda) {
  const waiting = agenda.waiting || [];
  const blocked = agenda.blocked || [];
  const soon = agenda.due_soon || [];
  if (!waiting.length && !blocked.length && !soon.length) return "";
  return `<section class="plan-section radar"><h3>Deadline radar</h3>
    ${soon.length ? `<div class="radar-group"><h4>Next 7 days</h4><ul class="task-list compact">${soon.slice(0, 8).map((item) => itemRow(item)).join("")}</ul></div>` : ""}
    ${blocked.length ? `<div class="radar-group"><h4>Blocked</h4><ul class="task-list compact">${blocked.slice(0, 6).map((item) => itemRow(item, { plan: false })).join("")}</ul></div>` : ""}
    ${waiting.length ? `<div class="radar-group"><h4>Waiting on prerequisites</h4><ul class="task-list compact">${waiting.slice(0, 6).map((item) => itemRow({ ...item, reason: `waits for ${item.waiting_on.join(", ")}` }, { plan: false })).join("")}</ul></div>` : ""}
  </section>`;
}

function insightsMarkup(insights) {
  if (!insights) return "";
  const forecasts = (insights.project_forecasts || []).filter((item) => !["cancelled", "done"].includes(item.risk)).slice(0, 5);
  const patterns = insights.patterns;
  return `<section class="plan-section"><h3>Forecasts <span class="ml-badge">learned locally</span></h3>
    ${forecasts.length ? `<ul class="forecasts">${forecasts.map((item) => `<li><button type="button" data-open="${escapeHtml(item.node_id)}" data-project="${escapeHtml(item.node_id)}"><span>${escapeHtml(item.title)}</span><span class="risk risk-${escapeHtml(item.risk)}">${escapeHtml(item.risk.replaceAll("_", " "))}</span></button><div class="mini-bar"><span class="w-${Math.round(item.progress / 5) * 5}"></span></div><small>${pct(item.progress)}${item.eta ? ` · ETA ${escapeHtml(shortDate(item.eta))}` : ""}${item.due_date ? ` · due ${escapeHtml(shortDate(item.due_date))}` : ""}</small></li>`).join("")}</ul>` : '<p class="muted small">Complete a few blocks to unlock forecasts.</p>'}
    ${patterns ? `<div class="patterns"><div><span>Best day</span><b>${escapeHtml(patterns.best_weekday || "—")}</b></div><div><span>On time</span><b>${patterns.on_time_rate === null ? "—" : `${Math.round(patterns.on_time_rate * 100)}%`}</b></div><div><span>Stale in progress</span><b>${patterns.stale.length}</b></div></div>` : ""}
  </section>`;
}

// ---------------------------------------------------------------- Week
let weekStart = null;
let weekToken = 0;
export async function renderWeek(shift = 0) {
  const root = $("#view-week");
  if (shift && weekStart) {
    const date = new Date(`${weekStart}T12:00:00`);
    date.setDate(date.getDate() + shift * 7);
    weekStart = date.toISOString().slice(0, 10);
  }
  const token = ++weekToken;
  root.innerHTML = '<p class="muted">Loading the week…</p>';
  try {
    const data = await request(`/plan/week?start=${weekStart || localToday()}&tz_offset=${tzOffset()}`);
    if (token !== weekToken) return;
    weekStart = data.week_start;
    const today = localToday();
    root.innerHTML = `
      <header class="view-head"><div><p class="eyebrow">WEEK OF ${escapeHtml(shortDate(data.week_start).toUpperCase())} – ${escapeHtml(shortDate(data.week_end).toUpperCase())}</p><h1>This week</h1></div>
        <div class="view-actions"><button type="button" class="button quiet" data-week="-1" aria-label="Previous week">‹</button><button type="button" class="button quiet" data-week="0">This week</button><button type="button" class="button quiet" data-week="1" aria-label="Next week">›</button><button type="button" class="button ai" data-review title="${escapeHtml(state.ai.enabled ? `Written by ${state.ai.label}` : "AI is off: an offline review built from your data")}">${state.ai.enabled ? "✦ Weekly review" : "Weekly review"}</button></div></header>
      <div class="week-top">
        <section class="plan-section objectives"><h3>Weekly objectives <span class="count">${data.goals.filter((goal) => goal.done).length}/${data.goals.length}</span></h3>
          <ul class="goal-list">${data.goals.map((goal) => `<li class="${goal.done ? "done" : ""}"><button type="button" class="tick-mini${goal.done ? " on" : ""}" data-goal-toggle="${escapeHtml(goal.id)}" data-done="${goal.done}" aria-label="Toggle objective"></button><span>${escapeHtml(goal.title)}</span>${goal.project_id && node(goal.project_id) ? `<small>${escapeHtml(node(goal.project_id).title)}</small>` : ""}<button type="button" class="icon-button" data-goal-delete="${escapeHtml(goal.id)}" aria-label="Delete objective">×</button></li>`).join("")}</ul>
          <form class="inline-form" id="goal-form"><input name="title" maxlength="300" placeholder="Add an objective for this week" required><select name="project_id" aria-label="Project"><option value="">Any project</option>${projects().map((project) => `<option value="${escapeHtml(project.id)}">${escapeHtml(project.title)}</option>`).join("")}</select><button type="submit" class="button small">Add</button></form>
        </section>
        <section class="plan-section"><h3>Projects this week</h3><ul class="project-progress">${data.projects.map((project) => `<li><button type="button" data-open="${escapeHtml(project.id)}" data-project="${escapeHtml(project.id)}"><span>${escapeHtml(project.title)}</span><span class="muted small">${project.completed_this_week} done · ${project.planned_this_week} planned</span></button><div class="mini-bar"><span class="w-${Math.round(project.progress / 5) * 5}"></span></div><small>${pct(project.progress)} · ${project.work_items.done}/${project.work_items.total} work items</small></li>`).join("") || '<li class="muted">No projects yet.</li>'}</ul></section>
      </div>
      <div class="week-days">${data.days.map((day) => `<section class="day-col${day.date === today ? " today" : ""}${day.date < today ? " past" : ""}"><h4>${escapeHtml(new Date(`${day.date}T12:00:00`).toLocaleDateString(undefined, { weekday: "short", day: "numeric" }))}</h4><ul>${day.items.map((item) => `<li class="status-${item.status}"><button type="button" class="tick-mini${item.status === "completed" ? " on" : ""}" data-tick="${escapeHtml(item.id)}" aria-label="Toggle"></button><button type="button" class="day-item" data-open="${escapeHtml(item.id)}" data-project="${escapeHtml(item.project_id)}">${escapeHtml(item.title)}</button></li>`).join("") || '<li class="muted small">—</li>'}</ul></section>`).join("")}</div>
      <div class="week-bottom">
        ${section("Completed this week", data.completed, { plan: false }, "Nothing completed yet this week.")}
        ${section("Unfinished planned work", data.unfinished, { tone: "warn", action: data.unfinished.length && data.week_start <= today ? '<button type="button" class="text-link small" data-rollover>Move unfinished to today</button>' : "" }, "Every planned block is done.")}
        ${section("Due this week", data.due_this_week, {}, "No deadlines this week.")}
      </div>`;
  } catch (error) {
    root.innerHTML = `<p class="error">${escapeHtml(error.message)}</p>`;
  }
}

async function openReview() {
  const dialog = $("#review-dialog");
  const body = $("#review-body");
  body.innerHTML = `<p class="thinking">${state.ai.enabled ? `✦ ${escapeHtml(state.ai.label)} is reading your week…` : "Summarizing your week…"}</p>`;
  dialog.showModal();
  try {
    const review = await request("/ai/review", { method: "POST", body: { today: localToday(), tz_offset: tzOffset(), use_ai: state.ai.enabled } });
    const origin = review.source === "ai"
      ? `<p class="muted small">✦ Written by ${escapeHtml(review.provider)}${review.notice ? ` · ${escapeHtml(review.notice)}` : ""}</p>`
      : `<p class="muted small">Offline review built from your own data${review.notice ? ` · ${escapeHtml(review.notice)}` : " (no AI)"}</p>`;
    const list = (items, empty) => items.length ? `<ul>${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>` : `<p class="muted">${empty}</p>`;
    body.innerHTML = `<p class="review-headline">${escapeHtml(review.headline)}</p><h3>Wins</h3>${list(review.wins, "No completions yet.")}<h3>Needs attention</h3>${list(review.stuck, "Nothing stuck.")}<h3>Focus next</h3>${review.focus.map((item) => `<button type="button" class="review-focus" data-open="${escapeHtml(item.node_id)}" data-project="${escapeHtml(item.project_id)}">${escapeHtml(item.title)}<small>${escapeHtml(item.why)}</small></button>`).join("") || '<p class="muted">No focus items.</p>'}${review.advice ? `<h3>Advice</h3><p>${escapeHtml(review.advice)}</p>` : ""}${review.reflection_question ? `<p class="review-question">${escapeHtml(review.reflection_question)}</p>` : ""}${origin}`;
  } catch (error) {
    body.innerHTML = `<p class="error">${escapeHtml(error.message)}</p>`;
  }
}

// ---------------------------------------------------------------- Journal
let journalProject = "";
export async function renderJournal() {
  const root = $("#view-journal");
  const list = projects();
  if (!journalProject && state.projectId && node(state.projectId)?.node_type !== "inbox") journalProject = state.projectId;
  if (journalProject && !node(journalProject)) journalProject = "";
  root.innerHTML = `
    <header class="view-head"><div><p class="eyebrow">DECISIONS, PROBLEMS, LESSONS</p><h1>Project journal</h1></div>
      <div class="view-actions"><select id="journal-project" aria-label="Project"><option value="">All projects</option>${list.map((project) => `<option value="${escapeHtml(project.id)}"${project.id === journalProject ? " selected" : ""}>${escapeHtml(project.title)}</option>`).join("")}</select>
      <select id="journal-kind" aria-label="Entry type"><option value="">All entries</option>${Object.entries(JOURNAL_KINDS).map(([value, label]) => `<option value="${value}">${label}</option>`).join("")}</select></div></header>
    <form class="journal-composer" id="journal-composer">
      <div class="journal-form-row"><select name="kind" aria-label="Entry type">${Object.entries(JOURNAL_KINDS).map(([value, label]) => `<option value="${value}">${label}</option>`).join("")}</select>
      <select name="project_id" aria-label="Project" required><option value="">Choose a project…</option>${list.map((project) => `<option value="${escapeHtml(project.id)}"${project.id === journalProject ? " selected" : ""}>${escapeHtml(project.title)}</option>`).join("")}</select>
      ${state.selectedId && parentId(state.selectedId) ? `<label class="inline-check"><input type="checkbox" name="link" checked> Link to “${escapeHtml(node(state.selectedId).title)}”</label>` : ""}</div>
      <textarea name="body" rows="3" maxlength="20000" placeholder="What did you accomplish? What did you decide and why? What went wrong, what did you try, what comes next?" required></textarea>
      <div class="journal-form-row end"><span class="muted small">Ctrl+Enter to save</span><button type="submit" class="button">Add entry</button></div>
    </form>
    <ol class="journal-list" id="journal-list"><li class="muted">Loading…</li></ol>`;
  loadJournal();
}

async function loadJournal() {
  const kind = $("#journal-kind")?.value || "";
  const listBox = $("#journal-list");
  try {
    let entries;
    if (journalProject) entries = await request(`/projects/${journalProject}/journal${kind ? `?kind=${kind}` : ""}`);
    else entries = (await request("/journal?limit=200")).filter((entry) => !kind || entry.kind === kind);
    listBox.innerHTML = entries.length ? entries.map((entry) => `<li class="journal-entry kind-${escapeHtml(entry.kind)}" data-entry="${escapeHtml(entry.id)}">
      <div class="tl-meta"><span class="kind-badge">${escapeHtml(JOURNAL_KINDS[entry.kind])}</span>${entry.project_title && !journalProject ? `<span class="muted small">${escapeHtml(entry.project_title)}</span>` : ""}${entry.node_title ? `<button type="button" class="text-link small" data-open="${escapeHtml(entry.node_id)}" data-project="${escapeHtml(entry.project_id)}">${escapeHtml(entry.node_title)}</button>` : ""}<time title="${escapeHtml(new Date(entry.created_at).toLocaleString())}">${escapeHtml(new Date(entry.created_at).toLocaleDateString())} · ${escapeHtml(relativeTime(entry.created_at))}</time>
      <button type="button" class="icon-button" data-edit-entry="${escapeHtml(entry.id)}" aria-label="Edit entry">✎</button><button type="button" class="icon-button" data-delete-entry="${escapeHtml(entry.id)}" aria-label="Delete entry">×</button></div>
      <p class="entry-body">${escapeHtml(entry.body)}</p></li>`).join("") : '<li class="muted">No entries yet. Record decisions and lessons here so you can pick projects back up months later.</li>';
  } catch (error) {
    listBox.innerHTML = `<li class="error">${escapeHtml(error.message)}</li>`;
  }
}

async function submitComposer(form) {
  const body = form.elements.body.value.trim();
  const projectId = form.elements.project_id.value;
  if (!body || !projectId) { toast("Choose a project and write the entry"); return; }
  const link = form.elements.link?.checked && state.selectedId && node(state.selectedId) && pathOf(state.selectedId).length > 1
    && projectIdOf(state.selectedId) === projectId ? state.selectedId : null;
  try {
    await request("/journal", { method: "POST", body: { project_id: projectId, node_id: link, kind: form.elements.kind.value, body } });
    form.elements.body.value = "";
    journalProject = projectId;
    renderJournal();
  } catch (error) {
    toast(error.message);
  }
}
function projectIdOf(id) {
  let current = id;
  while (parentId(current)) current = parentId(current);
  return current;
}

// ---------------------------------------------------------------- Outline (checklist)
export const outline = { filter: "all", selected: new Set() };
export function renderOutline() {
  const root = $("#outline-view");
  const project = currentProject();
  if (!project) { root.innerHTML = ""; return; }
  const rows = [];
  const stack = [[project, 0]];
  while (stack.length) {
    const [item, depth] = stack.pop();
    const show = outline.filter === "all" || (outline.filter === "open" ? !DONE_STATUSES.has(item.status) : item.status === "completed");
    if (depth > 0 && show) rows.push([item, depth]);
    for (let index = item.children.length - 1; index >= 0; index -= 1) stack.push([item.children[index], depth + 1]);
  }
  const selected = outline.selected;
  root.innerHTML = `
    <div class="outline-bar"><div class="segmented small" role="group" aria-label="Filter">${["all", "open", "done"].map((value) => `<button type="button" class="seg${outline.filter === value ? " on" : ""}" data-outline-filter="${value}">${{ all: "All", open: "Open", done: "Done" }[value]}</button>`).join("")}</div>
    <span class="muted small">${selected.size ? `${selected.size} selected` : `${rows.length} blocks`}</span>
    ${selected.size ? `<div class="bulk">${["completed", "in_progress", "not_started", "blocked", "paused"].map((status) => `<button type="button" class="chip-button small" data-bulk="${status}">${STATUS_NAMES[status]}</button>`).join("")}<button type="button" class="text-link small" data-bulk-clear>Clear</button></div>` : ""}</div>
    <ul class="outline" role="tree">${rows.map(([item, depth]) => `<li class="outline-row depth-${Math.min(depth, 8)} status-${item.status}${item.id === state.selectedId ? " selected" : ""}" data-row="${escapeHtml(item.id)}" role="treeitem" tabindex="-1">
      <input type="checkbox" data-outline-pick="${escapeHtml(item.id)}"${selected.has(item.id) ? " checked" : ""} aria-label="Select ${escapeHtml(item.title)}">
      <button type="button" class="tick-mini${item.status === "completed" ? " on" : ""}" data-tick="${escapeHtml(item.id)}" aria-label="Toggle complete"></button>
      <span class="type-chip type-${typeOf(item)} small">${TYPE_NAMES[typeOf(item)]}</span>
      <button type="button" class="outline-title" data-select-row="${escapeHtml(item.id)}">${escapeHtml(item.title)}</button>
      <span class="outline-meta">${!isLeaf(item) ? `<span class="muted small">${pct(state.progress.get(item.id))}</span>` : ""}${item.due_date && !DONE_STATUSES.has(item.status) ? `<span class="pill due ${dueClass(item)}">${escapeHtml(relativeDue(item.due_date))}</span>` : ""}<span class="status-chip status-${item.status} small">${STATUS_NAMES[item.status]}</span></span>
    </li>`).join("") || '<li class="muted">Nothing here.</li>'}</ul>`;
}

// ---------------------------------------------------------------- planning helpers
export async function planToday(id) {
  try {
    await request("/plan/items", { method: "POST", body: { node_id: id, plan_date: localToday() } });
    toast(`Added “${node(id)?.title || "block"}” to today`);
    if (state.view === "today") renderToday();
    if (state.view === "week") renderWeek();
  } catch (error) {
    toast(error.message);
  }
}

function refreshPlanning() {
  if (state.view === "today") renderToday();
  if (state.view === "week") renderWeek();
}

// ---------------------------------------------------------------- events
export function install() {
  document.addEventListener("click", async (event) => {
    const target = event.target;
    const inViews = target.closest("#views, #resume-strip, #focus-overlay, #review-dialog, #outline-view");
    if (!inViews) return;
    const open = target.closest("[data-open]");
    if (open) {
      if (target.closest("#review-dialog")) $("#review-dialog").close();
      return emit("open-node", { projectId: open.dataset.project, nodeId: open.dataset.open });
    }
    const tick = target.closest("[data-tick]")?.dataset.tick;
    if (tick) {
      if (node(tick)) emit("toggle-complete", tick);
      else await request(`/nodes/${tick}`).then((item) => setStatuses([{ id: tick, status: item.status === "completed" ? "in_progress" : "completed" }])).catch(() => {});
      return setTimeout(refreshPlanning, 450);
    }
    const plan = target.closest("[data-plan]")?.dataset.plan;
    if (plan) return planToday(plan);
    const unplan = target.closest("[data-unplan]")?.dataset.unplan;
    if (unplan) { await request(`/plan/items/${unplan}`, { method: "DELETE" }).catch((error) => toast(error.message)); return refreshPlanning(); }
    const move = target.closest("[data-move-plan]");
    if (move) return movePlanItem(move.dataset.movePlan, Number(move.dataset.dir));
    if (target.closest("[data-rollover]")) {
      const result = await request("/plan/rollover", { method: "POST", body: { to_date: localToday() } }).catch((error) => toast(error.message));
      if (result) toast(`Moved ${result.moved} block${result.moved === 1 ? "" : "s"} to today`);
      return refreshPlanning();
    }
    const focus = target.closest("[data-focus]")?.dataset.focus;
    if (focus) return emit("open-node", { projectId: null, nodeId: focus, focus: true });
    const start = target.closest("[data-start]")?.dataset.start;
    if (start) { await setStatuses([{ id: start, status: "in_progress" }], { label: "Start" }).catch(() => {}); return loadResume(); }
    if (target.closest("[data-resume-retry]")) { $("#resume-strip").dataset.project = ""; return loadResume(); }
    if (target.closest("[data-close-focus]")) return closeFocus();
    const focusStatus = target.closest("[data-focus-status]")?.dataset.focusStatus;
    if (focusStatus) { await setStatuses([{ id: state.focusId, status: focusStatus }]).catch(() => {}); return renderFocus(); }
    const week = target.closest("[data-week]");
    if (week) { if (week.dataset.week === "0") weekStart = null; return renderWeek(Number(week.dataset.week)); }
    if (target.closest("[data-review]")) return openReview();
    const goalToggle = target.closest("[data-goal-toggle]");
    if (goalToggle) { await request(`/plan/goals/${goalToggle.dataset.goalToggle}`, { method: "PATCH", body: { done: goalToggle.dataset.done !== "true" } }).catch((error) => toast(error.message)); return renderWeek(); }
    const goalDelete = target.closest("[data-goal-delete]")?.dataset.goalDelete;
    if (goalDelete) { await request(`/plan/goals/${goalDelete}`, { method: "DELETE" }).catch(() => {}); return renderWeek(); }
    const deleteEntry = target.closest("[data-delete-entry]")?.dataset.deleteEntry;
    if (deleteEntry && target.closest("#view-journal")) {
      if (!confirm("Delete this journal entry?")) return;
      await request(`/journal/${deleteEntry}`, { method: "DELETE" }).catch((error) => toast(error.message));
      return loadJournal();
    }
    const editEntry = target.closest("[data-edit-entry]")?.dataset.editEntry;
    if (editEntry) return editJournalEntry(editEntry);
    const filter = target.closest("[data-outline-filter]")?.dataset.outlineFilter;
    if (filter) { outline.filter = filter; return renderOutline(); }
    const bulk = target.closest("[data-bulk]")?.dataset.bulk;
    if (bulk) {
      await setStatuses([...outline.selected].map((id) => ({ id, status: bulk })), { label: `Bulk: ${STATUS_NAMES[bulk]}` }).catch(() => {});
      outline.selected.clear();
      return renderOutline();
    }
    if (target.closest("[data-bulk-clear]")) { outline.selected.clear(); return renderOutline(); }
    const row = target.closest("[data-select-row]")?.dataset.selectRow;
    if (row) return emit("open-node", { projectId: state.projectId, nodeId: row, stay: true });
  });

  document.addEventListener("change", (event) => {
    const target = event.target;
    if (target.id === "journal-project") { journalProject = target.value; renderJournal(); }
    if (target.id === "journal-kind") loadJournal();
    const pick = target.dataset?.outlinePick;
    if (pick) { if (target.checked) outline.selected.add(pick); else outline.selected.delete(pick); renderOutline(); }
  });

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (form.id === "goal-form") {
      event.preventDefault();
      await request("/plan/goals", { method: "POST", body: { week_start: weekStart || localToday(), title: form.elements.title.value.trim(), project_id: form.elements.project_id.value || null } }).catch((error) => toast(error.message));
      renderWeek();
    }
    if (form.id === "journal-composer") { event.preventDefault(); submitComposer(form); }
    if (form.id === "focus-note") {
      event.preventDefault();
      const body = form.elements.body.value.trim();
      if (!body) return;
      await request("/journal", { method: "POST", body: { node_id: state.focusId, kind: "note", body } }).catch((error) => toast(error.message));
      form.elements.body.value = "";
      toast("Note saved to the journal");
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      const form = event.target.closest?.("#journal-composer, #focus-note");
      if (form) { event.preventDefault(); form.requestSubmit(); }
    }
  });

  let resumeTimer;
  on("changed", () => {
    if (state.view === "workspace") { clearTimeout(resumeTimer); resumeTimer = setTimeout(loadResume, 900); }
    if (state.focusId) renderFocus();
    if (state.view === "workspace" && state.workspaceMode === "outline") renderOutline();
  });
  on("journal-changed", () => { if (state.view === "journal") loadJournal(); });
}

async function movePlanItem(itemId, direction) {
  const plan = await request(`/plan/day?date=${localToday()}&tz_offset=${tzOffset()}`);
  const ids = plan.planned.map((item) => item.plan_item_id);
  const index = ids.indexOf(itemId);
  const swap = index + direction;
  if (index < 0 || swap < 0 || swap >= ids.length) return;
  [ids[index], ids[swap]] = [ids[swap], ids[index]];
  await request("/plan/reorder", { method: "POST", body: { plan_date: localToday(), ids } }).catch((error) => toast(error.message));
  renderToday();
}

async function editJournalEntry(id) {
  const item = $(`[data-entry="${CSS.escape(id)}"]`);
  const body = $(".entry-body", item);
  const textarea = document.createElement("textarea");
  textarea.value = body.textContent;
  textarea.rows = 4;
  textarea.className = "entry-editor";
  body.replaceWith(textarea);
  textarea.focus();
  const save = async () => {
    const value = textarea.value.trim();
    if (value) await request(`/journal/${id}`, { method: "PATCH", body: { body: value } }).catch((error) => toast(error.message));
    loadJournal();
  };
  textarea.addEventListener("blur", save, { once: true });
  textarea.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) textarea.blur();
    if (event.key === "Escape") { textarea.removeEventListener("blur", save); loadJournal(); }
  });
}

export { savePref, OPEN_STATUSES };
