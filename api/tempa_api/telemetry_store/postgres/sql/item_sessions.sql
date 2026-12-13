-- query: item_sessions
-- engine: postgres-telemetry
-- The work.item events since :window of every session in scope that worked on :key since then.
WITH {work},
s AS (
    SELECT DISTINCT session_id
    FROM work
    WHERE key = :key
      AND EXISTS (SELECT 1 FROM unnest(CAST(:paths AS text[])) AS p (path)
                  WHERE node_path = p.path OR starts_with(node_path, p.path || '.'))
)
SELECT w.session_id, w.ts AS at, w.key AS item_key, w.cleared
FROM work AS w
JOIN s ON s.session_id = w.session_id
WHERE w.event = 'work.item'
ORDER BY w.session_id COLLATE "C", w.ts
LIMIT 10000
