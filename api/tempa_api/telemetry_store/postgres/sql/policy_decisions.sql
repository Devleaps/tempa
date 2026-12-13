-- kpi: policy_decisions
-- engine: postgres-telemetry
-- Tempa's decisions in [:from, :to) per team, policy ('(none)': no policy) and decision, one count per policy.
WITH {decisions}
SELECT team, policy_id, decision, sum(decisions) AS decisions
FROM decisions
WHERE team <> ''
  AND EXISTS (SELECT 1 FROM unnest(CAST(:paths AS text[])) AS p (path)
              WHERE node_path = p.path OR starts_with(node_path, p.path || '.'))
  AND (:harness = '' OR harness = :harness)
GROUP BY team, policy_id, decision
ORDER BY team COLLATE "C", policy_id COLLATE "C", decision COLLATE "C"
