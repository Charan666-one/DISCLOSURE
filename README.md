# DISCLOSURE — Visual Project Execution Workspace

A private, single-owner workspace for planning and executing personal projects. **The tree is the workspace, the right panel is the control centre, and AI is the planner.** The tracker is the source of truth: built-in machine learning and optional AI assistance (Groq or Claude) only *propose* things, and nothing is saved until you accept it. Hosted deployments use authenticated, persistent server-side SQLite storage rather than browser-only storage.

**Live deployment:** https://disclosure-production-43e97c22.up.railway.app

## Daily use at a glance

- **Workspace:** the selected project is drawn as a top-down execution tree (Project → Phase → Milestone → Task → Subtask, any depth) taking about two thirds of the screen. The project sits on top and its branches spread out below it; smaller branches hang in an indented column, so large projects grow down the page rather than sideways. The right-hand **control panel** shows the selected block in four tabs: **Overview** (status, priority, type, dates, estimated and actual hours, description, tags, notes, sub-blocks, location), **Dependencies** (what it needs first, what it unblocks, add or remove links), **Activity** (history plus journal notes and decisions) and **✦ AI Assist**.
- **Project resume:** opening a project shows its progress, current phase, the block you last worked on, blockers and waits, the last journal note and a **suggested next action** with ▶ Start and ◎ Focus buttons.
- **Tree interactions:** click to select, double-click or <kbd>E</kbd> to rename, <kbd>Tab</kbd>/<kbd>N</kbd> to add a child, <kbd>Enter</kbd>/<kbd>S</kbd> to add a sibling (keep typing and pressing Enter to add several), drag a card onto another card to move it inside, or onto its edge to place it before or after (top or bottom edge in a column, left or right edge for branches side by side). Collapse branches with the ⊖ handle or <kbd>Space</kbd>, zoom with <kbd>Ctrl</kbd>+scroll or <kbd>+</kbd>/<kbd>−</kbd>, pan by dragging the background, press <kbd>0</kbd> to fit, use the minimap for large trees, and <kbd>/</kbd> to search and highlight. Arrow keys follow what is on screen: <kbd>↓</kbd> into and along a branch, <kbd>↑</kbd> back up, <kbd>←</kbd>/<kbd>→</kbd> across to the next branch.
- **Status at a glance:** not started is grey, in progress blue, completed green (and subdued), blocked red, on hold amber; blocks waiting on unfinished prerequisites get a dashed amber outline and a WAITING label. Selecting a block draws its dependency arrows; **Dependencies** in the toolbar shows all of them.
- **Marking work:** tick the ✓ circle on any card, press <kbd>C</kbd>, use the status buttons in the panel, or switch to the **Outline** (<kbd>L</kbd>) checklist for bulk changes. Completing a block with open sub-blocks asks whether to complete them too. Every change is undone with <kbd>Ctrl</kbd>+<kbd>Z</kbd>.
- **Quick capture, from anywhere:** press <kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>Shift</kbd>+<kbd>Space</kbd> (or <kbd>Q</kbd>, <kbd>Ctrl</kbd>/<kbd>⌘</kbd>+<kbd>K</kbd>, the **＋ Capture** button, or the field in the header), type anything and press <kbd>Enter</kbd>. The entry is saved at once, exactly as typed, and sorted into Task, Idea, Completed, Blocker or Note; pick a category yourself if you prefer. DISCLOSURE then suggests what to do with it (“Mark *CPU scheduling* completed”, “Plan it as a project”) and changes a project only when you accept. **Add details…** opens the full task form. The shortcut works while the DISCLOSURE tab is focused.
- **📥 Inbox (<kbd>G</kbd> then <kbd>I</kbd>):** every entry waits here until you file it. Search, filter, edit, change category, accept the suggestion, file it to a project or block, archive or delete, one at a time or in bulk. Everything can be undone.
- **Timeline (in the Inbox view):** what you recorded and changed, by day, with completed, planned and blocked work kept apart.
- **Offline:** while the app is open, entries typed without a connection are kept on the device and sent once when it returns.
- **Focus mode (<kbd>F</kbd>):** one block on screen with its description, prerequisites, steps, a journal note box and completion controls.
- **Today:** your plan for the day (blocks referenced, never copied), unfinished work from earlier days, overdue and due today, suggested next actions, high priority, the **deadline radar** (next 7 days, blocked, waiting) and local forecasts. <kbd>T</kbd> or ☀ Today adds the selected block to today's plan.
- **Week:** weekly objectives, a 7-day plan, completed and unfinished work, deadlines and progress per project, plus the optional ✦ Weekly review.
- **Journal:** record what you accomplished, decisions, problems, solutions tried, next steps and observations, per project and optionally per block, so you can pick a project back up months later.
- **Nothing is lost by accident:** deleting moves a block or project to **⋯ → Recently deleted** for 30 days, and <kbd>Ctrl</kbd>+<kbd>Z</kbd> restores it with its IDs, children, dependencies, journal and history.
- **Own your data:** **⋯ → Export data** downloads everything (projects, dependencies, history, journal, plans, weekly goals, captured entries) as JSON; **Import data** loads an export as copies.
- **Automatic backups:** a verified SQLite backup at startup and every 24 hours, keeping the newest 14 (configurable).
- **Stay signed in:** sessions slide forward while you use the app (7 days by default, capped at 30) and each device keeps its own session.

Press <kbd>?</kbd> in the app for every keyboard shortcut. The user manual (setup, every feature, a daily routine and troubleshooting) is in the app under **⋯ → User manual (PDF)**, and at [`frontend/manual/DISCLOSURE-User-Manual.pdf`](frontend/manual/DISCLOSURE-User-Manual.pdf).

## AI and machine learning

Two layers, both designed around one rule: **suggestions never change your data on their own.**

**1. Local ML: always on, private, free.** Runs inside the app on your own history (`backend/insights.py`, pure Python, no external calls). It gets better as you complete more blocks.

| Feature | Where | How it works |
|---|---|---|
| **Suggested next actions** | Today view, project resume | Ranks open, unblocked blocks by deadline urgency, priority, momentum (already in progress), how many blocks it unblocks, project focus and project risk. Every suggestion shows *why* it was ranked. |
| **Project forecasts** | Today view, Overview tab | Projects a finish date from your completion pace over the last 14 days (or average pace since start) and compares it with the deadline: *on track*, *at risk* (up to a week late), *off track*, *overdue*. |
| **Duration estimates** | Overview tab | k-nearest-neighbour regression over TF-IDF text similarity of your completed blocks, falling back to blocks of the same type, then to your overall median. |
| **Honest evaluation** | `GET /api/insights` | The duration model is scored by leave-one-out mean absolute error against a plain-median baseline, and the panel says whether it is actually beating the baseline. Nothing is evaluated until there are at least 5 completed blocks. |
| **Patterns** | Today view | Weekly completion sparkline (8 weeks), most productive weekday, on-time rate, typical time to complete, and in-progress blocks idle for 2+ weeks. |
| **Tag suggestions and duplicate detection** | `GET /api/insights/suggest` | As you type, similar existing blocks vote for tags; a near-identical block (cosine similarity ≥ 0.75) shows a duplicate warning. |
| **Similar blocks** | Overview tab | Related blocks in any project, for reuse and cross-reference. |
| **Offline quick capture** | Capture (<kbd>Q</kbd>) | Rule-based parser for `#tags`, `!high` / `!low` / `p1`–`p5`, `today`, `tomorrow`, `friday`, `next week`, `end of month`, `in 3 days`, ISO dates, and `started`. |

**2. AI assistance: optional, opt-in.** Works with either of two providers (`backend/ai.py`), each through its official SDK:

- **Groq** (`groq` SDK), default model `openai/gpt-oss-120b`: very fast (about a second per request) and inexpensive, with a free tier.
- **Claude** (`anthropic` SDK), default model `claude-opus-5-5`: Anthropic's model, stronger on nuanced planning and coaching.

Both use strict structured outputs, so replies always match a JSON schema and re-checked by the server (dates, priorities, parent IDs and focus items must exist in your tracker).

The two primary AI operations:

| Operation | Where | What you get |
|---|---|---|
| **Complete project tree generation** (`POST /api/ai/generate-tree`) | **✦ Generate** in the header, or **✦ Plan this branch** for the selected block | Describe the project (optionally a deadline, hours per week and level of detail). The AI returns a validated tree: overview, objectives, phases, milestones, tasks and subtasks with descriptions, priorities, estimates, due dates, dependencies and risks, in execution order. You see a **preview** where you can rename blocks, change their type, untick branches or **regenerate with feedback**. Nothing is saved until you press **Approve and save**, which writes the whole tree in one transaction (undo with <kbd>Ctrl</kbd>+<kbd>Z</kbd>). It never overwrites an existing project; for a branch it adds new blocks and skips what is already there. |
| **Quick task assignment** (`POST /api/ai/quick-task`) | **＋ Capture** → **Add details…** | Extracts the title, description, project and parent block, priority, deadline, estimate and explicitly mentioned prerequisites from one sentence. You confirm before saving. When the place is ambiguous it asks a clarification question with candidates instead of guessing. Never creates more than one task. Untick *Let … read entries the offline rules can't place* (or turn AI off) to use the offline parser. |
| **Reading an entry** (`POST /api/captures/{id}/interpret`) | Automatic, or **✦ Ask AI** in the Inbox | Runs after the entry is saved, and only when the offline rules cannot place it (or it is long or has several instructions). Proposes a category and one action on an existing block, a new task, or a plan with preview. Never changes a project; if the provider fails, the entry and its offline suggestion stay. |

**✦ AI Assist tab** (selected block): break into subtasks, improve the description, suggest missing steps, identify blockers, recommend next actions and reorganize the branch into groups. Each returns a proposal you apply or ignore. **✦ Weekly review** (Week view) writes a short review from your week's facts.

Ordinary operations (create, edit, move, complete, delete, priorities, dependencies, notes, planning) never call an AI model.

**Claude first, Groq as backup, manual always.** In *Automatic* mode Claude answers every AI request. If Claude fails (outage, rate limit, rejected or expired key) and a Groq key is saved, Groq answers that request instead and the app says so. If no AI can answer, or AI is off, every AI feature has a manual path that does the same job:

| AI feature | Manual path (no AI) |
|---|---|
| ✦ Generate / ✦ Plan this branch | **✎ Write an outline**: type the plan as an indented list (markers `!high`, `!low`, `p1`–`p5`, `3h`, `2027-01-15`). It gets the same preview, editing and one-step save. The dialog opens on the outline automatically when AI is off, and offers it whenever an AI request fails. |
| Quick capture | Offline rules pick the category, find the matching block and read dates, priorities, estimates and `#tags`. File, edit or link every entry by hand in the Inbox. |
| AI Assist: break into subtasks, missing steps | **Manual tools → Add sub-blocks**: one per line, indent to nest. |
| AI Assist: next actions, blockers | **Manual tools** lists the branch's actionable blocks (in progress, overdue, nearest deadline, priority) and everything blocked, waiting, overdue or on hold, computed from your data. |
| AI Assist: improve description, reorganize | **Edit description** jumps to the field; drag and drop or *Move to…* reorganizes. |
| Weekly review | An offline review built from the same facts: wins, what needs attention, focus items, advice and a reflection question. |

**Turning AI on, the easy way:** open **More → ✦ AI settings** in the app, paste a Groq key (console.groq.com) or an Anthropic key (console.anthropic.com), and press **Save and test**. You can switch provider (Automatic, Groq, Claude, Off), set a model, and replace or remove keys there at any time. Keys are encrypted in the database with a key derived from `SESSION_SECRET`, are never sent back to the browser (only the last 4 characters are shown) and are excluded from exports. If `SESSION_SECRET` ever changes, the app asks you to enter saved keys again.

**Or on the server:** set `GROQ_API_KEY` or `ANTHROPIC_API_KEY` (Railway: *Variables*; locally: `.env` or your shell). On your own computer you can instead sign in with `ant auth login` and set `DISCLOSURE_AI=on`. Keys and choices saved in the app take priority over these variables; removing them in the app falls back to the variables.

If both providers have keys, Automatic uses Claude with Groq as its backup; choosing Claude or Groq explicitly in AI settings (or `DISCLOSURE_AI_PROVIDER`) uses only that provider, with no backup. Without a key, the AI buttons switch to their manual paths and everything else works. `DISCLOSURE_AI=off` on the server turns AI off even with a key (it overrides the in-app setting), and `DISCLOSURE_AI_MODEL` changes the model (a Claude model ID is ignored while Groq is active, and the other way round). Claude requests use the server-side refusal fallback, so a declined request is retried on a fallback model automatically.

**Privacy and cost:** only what a feature needs is sent: block titles, descriptions, statuses, dates and paths (and, for the weekly review, a summary of the week's activity). **Notes are never sent.** Each action is one API request billed to your Groq or Anthropic account; the weekly review and breakdown are the largest, and quick add uses low effort to stay cheap and fast.

**Groq free tier:** a free Groq key allows about 8,000 tokens per minute, and one full plan uses roughly 5,000. The app keeps each Groq request inside that budget, and it retries automatically if Groq refuses a request as too large or returns malformed output. If you generate several plans back to back, Groq may ask you to wait a minute; the app shows that message instead of failing silently. A typical plan takes 5–20 seconds on Groq.

## Run locally

Requires Python 3.10+. From the project directory, run:

```bash
./run.sh
```

The launcher creates `.venv` and installs dependencies if needed. On first run, it prompts you to create a sign-in password and saves the password hash and session secret in the ignored, permission-restricted `.env` file. Later runs reuse those settings. Open [http://127.0.0.1:8000](http://127.0.0.1:8000); press **Ctrl+C** in the terminal to stop the app.

### Manual setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 -m backend.password_hash
```

Set the complete Argon2id hash printed above and a random session secret as environment variables, then start the app:

```bash
export APP_ENV=development
export GOAL_TRACKER_DB="$PWD/data/goals.db"
export AUTH_PASSWORD_HASH='<paste the complete generated hash here>'
export SESSION_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export ALLOWED_HOSTS='localhost,127.0.0.1,testserver'
python3 -m uvicorn backend.main:app --reload --reload-dir backend --reload-dir frontend --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). SQLite data is stored in `data/goals.db` by default. Set `GOAL_TRACKER_DB` to choose another database path. Never commit `.env`, password hashes, session secrets, database files, or backups.

`run.sh` also accepts `PORT=8080 ./run.sh` (trusted origins follow the port automatically) and `NO_RELOAD=1 ./run.sh` for a lighter process without auto-reload.

### Development commands

```bash
make install        # runtime + dev dependencies (pytest, httpx, pyflakes)
make test           # lint + backend tests + frontend layout tests
make backup         # create a verified backup now
make backups        # list local backups
make prune-backups  # delete backups beyond the retention count
```

CI (`.github/workflows/ci.yml`) runs the same checks on every push and pull request. Runtime dependencies live in `requirements.txt` (what Railway installs); test tooling lives in `requirements-dev.txt`.

## Environment variables

| Variable | Required | Purpose |
|---|---:|---|
| `APP_ENV` | No | `development` or `production`; defaults to development. |
| `GOAL_TRACKER_DB` | Production | Absolute SQLite path. Railway uses `/data/goals.db`. |
| `GOAL_TRACKER_BACKUP_DIR` | No | Backup directory; defaults beside the database in `backups/`. |
| `GOAL_TRACKER_REMOTE_BACKUP_BUCKET` | No | Optional S3-compatible bucket for an independent verified backup copy. |
| `GOAL_TRACKER_REMOTE_BACKUP_PREFIX` | No | Optional object-key prefix; defaults to `disclosure`. |
| `GOAL_TRACKER_REMOTE_BACKUP_REGION` | No | Optional S3 region. |
| `GOAL_TRACKER_REMOTE_BACKUP_ENDPOINT_URL` | No | Optional S3-compatible endpoint; production endpoints must use HTTPS. |
| `AUTH_PASSWORD_HASH` | Yes | Argon2id hash produced by `python3 -m backend.password_hash`. |
| `SESSION_SECRET` | Yes | Random secret of at least 32 bytes, preferably at least 48 bytes. |
| `ALLOWED_HOSTS` | Production | Comma-separated explicit hostnames; wildcard hosts are rejected. |
| `TRUSTED_ORIGINS` | Production | Comma-separated exact HTTPS origins, for example `https://disclosure.example.com`; wildcard origins are rejected. |
| `SESSION_TTL_HOURS` | No | Idle session lifetime, 1–720 hours; defaults to 168 (7 days). Active sessions renew automatically up to a 30-day absolute limit. |
| `GOAL_TRACKER_AUTO_BACKUP_HOURS` | No | Interval for automatic verified backups; defaults to 24. `0` disables them. |
| `GOAL_TRACKER_BACKUP_RETENTION` | No | Number of timestamped local backups to keep; defaults to 14. |
| `GROQ_API_KEY` | No | Enables the optional AI features (smart quick add, AI breakdown, weekly review) with Groq. |
| `ANTHROPIC_API_KEY` | No | Enables the same features with Claude. Used in preference to Groq when both are set. |
| `DISCLOSURE_AI_PROVIDER` | No | `auto` (default), `groq` or `anthropic`. |
| `DISCLOSURE_AI` | No | `off` disables AI even when a key is present; `on` forces Claude on when credentials come from `ant auth login`. |
| `DISCLOSURE_AI_MODEL` | No | Model ID override; defaults to `openai/gpt-oss-120b` (Groq) or `claude-opus-5-5` (Claude). |

S3 credentials are obtained through the standard AWS SDK credential chain (for example, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` environment variables or an assigned role). Credentials are never stored in source code or printed by the backup command. Remote backup configuration is optional and is not required for application startup.

Production startup validates the password hash, session secret, absolute database path, explicit allowed hosts, and environment name. API documentation is disabled in production. Cookies use `Secure` and `HttpOnly` protections in production.

State-changing browser API requests validate a canonical trusted `Origin`, or the origin extracted from `Referer` when `Origin` is absent. If both headers are absent, the route's existing CSRF checks still apply; missing or invalid CSRF proof is rejected. Login attempts are reserved atomically in SQLite, with a one-hour per-IP window and a bounded 24-hour account-wide escalation window. A successful login clears the corresponding counters.

Signing in rotates the session of the browser that signs in; other devices keep their sessions (at most 10 concurrent sessions, oldest revoked first). Sessions renew once half of their lifetime is used and never exceed 30 days from sign-in.

## Railway deployment

Create a Railway service from `Charan666-one/DISCLOSURE` on the `main` branch:

1. Set build command: `pip install -r requirements.txt`.
2. Set start command: `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`.
3. Add a persistent volume mounted at `/data`.
4. Set `GOAL_TRACKER_DB=/data/goals.db`.
5. Set `APP_ENV=production`, `ALLOWED_HOSTS=<your-public-hostname>`, `TRUSTED_ORIGINS=https://<your-public-hostname>`, `AUTH_PASSWORD_HASH=<Argon2id hash>`, `SESSION_SECRET=<high-entropy secret>`, and `GOAL_TRACKER_BACKUP_DIR=/data/backups`.
6. Optionally configure `GOAL_TRACKER_REMOTE_BACKUP_BUCKET`, `GOAL_TRACKER_REMOTE_BACKUP_PREFIX`, and `GOAL_TRACKER_REMOTE_BACKUP_REGION`; provide S3 credentials through Railway variables or another supported AWS SDK credential source. Set `GOAL_TRACKER_REMOTE_BACKUP_ENDPOINT_URL` only for an S3-compatible service with an HTTPS endpoint.
7. Configure the health check path as `/api/health`.
8. Redeploy. The application listens on Railway's assigned `$PORT`.

Railway environment variables and volume data are both required: neither should be recreated during a redeploy. `.env`, SQLite databases, and backup files must remain out of source control.

## Backup and restoration

The running application creates a verified backup at startup when the newest one is older than `GOAL_TRACKER_AUTO_BACKUP_HOURS`, re-checks hourly, prunes local copies beyond `GOAL_TRACKER_BACKUP_RETENTION`, and uploads each new backup to the remote bucket when one is configured. A backup failure is logged and never stops the app.

Create a verified SQLite online backup manually with the application stopped or running:

```bash
python3 -m backend.backup create
python3 -m backend.backup list
python3 -m backend.backup prune --keep 14
python3 -m backend.backup verify /absolute/path/to/disclosure-backup.sqlite3
```

The backup command uses SQLite's online backup API, so it includes committed data from a live WAL database; it never copies the active database file directly. It writes a timestamped, non-overwriting local backup to `GOAL_TRACKER_BACKUP_DIR` or a `backups/` directory beside the primary database, verifies its integrity, and restricts file permissions. If an S3-compatible bucket is configured, it then uploads the verified file with a SHA-256 checksum and conditional non-overwrite request. An upload failure is reported as an error while the verified local backup is retained.

On Railway, `/data/backups` and `/data/goals.db` share the same persistent volume and are **not** independent disaster recovery. An independent copy is available only after configuring a separate S3-compatible bucket/account or service and successfully testing an upload. When a bucket and credentials are configured on the service, the automatic backups upload there too; the in-app **Export data** download is another quick off-site copy.

### Recovery workflow

1. Stop the application so no process is writing to the database.
2. Retrieve the selected object from the independent destination to a local file or the deployment environment's temporary storage. For S3, use the configured SDK credentials and the matching bucket/key.
3. Verify the retrieved file before restoring:

   ```bash
   python3 -m backend.backup verify /absolute/path/to/retrieved-backup.sqlite3
   ```

4. Restore the selected backup while the application remains stopped:

```bash
python3 -m backend.backup restore /absolute/path/to/retrieved-backup.sqlite3 --confirm
```

5. The restore command validates the source and staged database, then creates a verified pre-restore backup of the current database before replacing it. If validation or pre-restore backup creation fails, replacement does not proceed.
6. Restart the application and check `/api/health`.
7. Sign in and verify expected projects and history are present; confirm that a new change persists after an application restart.

Keep the independent copy separate from `/data`, test restoration regularly, and retain Railway volume snapshots as an additional recovery layer. Never restore or copy a live WAL database file as if it were a standalone database.

## Technical architecture

```text
Browser: vanilla ES modules, SVG tree (no build step)
    | JSON over same-origin HTTP (session cookie + CSRF header)
FastAPI routers: main.py (core), workspace.py (execution, planning), ai_routes.py (AI)
    | service layer: db.py (validation, cycle checks), tree.py (progress), tree_builder.py
SQLite (WAL, foreign keys, transactions)
```

- **Data layer:** `backend/db.py` owns the schema, versioned migrations (`PRAGMA user_version`), node insertion, status side effects, event recording and the dependency rules (cycle checks over both `depends_on` and `blocks`, no prerequisites between a block and its own ancestors or descendants, and moves that would create one are refused).
- **Tree engine:** `backend/tree.py` loads all nodes once per request and computes hierarchy, progress and counts in memory, iteratively, so deep trees never hit recursion limits.
- **Execution and planning:** `backend/workspace.py` serves dependency detail, activity, project resume, next actions, the journal, daily and weekly plans, weekly goals and capture. No AI.
- **Quick capture:** `backend/capture_rules.py` reads an entry offline (category, matching block, proposed action); `backend/captures.py` stores entries, applies approved actions, reverts them and serves the timeline.
- **AI service:** prompts live in `backend/prompts.py`; `backend/ai.py` is the one provider-independent client (Groq or Claude, strict structured outputs) that returns parsed proposals; `backend/tree_builder.py` repairs and validates generated trees (unknown parents, loops, depth, type order, dates, dependency cycles) and persists approved trees in one transaction; `backend/ai_routes.py` exposes the endpoints. The AI never writes to the database: only the approval endpoints do, after the user confirms.
- **Frontend (`frontend/v2/`):** `core.js` (API, store, optimistic updates with rollback, undo), `tree-layout.mjs` (vertical layout, arrow-key navigation and orthogonal connectors), `tree-view.js` (SVG rendering with viewport culling, zoom/pan/fit, minimap, drag and drop, inline editing, dependency overlay), `panel.js` (control panel tabs), `views.js` (resume, focus, Today, Week, Journal, outline), `dialogs.js` (generate preview, settings, trash, export/import), `capture.js` and `capture-queue.mjs` (quick capture, offline queue), `inbox.js` (Inbox and timeline), `hero.js`, `hero-art.mjs`, `hero-math.mjs` and `hero.css` (the 3D blueprint on the sign-in screen: scene and input, SVG drawings, projection maths, styles), `app.js` (sign-in, routing, keyboard).
- **Performance:** only cards inside the viewport (plus a margin) are drawn, so a 1,135-block project opens in about 40 ms and pans smoothly; updates are applied locally first and synced in the background instead of reloading everything.
- **Authentication:** one Argon2id password hash, sliding server-side sessions, HTTP-only cookies, an independent CSRF token and bounded login attempts. A strict Content Security Policy (`script-src 'self'; style-src 'self'`) forbids inline scripts and styles.
- **Insights engine:** `backend/insights.py` computes rankings, forecasts, patterns, TF-IDF similarity and duration estimates in memory. Read-only.

## Database schema

| Table | Purpose |
|---|---|
| `nodes` | Hierarchy (self-referencing `parent_id`, sibling `position`), `node_type`, status, priority, dates, `estimate_hours`, `actual_hours`, `completed_at`, progress override, description, tags, notes, metadata. |
| `dependencies` | Typed edges independent of the hierarchy: `depends_on`, `blocks`, `related`. |
| `events` | Append-only activity history (creation, status changes, edits, moves, plan additions, deletions with restorable snapshots). |
| `journal_entries` | Journal notes per project, optionally linked to a block (`accomplished`, `decision`, `problem`, `solution`, `next_step`, `observation`, `note`). |
| `captures` | Everything typed into quick capture: original and edited text, category, state (`inbox`, `processed`, `archived`), the suggestion, and what was done with it. Client-generated IDs make retries safe. |
| `plan_items` | Daily plan references to existing blocks (`node_id`, `plan_date`, `position`); never copies. |
| `weekly_goals` | Weekly objectives, optionally linked to a project. |

Migrations are additive and versioned: opening a V1 database adds the new columns and tables, backfills `completed_at` from history, and keeps every node, ID, dependency and event. Deleting a block cascades to its plan items, detaches journal entries (kept on the project) and keeps its history.

### Hierarchy and dependency model

Hierarchy and dependencies are separate concepts. *Project → Development → Model Training* is hierarchy (parent and child). *Model Evaluation depends on Model Training* is a dependency (an edge in `dependencies`). A block cannot depend on its own parent, ancestors, children or descendants, prerequisite cycles are refused (including mixed `depends_on`/`blocks` cycles), and moving a block is refused if it would create such a link.

**Progress** is derived from the structure ("Work items", the default, set in **⋯ → Settings**):

1. a completed block counts as 100%; cancelled blocks are left out entirely;
2. a block without (non-cancelled) children is one work item: 0%, or its optional partial percentage;
3. any other block is the average of its children weighted by how many work items each contains.

So a phase with 10 tasks weighs five times more than one with 2, and nothing is counted twice. *Equal* (each child counts the same) and *Weighted by priority* remain available. The server (`backend/tree.py`) and browser (`frontend/v2/progress.mjs`) use the same calculation, covered by tests on both sides.

## API specification

All endpoints are under `/api`; request/response bodies are JSON.

| Method and path | Behavior |
|---|---|
| `GET /api/health` | Public database-aware health check. |
| `GET /api/auth/csrf` | Issue a SameSite CSRF cookie token. |
| `GET /api/auth/session` | Report whether the current server-side session is authenticated. |
| `POST /api/auth/login` | Verify the configured Argon2id password and create a session. |
| `POST /api/auth/logout` | Revoke the current session and delete authentication cookies. |
| `GET /api/nodes?aggregation=leaves\|equal\|weighted` | Return the complete nested hierarchy with calculated progress. |
| `POST /api/nodes` | Create a root or child node. |
| `GET /api/nodes/{id}` | Read a node and its direct relationships. |
| `PATCH /api/nodes/{id}` | Update fields, move/reorder the node, or set/clear its progress override. |
| `DELETE /api/nodes/{id}` | Delete a node and descendants; event history is retained. |
| `POST /api/nodes/{id}/reset-layout` | Clear saved canvas positions for that node and its descendants and record the reset in history. |
| `GET /api/nodes/{id}/history` | Return the append-only event history for a node. |
| `POST /api/nodes/{id}/dependencies` | Add a typed dependency/relationship. |
| `DELETE /api/nodes/{id}/dependencies/{target_id}?kind=...` | Remove a typed edge. |
| `GET /api/agenda?today=YYYY-MM-DD&days=7&tz_offset=...` | Cross-project focus lists (overdue, due soon, in progress, blocked), recent activity, and stats (completed this week, day streak). |
| `GET /api/trash` | Deleted subtrees from the last 30 days that can still be restored. |
| `POST /api/trash/{event_id}/restore` | Restore a deleted subtree with its original IDs, dependencies and history links. |
| `GET /api/export?include_history=true` | Download every node, dependency and event as JSON. |
| `POST /api/import` | Import an export as new project copies with fresh IDs (16 MB limit; prerequisite cycles are skipped). |
| `GET /api/insights?today=...&tz_offset=...` | Local ML overview: ranked next actions with reasons, project forecasts, patterns and duration-model evaluation. |
| `GET /api/nodes/{id}/insights` | Forecast, duration estimate, similar blocks and suggested tags for one block. |
| `GET /api/insights/suggest?title=...&description=...&tags=...` | Tag suggestions and similar/duplicate blocks for text being typed. |
| `POST /api/assist/parse` | Turn one line of text into a draft block (AI provider when enabled, offline rules otherwise). Never saves. |
| `GET /api/settings/ai` | AI settings: provider, model, where each key comes from (never the key itself) and the active status. |
| `PUT /api/settings/ai` | Change provider, model or keys. Omitted fields are unchanged; `null` or `""` removes a saved value. |
| `POST /api/settings/ai/test` | Make one tiny request to confirm the active key and model work. |
| `GET /api/ai/status` | Whether AI features are enabled, which provider and model, and why not. |
| `POST /api/ai/nodes/{id}/breakdown` | The AI proposes sub-blocks for a block. Never saves. |
| `POST /api/ai/review` | The AI writes a weekly review from computed facts. Never saves. |
| `POST /api/ai/plan` | The AI drafts a complete plan (phases, tasks, steps, dates, dependencies, risks) for a new goal or an existing block. Dates are clamped to the start date and deadline. Never saves. |
| `POST /api/plans/apply` | Create a reviewed plan in one transaction, either as a new project (`project`) or under an existing block (`parent_id`). At most 400 blocks. |
| `POST /api/bulk/status` | Set the status of many blocks at once. With `cascade: true`, completing a block also completes its open sub-blocks. Returns each previous status for undo. |
| `POST /api/nodes/{id}/children` | Create several children at once in one transaction (used to accept a breakdown). |
| `GET /api/dependencies` | Every dependency edge (for drawing arrows). |
| `GET /api/nodes/{id}/dependencies` | Prerequisites, dependents and related blocks, whether it is waiting and on what. |
| `GET /api/nodes/{id}/activity?include_children=` | Events and journal entries for a block, newest first. |
| `GET /api/projects/{id}/resume` | Project resume: progress, last activity, last active task, current phase, blockers, next action, last journal note. |
| `GET /api/next-actions` | Ranked open, actionable blocks with reasons. |
| `GET/POST /api/journal`, `PATCH/DELETE /api/journal/{id}`, `GET /api/projects/{id}/journal` | Project journal. |
| `GET /api/plan/day`, `POST /api/plan/items`, `DELETE /api/plan/items/{id}`, `POST /api/plan/reorder`, `POST /api/plan/rollover` | Daily plan (references to blocks), carry-over of unfinished items. |
| `GET /api/plan/week`, `POST/PATCH/DELETE /api/plan/goals` | Weekly plan, objectives and per-project progress. |
| `POST /api/capture` | Save one captured task (to a parent, or the Inbox), optionally planned for today. No AI. |
| `POST /api/captures`, `GET /api/captures` | Save an entry as typed (idempotent by `id`, no AI); search and filter entries. |
| `PATCH`, `DELETE /api/captures/{id}` | Edit the text or category; delete (recoverable). |
| `POST /api/captures/{id}/interpret`, `/apply`, `/reopen` | Ask AI for a proposal; carry out one approved action; undo it and return the entry to the Inbox. |
| `POST /api/captures/bulk` | File, recategorize, archive, delete or reopen many entries. |
| `GET /api/timeline` | Entries, journal and block changes in time order, filtered by project and outcome. |
| `POST /api/ai/generate-tree` | Generate a validated project tree proposal. Never saves. |
| `POST /api/trees/apply` | Save an approved tree (new project or under a block) in one transaction, with dependency validation. |
| `POST /api/ai/quick-task` | Draft one task from a sentence (AI or offline rules), with clarification when ambiguous. Never saves. |
| `POST /api/ai/nodes/{id}/assist` | AI Assist actions: `improve_description`, `missing_steps`, `blockers`, `next_actions`, `reorganize`. Never saves. |
| `POST /api/nodes/{id}/reorganize` | Apply an approved regrouping of a block's children. |

Status values are `not_started`, `in_progress`, `blocked`, `completed`, `paused`, and `cancelled`. Invalid values, missing IDs, invalid parent moves, and dependency cycles return explicit HTTP errors.

## Frontend component structure

```text
frontend/index.html          application shell, dialogs and accessible controls
frontend/v2/styles.css       token-based dark and light themes, layout, tree and panel styles
frontend/v2/core.js          API client, tree store, optimistic updates with rollback, undo, event bus
frontend/v2/tree-layout.mjs  vertical (top-down) tree layout, card sizes per type, orthogonal connectors
frontend/v2/progress.mjs     client-side progress (same rules as the server)
frontend/v2/outline.mjs      manual tree building: indented outline to a typed tree (no AI)
frontend/v2/tree-view.js     SVG tree: culling, zoom/pan/fit, minimap, drag and drop, inline add/rename, search
frontend/v2/panel.js         control panel: Overview, Dependencies, Activity, AI Assist
frontend/v2/views.js         project resume, focus mode, Today, Week, Journal, outline checklist
frontend/v2/dialogs.js       AI tree preview, AI settings, settings, trash, export/import, shortcuts
frontend/v2/capture.js       quick capture, suggestions, task details
frontend/v2/capture-queue.mjs offline queue for captured entries
frontend/v2/inbox.js         Inbox and timeline
frontend/v2/app.js           sign-in, data loading, project switching, views and keyboard shortcuts
```

The UI is vanilla JavaScript ES modules with no build step and no framework, matching the existing stack. Each root block is a project; existing projects open unchanged in the new tree.

### UI requirements and acceptance criteria

| Requirement | Coverage |
|---|---|
| Existing data intact | Versioned additive migration tested on a V1 database; IDs, nodes, dependencies and events kept. |
| Meaningful hierarchical tree | Connected tidy layout with orthogonal connectors and per-type card styles; no overlaps (tested up to 2,000+ blocks). |
| Selection drives the control panel | Click or keyboard selection updates all four tabs. |
| Create, edit, move, delete | Inline add child/sibling, rename, drag and drop with before/after/inside zones, delete with confirmation and undo. |
| Dependencies independent of hierarchy, no cycles | Separate table and rules; cycles and ancestor/descendant links refused (API tests). |
| AI tree generation with preview and approval | Validated proposal, editable preview, regenerate with feedback, single-transaction save. |
| Quick task assignment | AI or offline extraction, clarification when ambiguous, manual fallback, Inbox. |
| No AI on ordinary updates | Ordinary endpoints never call a model (tested by making the AI client fail during workspace tests). |
| Correct progress | Work-item calculation shared by server and browser, documented above and tested. |
| Large trees | Viewport culling; 1,135-block project opens in ~40 ms. |
| Authentication and security intact | Same sessions, CSRF and CSP; all existing tests pass. |

## Development milestones

1. **Core tracker:** SQLite model, hierarchy and dependency CRUD, cycle checks, history, progress aggregation. Done.
2. **V2 workspace:** visual execution tree with a contextual control panel, drag and drop, minimap, culling, themes. Done.
3. **AI planner:** whole-tree generation with preview and approval, quick task capture, AI Assist actions. Done.
4. **Execution intelligence:** project resume, focus mode, deadline radar, structural progress, journal. Done.
5. **Planning:** daily plan, weekly objectives and review, carry-over. Done.
6. **Next:** critical-path analysis, time tracking against estimates, what-if scheduling; recommendations stay user-approved.

## Testing strategy

Run everything with `make test` (also run by GitHub Actions on every push).

- **Backend (`pytest`, 186 tests):** `test_tracker.py` and `test_features.py` (hierarchy, progress, history, trash, export/import, sessions, backups); `test_v2_data.py` (V1→V2 migration, mixed-kind cycles, parent/child dependency rules, move checks, completion timestamps, effort fields, work-item progress); `test_v2_workspace.py` (dependency detail, activity, resume, journal, daily and weekly plans, rollover, capture and the Inbox, all with the AI client forced to fail to prove no model calls); `test_v2_ai.py` (tree generation repair and validation, approval in one transaction, quick task with clarification, assist actions, invented IDs rejected); `test_ai_insights.py` (local ML and provider handling); `test_ai_fallback.py` (Claude first with Groq as backup, both failing, no backup for refusals or an explicit provider, offline weekly review). `test_captures.py` (categories, matching, idempotent saving, apply and undo, AI failure, bulk, timeline, trash and export).
- **Frontend (`node --test tests/test_v2_frontend.mjs`):** layout correctness and speed on deep and wide trees, connectors, type mapping, progress parity with the server, the shared store, the offline capture queue, error formatting, module import consistency and the no-inline-styles CSP rule.
- **Browser checks (Playwright, run during development):** sign-in, keyboard navigation, inline add/rename, complete and undo, dependency linking, journal entries, drag and drop, search, outline bulk marking, focus mode, capture, Today/Week/Journal, real Groq tree generation and AI Assist, a 1,135-block project, and dark, light and phone layouts.

