-- query: policy_sessions
-- engine: postgres-telemetry
-- The sessions in scope where :policy ('(none)': no policy) made one of Tempa's decisions in [:from, :to).
SELECT DISTINCT session_id
FROM telemetry_logs
WHERE tenant_id = :tenant
  AND event = 'policy.decision'
  AND session_id <> ''
  AND EXISTS (SELECT 1 FROM unnest(CAST(:paths AS text[])) AS p (path)
              WHERE node_path = p.path OR starts_with(node_path, p.path || '.'))
  AND ts >= :from
  AND ts < :to
  AND CASE WHEN :policy = '(none)' THEN cardinality(policy_ids) = 0 ELSE :policy = ANY (policy_ids) END
LIMIT 50000
