# DISCLOSURE — Personal Goal Tracker

A private, local-first goal and progress tracker. The tracker is the source of truth: built-in machine learning and optional AI assistance (Groq or Claude) only *propose* things, and nothing is saved until you accept it. Hosted deployments use authenticated, persistent server-side SQLite storage rather than browser-only storage.

**Live deployment:** https://disclosure-production-43e97c22.up.railway.app

## Daily use at a glance

- **Today's focus:** the panel at the top collects *overdue*, *due in the next 7 days*, *in motion* and *blocked* blocks across every project. Click any item to jump straight to it on its map. The header shows projects, blocks in motion, blocks completed this week, and your current day streak (consecutive days with any recorded activity).
- **Keyboard first:** press <kbd>?</kbd> in the app for the full list. Highlights: <kbd>/</kbd> search, <kbd>N</kbd> add child, <kbd>S</kbd> add sibling, <kbd>E</kbd> edit, <kbd>C</kbd> complete/reopen, <kbd>L</kbd> map/checklist, arrow keys move around the tree, <kbd>[</kbd>/<kbd>]</kbd> switch project, <kbd>Del</kbd> delete, <kbd>Ctrl</kbd>+<kbd>Z</kbd> undo.
- **Marking progress, fast:**
  - **Tick on the map:** every card has a ✓ circle. Click it to complete the block, or click again to reopen it.
  - **Checklist view:** press <kbd>L</kbd> or click **☑ Checklist** to see the whole project as an indented to-do list with a done circle, status dropdown, progress and due date on every row. <kbd>↑</kbd>/<kbd>↓</kbd> move between rows and <kbd>X</kbd> or <kbd>Space</kbd> ticks the focused one. Filter by *All*, *Open* or *Done*.
  - **Bulk marking:** tick the boxes on the left (or *All*) and mark every selected block *Complete*, *In progress*, *Not started*, *Blocked* or *Paused* at once.
  - **Finish a whole branch:** completing a block that still has open sub-blocks asks whether to complete them too.
  - **Detail panel:** one-click status buttons, plus 0/25/50/75/100% progress buttons next to the slider.
  - **Undo:** every marking action, single or bulk, is undone with <kbd>Ctrl</kbd>+<kbd>Z</kbd>.
- **Nothing is lost by accident:** deleting a block or project moves it to **More → Recently deleted** for 30 days, and <kbd>Ctrl</kbd>+<kbd>Z</kbd> restores it with its original IDs, children, dependencies and history.
- **Own your data:** **More → Export data** downloads a JSON file of all projects, dependencies and history. **More → Import data** loads an export as new project copies, which is useful for moving between your local and hosted instances or for templates.
- **Automatic backups:** a verified SQLite backup is taken at startup and every 24 hours, keeping the newest 14 (both configurable).
- **Stay signed in:** sessions slide forward while you use the app (7 days by default, capped at 30 days) and each device keeps its own session, so signing in on your phone does not sign out your laptop.

## AI and machine learning

Two layers, both designed around one rule: **suggestions never change your data on their own.**

**1. Local ML: always on, private, free.** Runs inside the app on your own history (`backend/insights.py`, pure Python, no external calls). It gets better as you complete more blocks.

| Feature | Where | How it works |
|---|---|---|
| **Suggested next actions** | Insights panel | Ranks open, unblocked blocks by deadline urgency, priority, momentum (already in progress), how many blocks it unblocks, project focus and project risk. Every suggestion shows *why* it was ranked. |
| **Project forecasts** | Insights panel, detail panel | Projects a finish date from your completion pace over the last 14 days (or average pace since start) and compares it with the deadline: *on track*, *at risk* (up to a week late), *off track*, *overdue*. |
| **Duration estimates** | Detail panel | k-nearest-neighbour regression over TF-IDF text similarity of your completed blocks, falling back to blocks of the same type, then to your overall median. |
| **Honest evaluation** | Insights panel | The duration model is scored by leave-one-out mean absolute error against a plain-median baseline, and the panel says whether it is actually beating the baseline. Nothing is evaluated until there are at least 5 completed blocks. |
| **Patterns** | Insights panel | Weekly completion sparkline (8 weeks), most productive weekday, on-time rate, typical time to complete, and in-progress blocks idle for 2+ weeks. |
| **Tag suggestions and duplicate detection** | New/edit block dialog | As you type, similar existing blocks vote for tags; a near-identical block (cosine similarity ≥ 0.75) shows a duplicate warning. |
| **Similar blocks** | Detail panel | Related blocks in any project, for reuse and cross-reference. |
| **Offline quick add** | Toolbar (<kbd>Q</kbd>) | Rule-based parser for `#tags`, `!high` / `!low` / `p1`–`p5`, `today`, `tomorrow`, `friday`, `next week`, `end of month`, `in 3 days`, ISO dates, and `started`. |

**2. AI assistance: optional, opt-in.** Works with either of two providers (`backend/ai.py`), each through its official SDK:

- **Groq** (`groq` SDK), default model `openai/gpt-oss-120b`: very fast (about a second per request) and inexpensive, with a free tier.
- **Claude** (`anthropic` SDK), default model `claude-opus-5-5`: Anthropic's model, stronger on nuanced planning and coaching.

Both use strict structured outputs, so replies always match a JSON schema and re-checked by the server (dates, priorities, parent IDs and focus items must exist in your tracker).

| Feature | Where | What you get |
|---|---|---|
| **Smart quick add** | Toolbar (<kbd>Q</kbd>) | One sentence such as “finish chapter 3 of the ML course by next friday, important” becomes a prefilled block, placed under the most fitting existing block. You review it in the normal dialog before saving. Falls back to the offline parser if the AI provider is unavailable. |
| **AI breakdown** | Detail panel “✦ Break down” (<kbd>B</kbd>) | Proposes 3–8 concrete sub-blocks with estimates, avoiding duplicates of existing children. Edit titles, untick what you don't want, then add the rest in one step (undo with <kbd>Ctrl</kbd>+<kbd>Z</kbd>). |
| **AI project planner** | “✦ Plan with AI” next to *New project*, or “✦ Plan it fully” in the breakdown dialog | Describe a goal, your starting point, a deadline and the hours you have per week. The AI builds the entire plan: 3–7 phases (milestones) with dates that fit your deadline, 2–7 tasks each with priority, estimate and due date, optional sub-steps, phase-to-phase dependencies, and the main risks. You can rename anything, untick phases, tasks or steps, or leave out all sub-steps, then create it all in one step (undo with <kbd>Ctrl</kbd>+<kbd>Z</kbd>). It can plan a new project or fill in an existing block, skipping what is already there. |
| **Weekly review** | Insights panel “✦ Weekly review” | A short coaching review from your week's facts: wins, what's stuck, 2–4 focus items picked only from your actual blocks (clickable), one piece of advice and a reflection question. |

**Turning AI on, the easy way:** open **More → ✦ AI settings** in the app, paste a Groq key (console.groq.com) or an Anthropic key (console.anthropic.com), and press **Save and test**. You can switch provider (Automatic, Groq, Claude, Off), set a model, and replace or remove keys there at any time. Keys are encrypted in the database with a key derived from `SESSION_SECRET`, are never sent back to the browser (only the last 4 characters are shown) and are excluded from exports. If `SESSION_SECRET` ever changes, the app asks you to enter saved keys again.

**Or on the server:** set `GROQ_API_KEY` or `ANTHROPIC_API_KEY` (Railway: *Variables*; locally: `.env` or your shell). On your own computer you can instead sign in with `ant auth login` and set `DISCLOSURE_AI=on`. Keys and choices saved in the app take priority over these variables; removing them in the app falls back to the variables.

If both providers have keys, Automatic uses Claude; choose Groq in AI settings (or set `DISCLOSURE_AI_PROVIDER=groq`) to prefer Groq. Without a key, AI buttons are disabled with an explanation and everything else works. `DISCLOSURE_AI=off` on the server turns AI off even with a key (it overrides the in-app setting), and `DISCLOSURE_AI_MODEL` changes the model (a Claude model ID is ignored while Groq is active, and the other way round). Claude requests use the server-side refusal fallback, so a declined request is retried on a fallback model automatically.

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
Browser (HTML/CSS/JavaScript)
    | JSON over same-origin HTTP
FastAPI + Pydantic validation
    | SQLite transactions / foreign keys
Local SQLite database
```

- **API:** FastAPI routes and Pydantic request/response validation in `backend/main.py`.
- **Tree engine:** `backend/tree.py` loads the node table once per request and builds the hierarchy, progress and dependency counts in memory (a constant number of queries instead of several per node). Calculations are iterative, so deep trees never hit recursion limits.
- **Persistence:** SQLite, with foreign-key enforcement and transactional hierarchy/dependency changes.
- **UI:** Static, dependency-free frontend in `frontend/`; project workspaces render their existing node hierarchy as an interactive, top-down SVG tree.
- **Layout:** A deterministic bottom-up subtree-width algorithm centers parents over their descendants and prevents sibling-subtree overlap. Legacy canvas-coordinate fields remain intact for data compatibility but do not determine tree positions.
- **Authentication:** one configured Argon2id password hash, short-lived server-side sessions, HTTP-only session cookies, an independent CSRF token, and bounded login attempts. Passwords and session secrets never reach frontend JavaScript.
- **Insights engine:** `backend/insights.py` reads the tree and event history once per request and computes rankings, forecasts, patterns, TF-IDF similarity and duration estimates in memory. It is read-only.
- **AI assistance:** `backend/ai.py` wraps Groq and Claude structured outputs behind one interface. Endpoints return proposals only; saving goes through the normal node endpoints after user review. Errors (no key, rate limits, refusals, outages) become clear messages, and quick add falls back to the offline parser.
- **Local-first boundary:** single-password authentication only; no cloud sync, telemetry, or filesystem attachment reads. The only outbound model calls are the opt-in AI features above. Project and aggregation preferences use `disclosure-*` browser storage keys; earlier `orbit-*` preferences migrate on first load.

## Database schema

| Table | Purpose |
|---|---|
| `nodes` | Current node state, including self-parent relationship, sibling order, optional canvas coordinates, progress override, dates, tags, notes, metadata, and attachment references. |
| `dependencies` | Non-hierarchical typed edges: `depends_on`, `blocks`, or `related`. |
| `events` | Append-only activity history. Node title and event payload are snapshotted; deleting a node nulls its reference but preserves its history. |

Important constraints: node IDs are UUIDs; node parent references cascade on subtree deletion; dependency self-edges are rejected; dependency edges are cycle-checked when they represent prerequisite ordering; all timestamps are UTC ISO 8601 strings. A guarded startup migration adds nullable `canvas_x` and `canvas_y` columns to existing databases. Existing nodes and IDs are preserved; their position in the map is derived from hierarchy and sibling order.

### Entity relationship diagram

```text
                 ┌────────────────────────┐
                 │         nodes          │
                 │ id (PK)                │
                 │ parent_id (FK -> nodes)│─── self-parent tree
                 └──────────┬─────────────┘
                      1    / \    1
                          /   \
                  0..many     0..many
                    events   dependencies
                              (source_id,
                               target_id)
```

Dependencies are separate from containment. Each event references a node with `ON DELETE SET NULL`, preserving the event and its title snapshot after node deletion.

### Hierarchy and dependency model

Nodes have unlimited depth and any number of children. Moving a node validates that it cannot become its own ancestor; deletion removes the selected subtree in one transaction and stores a restorable snapshot in its `node.deleted` event. Effective progress is:

1. the node's `progress_override`, when set;
2. otherwise 100% when the node's status is `completed`;
3. otherwise the average of its children's effective progress (equal-weight, or weighted by child priority), **ignoring cancelled children**;
4. otherwise 0% for a leaf.

Child completion never automatically changes its parent's status. Dates must use `YYYY-MM-DD`, and a start date cannot be after the due date.

Dependency direction is `source_id` depends on `target_id` for `depends_on`; `blocks` and `related` are explicit, distinct edge types. Only prerequisite edges are cycle-checked.

## API specification

All endpoints are under `/api`; request/response bodies are JSON.

| Method and path | Behavior |
|---|---|
| `GET /api/health` | Public database-aware health check. |
| `GET /api/auth/csrf` | Issue a SameSite CSRF cookie token. |
| `GET /api/auth/session` | Report whether the current server-side session is authenticated. |
| `POST /api/auth/login` | Verify the configured Argon2id password and create a session. |
| `POST /api/auth/logout` | Revoke the current session and delete authentication cookies. |
| `GET /api/nodes?aggregation=equal\|weighted` | Return the complete nested hierarchy with calculated progress. |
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

Status values are `not_started`, `in_progress`, `blocked`, `completed`, `paused`, and `cancelled`. Invalid values, missing IDs, invalid parent moves, and dependency cycles return explicit HTTP errors.

## Frontend component structure

```text
frontend/index.html       application shell and accessible controls
frontend/styles.css       responsive layout and status/progress styling
frontend/progress-map.css map, nodes, zoom and responsive styles
frontend/disclosure-theme.css DISCLOSURE dark cinematic brand theme
frontend/focus.css        focus agenda, actions menu, trash and shortcut dialogs
frontend/progress-map.js  project selection, SVG tree, rendering and API interactions
frontend/progress-map-layout.mjs hierarchy validation and deterministic tree layout
```

Each existing root node is treated as an independent project, so current projects remain compatible without IDs or hierarchy rewrites. The selected project opens its own vertical tree, with descendants placed on subsequent levels. Child nodes are progress blocks with customizable names/types and descriptions; adding a child, sibling, or branch reuses the same node table and parent relationship. A new branch is a branch-typed child of the selected node; a sibling is placed beside the selected node under its existing parent.

The DISCLOSURE interface uses a dark cinematic palette, restrained brass accents, and purpose-led copy to keep meaningful goals at the center without turning the workspace into a generic KPI dashboard.

The UI uses SVG rather than React Flow: repository inspection found no React/React Flow dependency or frontend build system. This avoids replacing the existing stack. It provides pan, zoom, fit-to-view, branch collapse/expand, expand/collapse all, search, selected-node centering, drop-to-reparent, sibling reordering, and a detail panel. A bottom-up subtree-width algorithm allocates horizontal space according to each branch and uses consistent vertical levels. Only parent-child containment is drawn; dependency relationships remain separate and are shown in details.

The Undo control reverses recent create, edit, reorder, move, and delete actions during the current page session. Deletion is confirmation-protected; deleted items can also be restored later from **Recently deleted**. Hierarchy and sibling-order changes persist in SQLite across restarts. Existing canvas-coordinate values are preserved but ignored by the deterministic tree layout.

### UI requirements and acceptance criteria

| Requirement | Acceptance criteria | Coverage |
|---|---|---|
| Project workspaces | Open each root node as its own project map; switching projects does not mix their nodes. | Implemented |
| Create and branch | Create multiple children, siblings, or branches from selected blocks; titles and descriptions are editable. | Implemented |
| Position and structure | Drop onto another node to reparent; drag across a level or use sibling controls to reorder; reject parent cycles and report corrupt stored hierarchies. | Implemented |
| Progress and activity | Show aggregate progress and status; edit details; inspect timestamps and history. | Implemented |
| Relationships | Draw containment only; show dependency links separately in the detail panel. | Implemented |
| Layout and navigation | Layered auto layout, zoom/pan, fit-to-view, collapse/expand, and project-scoped search. | Implemented |
| Undo and destructive actions | Undo recent map changes, including deletes, in the current page session; require confirmation for subtree deletion; restore deleted subtrees for 30 days. | Implemented |
| Local-first and compatible data | Keep records in local SQLite; migrate old databases additively without replacing existing nodes. | Implemented |
| Responsive/accessibility | Responsive canvas/detail layout; keyboard-operable controls, focus styling, reduced-motion and forced-colors support. | Implemented |
| Very large maps | Virtualize or incrementally render thousands of nodes. | Not implemented; performance not yet certified at that scale |
| React Flow / ELK | Use existing React Flow setup and ELK layout. | Not present in this repository; SVG and a deterministic layered-tree algorithm are used to preserve the existing architecture |

Interaction feedback is inline for load failures, empty projects/search results, saves, and validation errors. Browser checks cover saved-project rendering, selection/details, branch collapse/expand, fit/centering, and desktop/mobile positioning.

## Development milestones

1. **Core tracker (implemented):** SQLite model, hierarchy/dependency CRUD, cycle checks, state history, progress aggregation, local browser UI.
2. **Visualization (core implemented):** project-scoped vertical tree, pan/zoom, collapse/expand, deterministic branch layout, selection and details. Alternate graph layouts, explicit dependency arrows, and virtualization of very large expanded trees remain follow-ups.
3. **Analytics:** planned/actual tracking, time logs, postponements, deadline-change history, deterministic dependency and progress analysis.
4. **AI assistance (implemented):** editable AI breakdown proposals (Groq or Claude), natural-language quick add and weekly review, all confirmed by the user before anything is saved.
5. **Custom ML (first models implemented):** next-action ranking, pace forecasts, kNN duration estimates evaluated against a median baseline, pattern mining and tag/duplicate suggestions. Delay prediction and ranking-quality metrics from recommendation acceptance remain follow-ups.
6. **Advanced intelligence:** critical-path analysis, what-if simulation, adaptive schedule recommendations; recommendations remain user-approved.

## Testing strategy

- **Backend unit/API tests (`tests/test_tracker.py`, `tests/test_features.py`):** progress semantics, query-count regression, deep-tree handling, trash/restore, agenda grouping and streaks, export/import round trip, session renewal and multi-device sessions, scheduled backups and pruning, CRUD validation, nested hierarchy serialization, aggregation policies, status/progress history, move-cycle protection, subtree deletion history retention, dependency cycle checks, canvas-coordinate persistence, additive migration, and layout reset.
- **Frontend checks:** Node layout tests cover empty, deep, uneven, large-sibling, collapsed, malformed, and wide trees; browser smoke tests cover selection/details, pan/zoom, branch controls, centering, and responsive positioning.
- **Integration checks:** API operations against isolated temporary SQLite databases; verify transactions and event persistence.
- **AI/ML tests (`tests/test_ai_insights.py`):** tokenizer and TF-IDF, offline quick-add parsing, duration model and its baseline evaluation, forecast risk levels, next-action ranking, patterns, suggestions and duplicates, provider selection, strict-schema generation, and every AI endpoint against fake Claude and Groq clients (prompt contents, effort, fallbacks, output validation, invented IDs rejected, refusals, auth and rate-limit errors, offline fallback).
- **AI/ML evaluation policy:** compare each model to a deterministic baseline and report task-appropriate metrics (MAE/RMSE, precision/recall/F1, calibration, ranking quality, forecast error, and recommendation acceptance). Do not claim personalization before adequate observations exist.
