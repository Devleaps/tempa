-- query: delivered
-- engine: postgres-telemetry
-- Work items first delivered in [:from, :to), looked back to :window, with their step changes up to delivery.
-- As the ClickHouse store's delivered.sql (the delivery itself is looked up in the whole tenant).
WITH {work},
k AS (
    SELECT * FROM work
    WHERE key <> ''
      AND EXISTS (SELECT 1 FROM unnest(CAST(:paths AS text[])) AS p (path)
                  WHERE node_path = p.path OR starts_with(node_path, p.path || '.'))
),
d AS (
    SELECT key, min(ts) AS delivered_at
    FROM work
    WHERE event = 'work.step' AND step = 'deliver' AND key <> ''
    GROUP BY key
    HAVING min(ts) >= :from AND min(ts) < :to
)
SELECT
    k.key,
    coalesce(min(k.url) FILTER (WHERE k.url <> ''), '') AS url,
    coalesce(min(k.title) FILTER (WHERE k.title <> ''), '') AS title,
    coalesce(min(k.tracker) FILTER (WHERE k.tracker <> ''), '') AS tracker,
    min(k.team) AS team,
    min(k.ts) AS first_at,
    min(d.delivered_at) AS delivered_at,
    array_agg(DISTINCT k.session_id) AS session_ids,
    jsonb_agg(DISTINCT jsonb_build_array(k.user_hash, k.work_board, k.node)) AS people,
    coalesce(
        jsonb_agg(
            jsonb_build_array(to_char(k.ts AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS.US') || '000', k.step,
                              k.sub_step)
            ORDER BY k.ts, k.step COLLATE "C", k.sub_step COLLATE "C"
        ) FILTER (WHERE k.event = 'work.step' AND k.ts <= d.delivered_at),
        '[]'
    ) AS steps
FROM k
JOIN d ON d.key = k.key
GROUP BY k.key
ORDER BY min(d.delivered_at) DESC
LIMIT 1000
