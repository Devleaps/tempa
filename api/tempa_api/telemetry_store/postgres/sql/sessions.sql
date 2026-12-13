-- The CTE `sessions`: one row per harness session from its rows at or after :since, as ClickHouse's
-- `sessions_since` and `sessions_rollup_since` answer (deploy/clickhouse/views.sql): log events, delta counters
-- (and the GenAI token histogram of an older Copilot, not Gemini CLI's) and Copilot's agent turns. The whole days
-- from :since_day (the first midnight at or after :since) come from the rollup `telemetry_session_days`, the
-- hours before it from the raw rows, added up by the same rules. Times are whole seconds. Included where a
-- query says {sessions}.
sessions AS (
    SELECT
        tenant_id, node, node_path, team, device, user_hash, session_id,
        CASE WHEN max(seen_harness) <> '' THEN max(seen_harness) ELSE 'unknown' END AS harness,
        min(first_at) AS started_at,
        max(last_at) AS last_seen_at,
        sum(prompts) AS prompts,
        sum(tool_results) AS tool_results,
        sum(policy_denials) AS policy_denials,
        sum(cost_usd) AS cost_usd,
        sum(counted_tokens) + CASE WHEN sum(token_points) > 0 THEN 0 ELSE sum(agent_turn_tokens) END AS tokens
    FROM
    (
        SELECT tenant_id, node, node_path, team, device, user_hash, session_id, seen_harness, first_at, last_at,
            prompts, tool_results, policy_denials, cost_usd, counted_tokens, token_points, agent_turn_tokens
        FROM telemetry_session_days
        WHERE tenant_id = :tenant AND ts >= :since_day
        UNION ALL
        SELECT tenant_id, node, node_path, team, device, user_hash, session_id,
            max(CASE WHEN row_harness <> 'unknown' THEN row_harness ELSE '' END COLLATE "C"),
            min(at),
            max(at),
            count(*) FILTER (WHERE activity = 'prompt'),
            count(*) FILTER (WHERE activity = 'tool_result'),
            count(*) FILTER (WHERE name = 'policy.decision' AND decision = 'deny'),
            coalesce(sum(amount) FILTER (WHERE name = 'claude_code.cost.usage'), 0),
            coalesce(sum(amount) FILTER (
                WHERE name IN ('claude_code.token.usage', 'gen_ai.client.token.usage', 'codex.sse_event')
                   OR (name = 'gemini_cli.token.usage' AND point_type <> 'cache')), 0),
            count(*) FILTER (WHERE name = 'gen_ai.client.token.usage'),
            coalesce(sum(amount) FILTER (WHERE name = 'span.invoke_agent'), 0)
        FROM
        (
            SELECT tenant_id, node, node_path, team, device, user_hash, session_id, harness AS row_harness,
                activity, date_trunc('second', ts) AS at, event AS name, decision, '' AS point_type, amount
            FROM telemetry_logs
            WHERE tenant_id = :tenant AND ts >= :since AND ts < :since_day AND session_id <> ''
            UNION ALL
            SELECT tenant_id, node, node_path, team, device, user_hash, session_id, harness, '',
                date_trunc('second', ts), metric, '', coalesce(attributes ->> 'type', ''), value
            FROM telemetry_metrics
            WHERE tenant_id = :tenant AND ts >= :since AND ts < :since_day AND session_id <> '' AND is_delta
              AND (kind = 'sum' OR (kind = 'histogram' AND metric = 'gen_ai.client.token.usage'
                                    AND harness <> 'gemini-cli'))
            UNION ALL
            SELECT tenant_id, node, node_path, team, device, user_hash, conversation_id, harness, '',
                date_trunc('second', ts), 'span.invoke_agent', '', '', amount
            FROM telemetry_spans
            WHERE tenant_id = :tenant AND ts >= :since AND ts < :since_day
              AND conversation_id <> '' AND operation = 'invoke_agent'
        ) AS src
        GROUP BY tenant_id, node, node_path, team, device, user_hash, session_id
    ) AS parts
    GROUP BY tenant_id, node, node_path, team, device, user_hash, session_id
)
