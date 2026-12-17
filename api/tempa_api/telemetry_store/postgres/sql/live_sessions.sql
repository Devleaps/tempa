-- query: live_sessions
-- engine: postgres-telemetry
-- Sessions in scope with activity since :since.
WITH {sessions}
SELECT DISTINCT session_id
FROM sessions
WHERE EXISTS (SELECT 1 FROM unnest(CAST(:paths AS text[])) AS p (path)
              WHERE node_path = p.path OR starts_with(node_path, p.path || '.'))
  AND last_seen_at >= :since
LIMIT 5000
