-- query: now
-- engine: clickhouse
-- title: Working now
-- Sessions with activity since {since}, each with its latest work item and step. Pseudonyms leave this query
-- only so tempa-api can name rows of `named` nodes; the API never returns a pseudonym.
-- Parameters: {tenant:String}, {paths:Array(String)} (dotted node key paths in scope), {since:DateTime},
-- {window:DateTime} (how far back to look for the session's work item and step), {history:DateTime} (how far
-- back a live session's totals are added up)
-- The live sessions come from the rows since {since} (a few minutes: cheap); only those sessions are added up,
-- over the rows since {history} (`sessions_rollup_since`: the per-day session rollup, #674), so their
-- started_at, prompts, tool calls and cost are whole sessions unless a session is older than that.
WITH
(
    SELECT groupUniqArray(session_id)
    FROM sessions_since(since = {since:DateTime})
    WHERE tenant = {tenant:String}
) AS live
SELECT
    s.session_id AS session_id,
    s.team AS team,
    s.node AS node,
    s.node_path AS node_path,
    s.user_hash AS user_hash,
    toString(s.started_at) AS started_at,
    toString(s.last_seen_at) AS last_seen_at,
    s.prompts AS prompts,
    s.tool_results AS tool_calls,
    s.cost_usd AS cost_usd,
    s.harness AS harness,
    i.key AS key,
    i.url AS url,
    i.title AS title,
    i.tracker AS tracker,
    i.branch AS branch,
    i.cleared AS cleared,
    toString(i.item_at) AS item_at,
    st.step AS step,
    st.sub_step AS sub_step,
    toString(st.step_at) AS step_at,
    w.work_board AS work_board
FROM
(
    SELECT *
    FROM sessions_rollup_since(since = {history:DateTime})
    WHERE tenant = {tenant:String}
      AND has(live, session_id)
      AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
      AND last_seen_at >= {since:DateTime}
) AS s
LEFT JOIN
(
    SELECT
        session_id,
        argMax(key, ts) AS key,
        argMax(url, ts) AS url,
        argMax(title, ts) AS title,
        argMax(tracker, ts) AS tracker,
        argMax(branch, ts) AS branch,
        argMax(cleared, ts) AS cleared,
        max(ts) AS item_at
    FROM work_events
    WHERE tenant = {tenant:String} AND event = 'work.item' AND ts >= {window:DateTime}
    GROUP BY session_id
) AS i ON i.session_id = s.session_id
LEFT JOIN
(
    SELECT session_id, argMax(step, ts) AS step, argMax(sub_step, ts) AS sub_step, max(ts) AS step_at
    FROM work_events
    WHERE tenant = {tenant:String} AND event = 'work.step' AND ts >= {window:DateTime}
    GROUP BY session_id
) AS st ON st.session_id = s.session_id
LEFT JOIN
(
    SELECT session_id, argMax(work_board, ts) AS work_board
    FROM events
    WHERE tenant = {tenant:String} AND session_id != '' AND ts >= {window:DateTime}
    GROUP BY session_id
) AS w ON w.session_id = s.session_id
ORDER BY s.last_seen_at DESC
LIMIT 500
