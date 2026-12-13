-- query: live_sessions
-- engine: clickhouse
-- title: Live sessions
-- Sessions with activity since {since} in scope: which work items have someone on them right now. Only the rows
-- since {since} are read (`sessions_since`): a session is live when it has one.
-- Parameters: {tenant:String}, {paths:Array(String)}, {since:DateTime}
SELECT DISTINCT session_id
FROM sessions_since(since = {since:DateTime})
WHERE tenant = {tenant:String}
  AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
  AND last_seen_at >= {since:DateTime}
LIMIT 5000
