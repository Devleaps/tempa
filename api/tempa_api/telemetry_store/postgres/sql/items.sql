-- query: items
-- engine: postgres-telemetry
-- Work items with events in [:from, :to) not delivered before :from, looked back to :window: the kanban view.
-- As the ClickHouse store's items.sql.
WITH {work},
scoped AS (
    SELECT * FROM work
    WHERE key <> '' AND ts < :to
      AND EXISTS (SELECT 1 FROM unnest(CAST(:paths AS text[])) AS p (path)
                  WHERE node_path = p.path OR starts_with(node_path, p.path || '.'))
)
SELECT
    key,
    coalesce((array_agg(url ORDER BY ts DESC) FILTER (WHERE url <> ''))[1], '') AS item_url,
    coalesce((array_agg(title ORDER BY ts DESC) FILTER (WHERE title <> ''))[1], '') AS item_title,
    coalesce((array_agg(tracker ORDER BY ts DESC) FILTER (WHERE tracker <> ''))[1], '') AS item_tracker,
    (array_agg(team ORDER BY ts DESC))[1] AS item_team,
    min(ts) AS first_at,
    max(ts) AS last_at,
    coalesce((array_agg(step ORDER BY ts DESC) FILTER (WHERE event = 'work.step'))[1], '') AS latest_step,
    coalesce((array_agg(sub_step ORDER BY ts DESC) FILTER (WHERE event = 'work.step'))[1], '') AS latest_sub_step,
    max(ts) FILTER (WHERE event = 'work.step') AS step_at,
    min(ts) FILTER (WHERE event = 'work.step' AND step = 'deliver') AS delivered_at,
    array_agg(DISTINCT session_id) AS session_ids,
    jsonb_agg(DISTINCT jsonb_build_array(user_hash, work_board, node)) AS people
FROM scoped
GROUP BY key
HAVING max(ts) >= :from
   AND (count(*) FILTER (WHERE event = 'work.step' AND step = 'deliver') = 0
        OR min(ts) FILTER (WHERE event = 'work.step' AND step = 'deliver') >= :from)
ORDER BY max(ts) DESC
LIMIT 500
