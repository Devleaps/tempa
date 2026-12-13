-- The CTE `decisions`: Tempa's decisions in [:from, :to) per node, team, harness, policy ('(none)': none),
-- decision and outcome, one count per policy (`decisions`) and one per decision (`decision_events`), as
-- ClickHouse's `tempa_decisions_between` answers: the whole days between :from_day (the first midnight at or
-- after :from) and :to_day (the last midnight at or before :to) from the rollup `telemetry_decision_days`, the
-- hours at either end from the raw rows. Included where a query says {decisions}.
decisions AS (
    SELECT node_path, node, team, harness, policy_id, decision, outcome,
        sum(decisions) AS decisions, sum(decision_events) AS decision_events
    FROM
    (
        SELECT node_path, node, team, harness, policy_id, decision, outcome, decisions, decision_events
        FROM telemetry_decision_days
        WHERE tenant_id = :tenant AND ts >= :from_day AND ts < :to_day
        UNION ALL
        SELECT l.node_path, l.node, l.team, l.harness, p.policy_id, l.decision,
            CASE
                WHEN l.decision IN ('allow', 'guidance', 'accept', 'auto_accept', 'modify', 'approved',
                                    'approved_for_session') THEN 'allow'
                WHEN l.decision IN ('deny', 'reject', 'denied', 'abort') THEN 'deny'
                WHEN starts_with(l.decision, 'denied-') THEN 'deny'
                WHEN starts_with(l.decision, 'approved-') THEN 'allow'
                ELSE l.decision
            END,
            1,
            CASE WHEN p.n = 1 THEN 1 ELSE 0 END
        FROM telemetry_logs AS l
        CROSS JOIN LATERAL unnest(
            CASE WHEN cardinality(l.policy_ids) = 0 THEN ARRAY['(none)'] ELSE l.policy_ids END
        ) WITH ORDINALITY AS p (policy_id, n)
        WHERE l.tenant_id = :tenant
          AND l.event = 'policy.decision'
          AND ((l.ts >= :from AND l.ts < least(CAST(:from_day AS timestamptz), CAST(:to AS timestamptz)))
               OR (CAST(:to_day AS timestamptz) >= CAST(:from_day AS timestamptz)
                   AND l.ts >= :to_day AND l.ts < :to))
    ) AS parts
    GROUP BY node_path, node, team, harness, policy_id, decision, outcome
)
