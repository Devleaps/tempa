-- query: session_totals
-- engine: clickhouse
-- title: Session totals
-- Cost, tokens and harness of the sessions behind delivered work items (whole sessions: one session can serve
-- more than one item), added up over their rows since {history} (`sessions_rollup_since`, the per-day session
-- rollup, #674; the item history before the period, as delivered.sql looks back).
-- Parameters: {tenant:String}, {sessions:Array(String)}, {history:DateTime}
SELECT session_id, sum(cost_usd) AS cost_usd, sum(tokens) AS tokens, any(harness) AS harness
FROM sessions_rollup_since(since = {history:DateTime})
WHERE tenant = {tenant:String} AND has({sessions:Array(String)}, session_id)
GROUP BY session_id
