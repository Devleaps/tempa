-- query: session_totals
-- engine: postgres-telemetry
-- Cost, tokens and harness of whole sessions, added up over their rows since :since.
WITH {sessions}
SELECT session_id, sum(cost_usd) AS cost_usd, sum(tokens) AS tokens, min(harness) AS harness
FROM sessions
WHERE session_id = ANY (CAST(:sessions AS text[]))
GROUP BY session_id
