-- One-time backfill of the rollups (#674): the days before views.sql created their materialized views.
--
-- The materialized views only see rows inserted after they were created. This file recomputes every day before
-- today from the raw otel_* tables: it deletes the rollups' rows of those days, then inserts them again with
-- the materialized views' own SELECTs (copied verbatim; tests/test_telemetry_deploy.py checks they match).
-- Today's rows stay as the materialized views wrote them.
--
-- Run it once, as the administrator (tempa_admin), on a day AFTER the views Job first created the rollups,
-- so the creation day is a whole day before today and is recomputed too (docs/operations.md, "ClickHouse
-- rollups"):
--   clickhouse-client --database tempa --queries-file backfill-rollups.sql
-- Running it again is safe: it recomputes the same days from the same raw rows. Not around midnight (today()
-- moves), and the KPIs read too little for the minute between a DELETE and its INSERTs.

ALTER TABLE rollup_session_days DELETE WHERE day < today() SETTINGS mutations_sync = 2;

ALTER TABLE rollup_decision_days DELETE WHERE day < today() SETTINGS mutations_sync = 2;

ALTER TABLE rollup_ask_calls DELETE WHERE day < today() SETTINGS mutations_sync = 2;

ALTER TABLE rollup_answer_calls DELETE WHERE day < today() SETTINGS mutations_sync = 2;

-- rollup_session_days_logs
INSERT INTO rollup_session_days (day, tenant, session_id, retention_kind, retention_days, node, node_path, team, device, user_hash, seen_harness, first_at, last_at, version_state, prompts, api_requests, api_errors, tool_results, policy_denials, cost_usd, counted_tokens, token_points, agent_turn_tokens, active_seconds, lines_added, lines_removed, commits, pull_requests)
SELECT day, tenant, session_id, retention_kind, retention_days, node, node_path, team, device, user_hash, seen_harness, first_at, last_at, version_state, prompts, api_requests, api_errors, tool_results, policy_denials, cost_usd, counted_tokens, token_points, agent_turn_tokens, active_seconds, lines_added, lines_removed, commits, pull_requests
FROM
(
SELECT
    toDate(at) AS day, tenant, session_id, 'events' AS retention_kind, retention_days, node, node_path, team,
    device, user_hash,
    max(if(row_harness != 'unknown', row_harness, '')) AS seen_harness,
    min(at) AS first_at,
    max(at) AS last_at,
    argMaxState(stamped_version, at) AS version_state,
    countIf(activity = 'prompt') AS prompts,
    countIf(activity = 'api_request') AS api_requests,
    countIf(activity = 'api_error') AS api_errors,
    countIf(activity = 'tool_result') AS tool_results,
    countIf(name = 'policy.decision' AND attributes['decision'] = 'deny') AS policy_denials,
    sumIf(amount, name = 'claude_code.cost.usage') AS cost_usd,
    sumIf(amount, name IN ('claude_code.token.usage', 'gen_ai.client.token.usage', 'codex.sse_event')
        OR (name = 'gemini_cli.token.usage' AND attributes['type'] != 'cache')) AS counted_tokens,
    countIf(name = 'gen_ai.client.token.usage') AS token_points,
    sumIf(amount, name = 'span.invoke_agent') AS agent_turn_tokens,
    sumIf(amount, name = 'claude_code.active_time.total') AS active_seconds,
    sumIf(amount, name IN ('claude_code.lines_of_code.count', 'gemini_cli.lines.changed')
        AND attributes['type'] = 'added') AS lines_added,
    sumIf(amount, name IN ('claude_code.lines_of_code.count', 'gemini_cli.lines.changed')
        AND attributes['type'] = 'removed') AS lines_removed,
    sumIf(amount, name = 'claude_code.commit.count') AS commits,
    sumIf(amount, name = 'claude_code.pull_request.count') AS pull_requests
FROM
(
    SELECT
        toDateTime(Timestamp) AS at,
        ResourceAttributes['tempa.tenant'] AS tenant,
        ResourceAttributes['tempa.node'] AS node,
        ResourceAttributes['tempa.node_path'] AS node_path,
        ResourceAttributes['tempa.team'] AS team,
        ResourceAttributes['tempa.device'] AS device,
        ResourceAttributes['tempa.user'] AS user_hash,
        ResourceAttributes['tempa.profile_version'] AS stamped_version,
        toUInt16(least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(90)), 1),
            3650)) AS retention_days,
        multiIf(EventName != '', EventName, LogAttributes['event.name'] != '', LogAttributes['event.name'], Body)
            AS raw_event,
        if(startsWith(ServiceName, 'claude-code') AND NOT startsWith(raw_event, 'claude_code.'),
            concat('claude_code.', raw_event), raw_event) AS name,
        if(LogAttributes['session.id'] != '', LogAttributes['session.id'], LogAttributes['conversation.id'])
            AS session_id,
        LogAttributes AS attributes,
        multiIf(
            ServiceName = 'tempa-cli', if(LogAttributes['harness'] != '', LogAttributes['harness'], 'unknown'),
            ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'],
            startsWith(ServiceName, 'claude-code'), 'claude-code',
            'unknown') AS row_harness,
        multiIf(
            name IN ('claude_code.user_prompt', 'codex.user_prompt', 'gemini_cli.user_prompt', 'hook.prompt'),
                'prompt',
            name IN ('claude_code.api_request', 'codex.api_request', 'gemini_cli.api_request', 'hook.model_call'),
                'api_request',
            name IN ('claude_code.api_error', 'gemini_cli.api_error'), 'api_error',
            name IN ('claude_code.tool_result', 'codex.tool_result', 'gemini_cli.tool_call', 'hook.tool_result'),
                'tool_result',
            '') AS activity,
        if(name = 'codex.sse_event', toFloat64OrZero(LogAttributes['input_token_count'])
            + toFloat64OrZero(LogAttributes['output_token_count']), toFloat64(0)) AS amount
    FROM otel_logs
    WHERE ResourceAttributes['tempa.tenant'] != ''
)
WHERE session_id != ''
GROUP BY day, tenant, session_id, retention_days, node, node_path, team, device, user_hash
)
WHERE day < today();

-- rollup_session_days_metrics
INSERT INTO rollup_session_days (day, tenant, session_id, retention_kind, retention_days, node, node_path, team, device, user_hash, seen_harness, first_at, last_at, version_state, prompts, api_requests, api_errors, tool_results, policy_denials, cost_usd, counted_tokens, token_points, agent_turn_tokens, active_seconds, lines_added, lines_removed, commits, pull_requests)
SELECT day, tenant, session_id, retention_kind, retention_days, node, node_path, team, device, user_hash, seen_harness, first_at, last_at, version_state, prompts, api_requests, api_errors, tool_results, policy_denials, cost_usd, counted_tokens, token_points, agent_turn_tokens, active_seconds, lines_added, lines_removed, commits, pull_requests
FROM
(
SELECT
    toDate(at) AS day, tenant, session_id, 'aggregates' AS retention_kind, retention_days, node, node_path, team,
    device, user_hash,
    max(if(row_harness != 'unknown', row_harness, '')) AS seen_harness,
    min(at) AS first_at,
    max(at) AS last_at,
    argMaxState(stamped_version, at) AS version_state,
    toUInt64(0) AS prompts,
    toUInt64(0) AS api_requests,
    toUInt64(0) AS api_errors,
    toUInt64(0) AS tool_results,
    countIf(name = 'policy.decision' AND attributes['decision'] = 'deny') AS policy_denials,
    sumIf(amount, name = 'claude_code.cost.usage') AS cost_usd,
    sumIf(amount, name IN ('claude_code.token.usage', 'gen_ai.client.token.usage', 'codex.sse_event')
        OR (name = 'gemini_cli.token.usage' AND attributes['type'] != 'cache')) AS counted_tokens,
    countIf(name = 'gen_ai.client.token.usage') AS token_points,
    sumIf(amount, name = 'span.invoke_agent') AS agent_turn_tokens,
    sumIf(amount, name = 'claude_code.active_time.total') AS active_seconds,
    sumIf(amount, name IN ('claude_code.lines_of_code.count', 'gemini_cli.lines.changed')
        AND attributes['type'] = 'added') AS lines_added,
    sumIf(amount, name IN ('claude_code.lines_of_code.count', 'gemini_cli.lines.changed')
        AND attributes['type'] = 'removed') AS lines_removed,
    sumIf(amount, name = 'claude_code.commit.count') AS commits,
    sumIf(amount, name = 'claude_code.pull_request.count') AS pull_requests
FROM
(
    SELECT
        TimeUnix AS at,
        ResourceAttributes['tempa.tenant'] AS tenant,
        ResourceAttributes['tempa.node'] AS node,
        ResourceAttributes['tempa.node_path'] AS node_path,
        ResourceAttributes['tempa.team'] AS team,
        ResourceAttributes['tempa.device'] AS device,
        ResourceAttributes['tempa.user'] AS user_hash,
        ResourceAttributes['tempa.profile_version'] AS stamped_version,
        toUInt16(least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(396)), 1),
            3650)) AS retention_days,
        MetricName AS name,
        Attributes['session.id'] AS session_id,
        Attributes AS attributes,
        multiIf(
            ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'],
            startsWith(ServiceName, 'claude-code'), 'claude-code',
            'unknown') AS row_harness,
        Value AS amount
    FROM otel_metrics_sum
    WHERE ResourceAttributes['tempa.tenant'] != '' AND AggregationTemporality = 1
)
WHERE session_id != ''
GROUP BY day, tenant, session_id, retention_days, node, node_path, team, device, user_hash
)
WHERE day < today();

-- rollup_session_days_histograms
INSERT INTO rollup_session_days (day, tenant, session_id, retention_kind, retention_days, node, node_path, team, device, user_hash, seen_harness, first_at, last_at, version_state, prompts, api_requests, api_errors, tool_results, policy_denials, cost_usd, counted_tokens, token_points, agent_turn_tokens, active_seconds, lines_added, lines_removed, commits, pull_requests)
SELECT day, tenant, session_id, retention_kind, retention_days, node, node_path, team, device, user_hash, seen_harness, first_at, last_at, version_state, prompts, api_requests, api_errors, tool_results, policy_denials, cost_usd, counted_tokens, token_points, agent_turn_tokens, active_seconds, lines_added, lines_removed, commits, pull_requests
FROM
(
SELECT
    toDate(at) AS day, tenant, session_id, 'aggregates' AS retention_kind, retention_days, node, node_path, team,
    device, user_hash,
    max(if(row_harness != 'unknown', row_harness, '')) AS seen_harness,
    min(at) AS first_at,
    max(at) AS last_at,
    argMaxState(stamped_version, at) AS version_state,
    toUInt64(0) AS prompts,
    toUInt64(0) AS api_requests,
    toUInt64(0) AS api_errors,
    toUInt64(0) AS tool_results,
    toUInt64(0) AS policy_denials,
    toFloat64(0) AS cost_usd,
    sum(amount) AS counted_tokens,
    count() AS token_points,
    toFloat64(0) AS agent_turn_tokens,
    toFloat64(0) AS active_seconds,
    toFloat64(0) AS lines_added,
    toFloat64(0) AS lines_removed,
    toFloat64(0) AS commits,
    toFloat64(0) AS pull_requests
FROM
(
    SELECT
        TimeUnix AS at,
        ResourceAttributes['tempa.tenant'] AS tenant,
        ResourceAttributes['tempa.node'] AS node,
        ResourceAttributes['tempa.node_path'] AS node_path,
        ResourceAttributes['tempa.team'] AS team,
        ResourceAttributes['tempa.device'] AS device,
        ResourceAttributes['tempa.user'] AS user_hash,
        ResourceAttributes['tempa.profile_version'] AS stamped_version,
        toUInt16(least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(396)), 1),
            3650)) AS retention_days,
        Attributes['session.id'] AS session_id,
        if(ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'], 'unknown') AS row_harness,
        Sum AS amount
    FROM otel_metrics_histogram
    WHERE ResourceAttributes['tempa.tenant'] != '' AND MetricName = 'gen_ai.client.token.usage'
        AND ResourceAttributes['tempa.harness'] != 'gemini-cli' AND AggregationTemporality = 1
)
WHERE session_id != ''
GROUP BY day, tenant, session_id, retention_days, node, node_path, team, device, user_hash
)
WHERE day < today();

-- rollup_session_days_agent_turns
INSERT INTO rollup_session_days (day, tenant, session_id, retention_kind, retention_days, node, node_path, team, device, user_hash, seen_harness, first_at, last_at, version_state, prompts, api_requests, api_errors, tool_results, policy_denials, cost_usd, counted_tokens, token_points, agent_turn_tokens, active_seconds, lines_added, lines_removed, commits, pull_requests)
SELECT day, tenant, session_id, retention_kind, retention_days, node, node_path, team, device, user_hash, seen_harness, first_at, last_at, version_state, prompts, api_requests, api_errors, tool_results, policy_denials, cost_usd, counted_tokens, token_points, agent_turn_tokens, active_seconds, lines_added, lines_removed, commits, pull_requests
FROM
(
SELECT
    toDate(at) AS day, tenant, session_id, 'events' AS retention_kind, retention_days, node, node_path, team,
    device, user_hash,
    max(if(row_harness != 'unknown', row_harness, '')) AS seen_harness,
    min(at) AS first_at,
    max(at) AS last_at,
    argMaxState(stamped_version, at) AS version_state,
    toUInt64(0) AS prompts,
    toUInt64(0) AS api_requests,
    toUInt64(0) AS api_errors,
    toUInt64(0) AS tool_results,
    toUInt64(0) AS policy_denials,
    toFloat64(0) AS cost_usd,
    toFloat64(0) AS counted_tokens,
    toUInt64(0) AS token_points,
    sum(amount) AS agent_turn_tokens,
    toFloat64(0) AS active_seconds,
    toFloat64(0) AS lines_added,
    toFloat64(0) AS lines_removed,
    toFloat64(0) AS commits,
    toFloat64(0) AS pull_requests
FROM
(
    SELECT
        toDateTime(Timestamp) AS at,
        ResourceAttributes['tempa.tenant'] AS tenant,
        ResourceAttributes['tempa.node'] AS node,
        ResourceAttributes['tempa.node_path'] AS node_path,
        ResourceAttributes['tempa.team'] AS team,
        ResourceAttributes['tempa.device'] AS device,
        ResourceAttributes['tempa.user'] AS user_hash,
        ResourceAttributes['tempa.profile_version'] AS stamped_version,
        toUInt16(least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(90)), 1),
            3650)) AS retention_days,
        SpanAttributes['gen_ai.conversation.id'] AS session_id,
        if(ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'], 'unknown') AS row_harness,
        toFloat64OrZero(SpanAttributes['gen_ai.usage.input_tokens'])
            + toFloat64OrZero(SpanAttributes['gen_ai.usage.output_tokens']) AS amount
    FROM otel_traces
    WHERE ResourceAttributes['tempa.tenant'] != '' AND SpanAttributes['gen_ai.operation.name'] = 'invoke_agent'
)
WHERE session_id != ''
GROUP BY day, tenant, session_id, retention_days, node, node_path, team, device, user_hash
)
WHERE day < today();

-- rollup_decision_days_logs
INSERT INTO rollup_decision_days (day, tenant, retention_kind, retention_days, node_path, node, team, harness, policy_id, decision, outcome, decisions, decision_events)
SELECT day, tenant, retention_kind, retention_days, node_path, node, team, harness, policy_id, decision, outcome, decisions, decision_events
FROM
(
SELECT
    day, tenant, 'events' AS retention_kind, retention_days, node_path, node, team, harness, policy_id, decision,
    outcome,
    count() AS decisions,
    countIf(n = 1) AS decision_events
FROM
(
    SELECT
        toDate(Timestamp) AS day,
        ResourceAttributes['tempa.tenant'] AS tenant,
        toUInt16(least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(90)), 1),
            3650)) AS retention_days,
        ResourceAttributes['tempa.node'] AS node,
        ResourceAttributes['tempa.node_path'] AS node_path,
        ResourceAttributes['tempa.team'] AS team,
        multiIf(EventName != '', EventName, LogAttributes['event.name'] != '', LogAttributes['event.name'], Body)
            AS raw_event,
        if(startsWith(ServiceName, 'claude-code') AND NOT startsWith(raw_event, 'claude_code.'),
            concat('claude_code.', raw_event), raw_event) AS event,
        multiIf(
            ServiceName = 'tempa-cli', if(LogAttributes['harness'] != '', LogAttributes['harness'], 'unknown'),
            ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'],
            startsWith(ServiceName, 'claude-code'), 'claude-code',
            'unknown') AS harness,
        LogAttributes['decision'] AS decision,
        multiIf(
            decision IN ('allow', 'guidance', 'accept', 'auto_accept', 'modify', 'approved', 'approved_for_session'),
                'allow',
            decision IN ('deny', 'reject', 'denied', 'abort'), 'deny',
            startsWith(decision, 'denied-'), 'deny',
            startsWith(decision, 'approved-'), 'allow',
            decision) AS outcome,
        arrayFilter(x -> x != '', if(startsWith(LogAttributes['policy_ids'], '['),
            JSONExtract(LogAttributes['policy_ids'], 'Array(String)'), splitByChar(',', LogAttributes['policy_ids'])))
            AS policy_ids
    FROM otel_logs
    WHERE ResourceAttributes['tempa.tenant'] != '' AND event = 'policy.decision'
)
ARRAY JOIN
    if(empty(policy_ids), ['(none)'], policy_ids) AS policy_id,
    arrayEnumerate(if(empty(policy_ids), ['(none)'], policy_ids)) AS n
GROUP BY day, tenant, retention_days, node_path, node, team, harness, policy_id, decision, outcome
)
WHERE day < today();

-- rollup_ask_calls_logs
INSERT INTO rollup_ask_calls (day, tenant, retention_kind, retention_days, at, ask_id, node_path, node, team, user_hash, harness, session_id, tool_name, tool_use_id, policy_ids, command_shape)
SELECT day, tenant, retention_kind, retention_days, at, ask_id, node_path, node, team, user_hash, harness, session_id, tool_name, tool_use_id, policy_ids, command_shape
FROM
(
SELECT
    toDate(at) AS day, tenant, 'events' AS retention_kind, retention_days, at, generateUUIDv4() AS ask_id,
    node_path, node, team, user_hash, harness, session_id, tool_name, tool_use_id, policy_ids, command_shape
FROM
(
    SELECT
        Timestamp AS at,
        ResourceAttributes['tempa.tenant'] AS tenant,
        toUInt16(least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(90)), 1),
            3650)) AS retention_days,
        ResourceAttributes['tempa.node'] AS node,
        ResourceAttributes['tempa.node_path'] AS node_path,
        ResourceAttributes['tempa.team'] AS team,
        ResourceAttributes['tempa.user'] AS user_hash,
        multiIf(EventName != '', EventName, LogAttributes['event.name'] != '', LogAttributes['event.name'], Body)
            AS raw_event,
        if(startsWith(ServiceName, 'claude-code') AND NOT startsWith(raw_event, 'claude_code.'),
            concat('claude_code.', raw_event), raw_event) AS event,
        multiIf(
            ServiceName = 'tempa-cli', if(LogAttributes['harness'] != '', LogAttributes['harness'], 'unknown'),
            ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'],
            startsWith(ServiceName, 'claude-code'), 'claude-code',
            'unknown') AS harness,
        if(LogAttributes['session.id'] != '', LogAttributes['session.id'], LogAttributes['conversation.id'])
            AS session_id,
        LogAttributes['tool_name'] AS tool_name,
        LogAttributes['tool_use_id'] AS tool_use_id,
        arrayFilter(x -> x != '', if(startsWith(LogAttributes['policy_ids'], '['),
            JSONExtract(LogAttributes['policy_ids'], 'Array(String)'), splitByChar(',', LogAttributes['policy_ids'])))
            AS policy_ids,
        LogAttributes['command_shape'] AS command_shape
    FROM otel_logs
    WHERE ResourceAttributes['tempa.tenant'] != '' AND event = 'policy.decision' AND LogAttributes['decision'] = 'ask'
)
)
WHERE day < today();

-- rollup_answer_calls_logs_v2
INSERT INTO rollup_answer_calls (day, tenant, retention_kind, retention_days, at, harness, session_id, tool_name, call_id, answer)
SELECT day, tenant, retention_kind, retention_days, at, harness, session_id, tool_name, call_id, answer
FROM
(
SELECT
    toDate(at) AS day, tenant, 'events' AS retention_kind, retention_days, at, harness, session_id, tool_name,
    call_id,
    multiIf(
        lower(source) = 'user_abort' OR decision = 'abort', 'abandoned',
        decision IN ('accept', 'approved', 'approved_for_session', 'modify') OR startsWith(decision, 'approved'),
            'approved',
        'rejected') AS answer
FROM
(
    SELECT
        Timestamp AS at,
        ResourceAttributes['tempa.tenant'] AS tenant,
        toUInt16(least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(90)), 1),
            3650)) AS retention_days,
        multiIf(EventName != '', EventName, LogAttributes['event.name'] != '', LogAttributes['event.name'], Body)
            AS raw_event,
        if(startsWith(ServiceName, 'claude-code') AND NOT startsWith(raw_event, 'claude_code.'),
            concat('claude_code.', raw_event), raw_event) AS event,
        multiIf(
            ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'],
            startsWith(ServiceName, 'claude-code'), 'claude-code',
            'unknown') AS harness,
        if(LogAttributes['session.id'] != '', LogAttributes['session.id'], LogAttributes['conversation.id'])
            AS session_id,
        if(LogAttributes['tool_name'] != '', LogAttributes['tool_name'], LogAttributes['function_name'])
            AS tool_name,
        if(LogAttributes['call_id'] != '', LogAttributes['call_id'], LogAttributes['tool_use_id']) AS call_id,
        LogAttributes['decision'] AS decision,
        LogAttributes['source'] AS source
    FROM otel_logs
    WHERE ResourceAttributes['tempa.tenant'] != ''
        AND event IN ('claude_code.tool_decision', 'codex.tool_decision', 'gemini_cli.tool_call')
)
WHERE session_id != '' AND decision != '' AND decision != 'auto_accept'
    AND lower(source) NOT IN ('config', 'hook')
)
WHERE day < today();
