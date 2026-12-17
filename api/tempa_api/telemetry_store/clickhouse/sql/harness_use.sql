-- kpi: harness_use
-- engine: clickhouse
-- title: Use per harness
-- Per team and coding harness (TEMPA-136, TEMPA-127): developers with a session, sessions, prompts, tokens,
-- cost, Tempa's decisions per outcome and Copilot's AI units, so the harnesses can be compared side by side.
-- Three sources in one pass: sessions, Tempa's own decisions (`tempa_decisions_between`, the decisions rollup:
-- `decision_events` counts each decision once) and the root span of each Copilot agent turn (genai_spans,
-- `invoke_agent`; the model call carries the same nano AIU, so only the root counts). Cost is only reported by
-- Claude Code and AI units only by Copilot; tempa-api returns null for the others. Only counts leave this
-- query, never pseudonyms.
-- Sessions are read from a day before {from} on (`sessions_rollup_since`, as in active_use): a session's
-- prompts, tokens and cost are those from then on, counted in the period of its first activity since then.
-- The decisions are already those of [{from}, {to}): their rows carry {from} as their time.
-- Parameters: {tenant:String}, {paths:Array(String)}, {from:DateTime}, {to:DateTime}, {harness:String}
SELECT
    team,
    harness,
    uniqExactIf(user_hash, source = 'session') AS active_developers,
    countIf(source = 'session') AS sessions,
    sum(prompts) AS prompts,
    sum(tokens) AS tokens,
    sum(cost_usd) AS cost_usd,
    sum(policy_denials) AS policy_denials,
    sumIf(events, source = 'decision' AND outcome = 'allow') AS decisions_allow,
    sumIf(events, source = 'decision' AND outcome = 'ask') AS decisions_ask,
    sumIf(events, source = 'decision' AND outcome = 'deny') AS decisions_deny,
    countIf(source = 'agent_turn') AS agent_turns,
    sum(nano_aiu) AS nano_aiu
FROM
(
    SELECT 'session' AS source, tenant, node_path, team, harness, toDateTime(started_at) AS at, user_hash, prompts,
        tokens, cost_usd, policy_denials, '' AS outcome, toUInt64(0) AS events, toUInt64(0) AS nano_aiu
    FROM sessions_rollup_since(since = {from:DateTime} - INTERVAL 1 DAY)
    UNION ALL
    SELECT 'decision' AS source, tenant, node_path, team, harness, {from:DateTime} AS at, '' AS user_hash,
        toUInt64(0) AS prompts, toFloat64(0) AS tokens, toFloat64(0) AS cost_usd, toUInt64(0) AS policy_denials,
        outcome, decision_events AS events, toUInt64(0) AS nano_aiu
    FROM tempa_decisions_between(since = {from:DateTime}, until = {to:DateTime})
    UNION ALL
    SELECT 'agent_turn' AS source, tenant, node_path, team, harness, toDateTime(ts) AS at, '' AS user_hash,
        toUInt64(0) AS prompts, toFloat64(0) AS tokens, toFloat64(0) AS cost_usd, toUInt64(0) AS policy_denials,
        '' AS outcome, toUInt64(0) AS events, nano_aiu
    FROM genai_spans
    WHERE operation = 'invoke_agent'
)
WHERE tenant = {tenant:String}
  AND team != ''
  AND arrayExists(p -> node_path = p OR startsWith(node_path, concat(p, '.')), {paths:Array(String)})
  AND at >= {from:DateTime}
  AND at < {to:DateTime}
  AND ({harness:String} = '' OR harness = {harness:String})
GROUP BY team, harness
ORDER BY team, harness
