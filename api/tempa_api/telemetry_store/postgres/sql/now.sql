-- query: now
-- engine: postgres-telemetry
-- Sessions with activity since :since (their totals from :since_totals on), each with its latest work item and
-- step since :window. As the ClickHouse store's now.sql.
WITH {sessions},
{work},
i AS (
    SELECT DISTINCT ON (session_id) session_id, key, url, title, tracker, branch, cleared, ts AS item_at
    FROM work WHERE event = 'work.item'
    ORDER BY session_id, ts DESC
),
st AS (
    SELECT DISTINCT ON (session_id) session_id, step, sub_step, ts AS step_at
    FROM work WHERE event = 'work.step'
    ORDER BY session_id, ts DESC
),
w AS (
    SELECT DISTINCT ON (session_id) session_id, work_board
    FROM telemetry_logs
    WHERE tenant_id = :tenant AND session_id <> '' AND ts >= :window
    ORDER BY session_id, ts DESC
)
SELECT
    s.session_id, s.team, s.node, s.node_path, s.user_hash, s.started_at, s.last_seen_at, s.prompts,
    s.tool_results AS tool_calls, s.cost_usd, s.harness,
    coalesce(i.key, '') AS key, coalesce(i.url, '') AS url, coalesce(i.title, '') AS title,
    coalesce(i.tracker, '') AS tracker, coalesce(i.branch, '') AS branch, coalesce(i.cleared, false) AS cleared,
    i.item_at, coalesce(st.step, '') AS step, coalesce(st.sub_step, '') AS sub_step, st.step_at,
    coalesce(w.work_board, '') AS work_board
FROM sessions AS s
LEFT JOIN i ON i.session_id = s.session_id
LEFT JOIN st ON st.session_id = s.session_id
LEFT JOIN w ON w.session_id = s.session_id
WHERE EXISTS (SELECT 1 FROM unnest(CAST(:paths AS text[])) AS p (path)
              WHERE s.node_path = p.path OR starts_with(s.node_path, p.path || '.'))
  AND s.last_seen_at >= :live
ORDER BY s.last_seen_at DESC
LIMIT 500
