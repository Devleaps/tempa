# The live work board

Who is working right now, on which issue or story, in which step of our process, and what was delivered in a
period (epic TEMPA-E2). The data is the telemetry we already collect plus the CLI's own work events; there is
no integration with a project board.

```text
Claude Code session ──hooks──▶ tempa CLI: work.item (TEMPA-033), work.step (TEMPA-034)
        │                                   │ spooled, flushed at SessionStart and every Stop
        └── OTLP (Claude Code) ──┐          ▼
                                 ▼   tempa-api ingest: pseudonymise, stamp tempa.work_board (TEMPA-035)
                          OTEL Collector ──▶ ClickHouse: sessions, work_events
                                                   │
                       tempa-web /work, MCP ◀── GET /v1/work/now, /delivered, /items (TEMPA-036, 047)
```

## Endpoints

| Endpoint | What |
|----------|------|
| `GET /v1/work/now?node=` | Sessions with activity in the last 5 minutes, each with its work item (key, url, title, tracker), branch, step and sub-step, since when it is in that step, the session's prompts, tool calls and cost so far, and its `harness` (TEMPA-136; `unknown` when no event says) |
| `GET /v1/work/delivered?node=&from=&to=` | Work items that first reached the `deliver` step in the period (default the last 7 days): the item, team, people, time from first seen to delivered, seconds per step, sessions, tokens and cost of those sessions, and the `harnesses` they ran in (TEMPA-136) |
| `GET /v1/work/items?node=&from=&to=&limit=&offset=&column_limit=&group=` | The kanban view (TEMPA-047) and the list view: one row per work item with events in the period that was not delivered before it, with its `column` (its latest step, `deliver` once delivered, `null` before any step), step and sub-step and since when, people and `others`, `you`, first and last activity, `delivered_at`, `live` (a session on it was active in the last 5 minutes), and `cost_usd` and `harnesses` of its sessions (#675). Paged per column, with `totals` per column (see below) |
| `GET /v1/work/item?key=&node=` | The log of one work item (TEMPA-049): the item, team, people, status, time per step, sessions and cost, and every event of the stretches of the sessions that worked on it, oldest first, each with its kind (`prompt`, `tool`, `decision`, `model`, `error`, `step`, `item`, `session`) and `notable`; 404 outside the viewer's part of the tree |

The same data is on the admin MCP server as `work_now`, `work_delivered`, `work_items` and `work_item_log`.

**Paging the items** (#675). `GET /v1/work/items` (and `work_items`) pages each kanban column on its own, so
a large tenant does not get every card at once. All parameters are optional; without them every item comes,
as before.

| Parameter | What |
|-----------|------|
| `limit` | Cards at most per column (1 to 1000); the board asks for 20 |
| `offset=<column>:<n>` | Skip the first n cards of that column; repeat it for more columns (`offset=develop:20`) |
| `column_limit=<column>:<n>` | n cards at most in that column instead of `limit` (the board's opened lanes: `column_limit=develop:40`) |
| `group` | `column` (default) or `all`: page every item as one list, keyed `all` (`offset=all:20`) |

The answer has `totals`, the number of items per column also when not all are returned (`{"develop": 134,
"review": 3}`, or `{"all": 137}`), and echoes `group` and `limit`. An item without a step yet counts and pages
in `refine`, where the board shows it. Within a column the cards come in the board's order: in `deliver` the
most recently delivered first; elsewhere the items not started, then the live ones, then the most recent
activity. `group=all` orders live first, then the most recent activity. A malformed `column:n` is a 422. The
paging is done in tempa-api after the query, and the cost (`session_totals`) is only looked up for the cards
returned.

**Policy filter** (TEMPA-274). `GET /v1/work/delivered` and `GET /v1/work/items` (and their MCP tools) take
`policy=<policy id>`: only the work with a session in which that Tempa policy decided a tool call in the period
(`(none)` for decisions no policy made, as the policy decisions KPI names them). It narrows, never widens: the
viewer's scope and own-only rule apply as before, and the answer echoes `policy` (`null` without one). The
dashboard's decision counts link here.

**Who sees what.** With `work.read` (platform owners, node admins, team leads) the viewer sees their part of
the tree, the same scoping as the KPIs. Without it, a developer gets their own work only (`own_only: true`).

**Names.** Rows are pseudonymous. A row shows a person only when it was stamped `named` when recorded **and**
its node is still `named` in the live config ([config.md](config.md#work_board-names-on-the-work-board)); the
viewer's own rows always show their name (`you: true`). Otherwise `person` is `null`, and delivered items count
the unnamed contributors as `others`. The API never returns a pseudonym.

**Titles, links and branches** (#648). Ingest keeps a work item's `title`, `url` and `branch` only when the
repo's profile turns on `log_tool_details` ([telemetry.md](telemetry.md#content-and-opt-in)). Without it the
API answers `null` for them and the board shows the item by its key, with its step, people, sessions and
counts; the delivered CSV leaves those cells empty.

## Views

`/insights/work` in tempa-web (**Work** under Insights) has two views, switched at the top right of the board and kept in the URL
(`?view=kanban`), so a link opens the same view:

- **List** (default, TEMPA-037, #675): the work items of the period (`/v1/work/items?group=all`) as a table
  (item, step, people or team, last activity, live, cost), live first, then the most recent. While someone
  works, **Working now** (`/v1/work/now`, the sessions active in the last 5 minutes, one card per session,
  grouped by step) sits on top; otherwise it is not shown.
- **Kanban** (TEMPA-047): the work items of the period (`/v1/work/items`), one card per issue or story, with
  every session on it merged. Every step is a column, also when empty: Refine, Design, Develop, Review,
  Deliver (a custom step model adds its own after them). An item without a step yet opens the Refine column
  as "Not started". The sub-step is a badge on the card; a green dot means someone works on it right now; the
  Deliver column holds what was delivered in the period, most recent first. On a laptop the five columns fit
  side by side; on a phone they scroll sideways.

**20 at a time** (#675). Every lane shows its 20 most recent cards, and the list its first 20 rows. A lane with
more says so in its header ("Develop · 20 of 134") and has **Show 20 more** under it, which adds 20 to that
lane only (the list says "20 of 45 work items" and pages the same way). What was opened is in the URL
(`?more=develop:40,review:60`, `more=all:40` for the list), so a link opens the same board and the 60 second
refresh keeps it; a new period, node or view starts again at 20. A lane shows at most 1000 cards.

**Streamed** (#674). The header, the node and period form and the period links show at once; the page waits
only for the node list (Postgres). The board or the list, **Working now** and the delivered list each load in
their own `<Suspense>` (`components/deferred.tsx`), all calls started together: a slow one shows "Loading …"
in its card (Working now shows nothing until it knows someone works), and a failing one shows its error in its
own card while the rest of the page works. The paging and the 60 second refresh are unchanged.

With `?policy=<id>` in the URL (a decision count on the dashboard opens the kanban that way) the board, the
list and the delivered list (and its CSV) show only the work where that policy decided in the period; a note
above the board says so and links back to all work. The list view's "Working now" is not filtered.

**Harnesses** (TEMPA-127). Each card of the list view has a badge with the session's coding harness (Claude
Code, Codex, Gemini CLI, GitHub Copilot, or Unknown when no event says). The delivered list has a Harnesses
column with the harnesses its sessions ran in, also in the CSV (`harnesses`, separated by `; `). An item
whose harnesses all report no cost in USD (Codex, Gemini CLI, Copilot) shows its cost as "not reported", not
as 0.

## The work item log

Every work item on the board opens its log (`/insights/work/item?key=`, TEMPA-049): what happened on it and when.

- **Summary:** team, people (names only where allowed), status, worked from and to, elapsed time, sessions,
  cost, and time per step.
- **Sessions:** each session that worked on it, with its events and cost.
- **What happened:** one timeline, oldest first, with a section per step change: prompts, tool calls (failed
  ones marked), Tempa and Claude Code decisions with the policy that decided, model calls with their cost,
  errors, and session moments such as "control plane unreachable: offline rules". **Notable** keeps the step
  changes, deny / ask decisions, failures and session moments.
- Never prompt text or command lines: telemetry does not carry them (`log_prompts` and `log_tool_details`
  are off by default), only what kind of thing happened.
- A session's events belong to the item it worked on at that moment; events before its first item count for
  that item. A developer without `work.read` sees only the items they worked on themselves.

GitHub and GitLab keys (`org/repo#45`) are kept in lower case: before CLI 0.1.2 a URL in a prompt kept its
case while the branch gave the lower-case remote, so one issue had two keys. The `work_events` view
normalises older rows, so history merges.

## Freshness and "online"

- **Online** means the session's last event (Claude Code's own OTLP or a Tempa event) is at most 5 minutes old.
  Claude Code exports logs every few seconds and metrics every minute, so presence is about a minute behind.
- **Work item and step** come from the CLI's spool, which is flushed at SessionStart and at every Stop (the end
  of each turn), so they follow within one turn.
- **Delivered** is the first `work.step` with step `deliver` for an item: today the in-session `gh pr merge`
  or a skill's report; confirmation from GitHub itself comes with TEMPA-038.
- **Cost** of a delivered item is the cost of the whole sessions that worked on it; a session that served two
  items counts for both.
- **How far back.** So ClickHouse reads a bounded number of days instead of the whole retention, every query
  looks back a fixed time (`api/tempa_api/services/work_board.py`): a live session's started-at, prompts, tool
  calls and cost add up its last 30 days (a session resumed over a longer time shows the last 30 days);
  delivered items and the kanban look 30 days before the period for an item's first event, steps and first
  delivery (an item first delivered before that and delivered again in the period counts as delivered in it),
  and their sessions' cost and tokens add up from then on; the work item log looks back 90 days (the default
  events retention). The live sessions' totals and the delivered sessions' cost and tokens come from the
  per-day session rollup (`sessions_rollup_since`, #674, [telemetry.md](telemetry.md#rollups)), with the same
  answers as the raw views.
- **tempa-web** re-reads the board every 60 seconds while the tab is visible, and never starts a refresh while
  the previous one is still loading.

The board asks the telemetry store (`TelemetryStore.work_now`, `work_items`, `work_delivered`, `session_totals`,
`item_changes`, `item_events`, TEMPA-328); the ClickHouse store's SQL is versioned in
`api/tempa_api/telemetry_store/clickhouse/sql/`, the views (`work_events`, and `work_board` on `events`) are in
`deploy/clickhouse/views.sql`.
