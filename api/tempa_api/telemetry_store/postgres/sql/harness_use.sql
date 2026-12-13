-- kpi: harness_use
-- engine: postgres-telemetry
-- Per team and harness: sessions (from :since, a day before :from), Tempa's decisions in the period per outcome
-- (each decision once) and Copilot's agent turns with their AI units. As the ClickHouse store's harness_use.sql.
WITH {sessions},
{decisions},
src AS (
    SELECT 'session' AS source, node_path, team, harness, started_at AS at, user_hash, prompts, tokens, cost_usd,
        policy_denials, '' AS outcome, 0 AS events, 0 AS nano_aiu
    FROM sessions
    UNION ALL
    SELECT 'decision', node_path, team, harness, CAST(:from AS timestamptz), '', 0, 0, 0, 0, outcome,
        decision_events, 0
    FROM decisions
    UNION ALL
    SELECT 'agent_turn', node_path, team, harness, date_trunc('second', ts), '', 0, 0, 0, 0, '', 0, nano_aiu
    FROM telemetry_spans
    WHERE tenant_id = :tenant AND operation = 'invoke_agent' AND ts >= :from AND ts < :to + interval '1 second'
)
SELECT
    team,
    harness,
    count(DISTINCT user_hash) FILTER (WHERE source = 'session') AS active_developers,
    count(*) FILTER (WHERE source = 'session') AS sessions,
    sum(prompts) AS prompts,
    sum(tokens) AS tokens,
    sum(cost_usd) AS cost_usd,
    sum(policy_denials) AS policy_denials,
    coalesce(sum(events) FILTER (WHERE source = 'decision' AND outcome = 'allow'), 0) AS decisions_allow,
    coalesce(sum(events) FILTER (WHERE source = 'decision' AND outcome = 'ask'), 0) AS decisions_ask,
    coalesce(sum(events) FILTER (WHERE source = 'decision' AND outcome = 'deny'), 0) AS decisions_deny,
    count(*) FILTER (WHERE source = 'agent_turn') AS agent_turns,
    sum(nano_aiu) AS nano_aiu
FROM src
WHERE team <> ''
  AND EXISTS (SELECT 1 FROM unnest(CAST(:paths AS text[])) AS p (path)
              WHERE node_path = p.path OR starts_with(node_path, p.path || '.'))
  AND at >= :from
  AND at < :to
  AND (:harness = '' OR harness = :harness)
GROUP BY team, harness
ORDER BY team COLLATE "C", harness COLLATE "C"
