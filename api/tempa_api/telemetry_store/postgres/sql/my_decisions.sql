-- query: my_decisions
-- engine: postgres-telemetry
-- One person's denies and asks from Tempa's policies in [:from, :to), the newest first.
SELECT
    ts AS at,
    session_id,
    node,
    team,
    harness,
    coalesce(attributes ->> 'tool_name', '') AS tool_name,
    decision,
    policy_ids,
    coalesce(attributes ->> 'decision_reason', '') AS reason,
    user_hash
FROM telemetry_logs
WHERE tenant_id = :tenant
  AND event = 'policy.decision'
  AND user_hash = :user
  AND decision IN ('deny', 'ask')
  AND ts >= :from
  AND ts < :to
ORDER BY ts DESC
LIMIT :limit
