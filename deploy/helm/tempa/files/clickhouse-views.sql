-- Tempa retention and views on top of the ClickHouse exporter's otel_* tables. See docs/telemetry.md.
--
-- Run after the OTEL Collector has created its tables (create_schema: true), and again after upgrading it:
--   clickhouse-client --database tempa --queries-file deploy/clickhouse/views.sql
-- Every statement is idempotent. The database is `tempa` (CLICKHOUSE_DATABASE on the collector).

-- Retention ------------------------------------------------------------------------------------------------
--
-- tempa-api stamps every resource with `tempa.retention_days` from the tenant settings: the events retention
-- (default 90 days) on logs, the aggregates retention (default 396 days, 13 months) on metrics. TTL is
-- evaluated per row, so tenants with different settings can share the tables. The literals below are only
-- the fallback for rows without the attribute and are clamped to 1..3650 days.
-- ttl_only_drop_parts = 0 lets ClickHouse delete expired rows inside a daily part instead of waiting until the
-- whole part has expired (which would apply the longest retention in the part to everyone in it).

ALTER TABLE otel_logs MODIFY SETTING ttl_only_drop_parts = 0;
ALTER TABLE otel_logs MODIFY TTL toDateTime(Timestamp) + toIntervalDay(
    least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(90)), 1), 3650));

ALTER TABLE otel_metrics_sum MODIFY SETTING ttl_only_drop_parts = 0;
ALTER TABLE otel_metrics_sum MODIFY TTL TimeUnix + toIntervalDay(
    least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(396)), 1), 3650));

ALTER TABLE otel_metrics_gauge MODIFY SETTING ttl_only_drop_parts = 0;
ALTER TABLE otel_metrics_gauge MODIFY TTL TimeUnix + toIntervalDay(
    least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(396)), 1), 3650));

ALTER TABLE otel_metrics_histogram MODIFY SETTING ttl_only_drop_parts = 0;
ALTER TABLE otel_metrics_histogram MODIFY TTL TimeUnix + toIntervalDay(
    least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(396)), 1), 3650));

ALTER TABLE otel_metrics_exponential_histogram MODIFY SETTING ttl_only_drop_parts = 0;
ALTER TABLE otel_metrics_exponential_histogram MODIFY TTL TimeUnix + toIntervalDay(
    least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(396)), 1), 3650));

ALTER TABLE otel_metrics_summary MODIFY SETTING ttl_only_drop_parts = 0;
ALTER TABLE otel_metrics_summary MODIFY TTL TimeUnix + toIntervalDay(
    least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(396)), 1), 3650));

-- Spans (GitHub Copilot, TEMPA-165) are events: tempa-api stamps the events retention on them.
ALTER TABLE otel_traces MODIFY SETTING ttl_only_drop_parts = 0;
ALTER TABLE otel_traces MODIFY TTL toDateTime(Timestamp) + toIntervalDay(
    least(greatest(toUInt32OrDefault(ResourceAttributes['tempa.retention_days'], toUInt32(90)), 1), 3650));

-- The exporter's trace-id index next to otel_traces holds trace ids and start and end times only: no tenant to
-- key a retention or a row policy on. It keeps the default events retention, and the KPI reader cannot read it
-- (the REVOKE below the grant).
ALTER TABLE otel_traces_trace_id_ts MODIFY TTL toDateTime(Start) + toIntervalDay(90);

-- Base views -----------------------------------------------------------------------------------------------
--
-- Every view is SQL SECURITY INVOKER (ClickHouse's default for plain views, spelled out because it matters):
-- a view reads the otel_* tables as the user who queries it, so the tenant row policies at the end of this
-- file apply to the KPI reader through every view.

-- The harness (TEMPA-136) is a column of every view. A harness's own telemetry gets `tempa.harness` stamped at
-- ingest from its service.name (api/tempa_api/telemetry/harness.py); the tempa CLI serves every harness from one
-- token, so its events name their harness themselves (`harness`, added by the hook). Rows from before the
-- stamp are Claude Code's; anything else is 'unknown'. Per-harness names map onto one model below (`activity`,
-- the token and decision columns); docs/telemetry.md#harnesses lists the mapping and the gaps.

-- One row per log event, with the Tempa attributes as columns and a canonical event name:
-- Claude Code's `user_prompt` becomes `claude_code.user_prompt`, Tempa's `policy.decision` stays as it is.
CREATE OR REPLACE VIEW events SQL SECURITY INVOKER AS
SELECT
    Timestamp AS ts,
    ResourceAttributes['tempa.tenant'] AS tenant,
    ResourceAttributes['tempa.node'] AS node,
    ResourceAttributes['tempa.node_path'] AS node_path,
    ResourceAttributes['tempa.team'] AS team,
    ResourceAttributes['tempa.device'] AS device,
    ResourceAttributes['tempa.user'] AS user_hash,
    ResourceAttributes['tempa.profile_version'] AS profile_version,
    ServiceName AS service,
    multiIf(EventName != '', EventName, LogAttributes['event.name'] != '', LogAttributes['event.name'], Body)
        AS raw_event,
    if(startsWith(ServiceName, 'claude-code') AND NOT startsWith(raw_event, 'claude_code.'),
        concat('claude_code.', raw_event), raw_event) AS event,
    -- Codex names its session `conversation.id`.
    if(LogAttributes['session.id'] != '', LogAttributes['session.id'], LogAttributes['conversation.id'])
        AS session_id,
    LogAttributes AS attributes,
    -- team or named: the node's work board visibility when the row was recorded (TEMPA-035).
    if(ResourceAttributes['tempa.work_board'] = 'named', 'named', 'team') AS work_board,
    multiIf(
        ServiceName = 'tempa-cli', if(LogAttributes['harness'] != '', LogAttributes['harness'], 'unknown'),
        ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'],
        startsWith(ServiceName, 'claude-code'), 'claude-code',
        'unknown') AS harness,
    -- What the event is in Tempa's model, whichever harness sent it. `hook.*` are the tempa CLI's own events for a
    -- harness that exports nothing Tempa can read (Antigravity, `telemetry-from-hook`, TEMPA-182).
    multiIf(
        event IN ('claude_code.user_prompt', 'codex.user_prompt', 'gemini_cli.user_prompt', 'hook.prompt'), 'prompt',
        event IN ('claude_code.api_request', 'codex.api_request', 'gemini_cli.api_request', 'hook.model_call'),
            'api_request',
        event IN ('claude_code.api_error', 'gemini_cli.api_error'), 'api_error',
        event IN ('claude_code.tool_result', 'codex.tool_result', 'gemini_cli.tool_call', 'hook.tool_result'),
            'tool_result',
        '') AS activity
FROM otel_logs
WHERE ResourceAttributes['tempa.tenant'] != '';

-- One row per counter data point (Claude Code's, Gemini CLI's and, since its CLI 1.0, GitHub Copilot's metrics are
-- counters, exported with delta temporality), plus the sum of each GenAI token usage histogram point (GitHub Copilot
-- before its CLI 1.0). Gemini CLI records the same input and output tokens as that histogram too (TEMPA-156): its
-- counter is the one counted, so its histogram points are left out here.
CREATE OR REPLACE VIEW metric_points SQL SECURITY INVOKER AS
SELECT
    TimeUnix AS ts,
    ResourceAttributes['tempa.tenant'] AS tenant,
    ResourceAttributes['tempa.node'] AS node,
    ResourceAttributes['tempa.node_path'] AS node_path,
    ResourceAttributes['tempa.team'] AS team,
    ResourceAttributes['tempa.device'] AS device,
    ResourceAttributes['tempa.user'] AS user_hash,
    ResourceAttributes['tempa.profile_version'] AS profile_version,
    ServiceName AS service,
    MetricName AS metric,
    Attributes['session.id'] AS session_id,
    Attributes AS attributes,
    Value AS value,
    AggregationTemporality = 1 AS is_delta,
    multiIf(
        ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'],
        startsWith(ServiceName, 'claude-code'), 'claude-code',
        'unknown') AS harness
FROM otel_metrics_sum
WHERE ResourceAttributes['tempa.tenant'] != ''
UNION ALL
SELECT
    TimeUnix AS ts,
    ResourceAttributes['tempa.tenant'] AS tenant,
    ResourceAttributes['tempa.node'] AS node,
    ResourceAttributes['tempa.node_path'] AS node_path,
    ResourceAttributes['tempa.team'] AS team,
    ResourceAttributes['tempa.device'] AS device,
    ResourceAttributes['tempa.user'] AS user_hash,
    ResourceAttributes['tempa.profile_version'] AS profile_version,
    ServiceName AS service,
    MetricName AS metric,
    Attributes['session.id'] AS session_id,
    Attributes AS attributes,
    Sum AS value,
    AggregationTemporality = 1 AS is_delta,
    if(ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'], 'unknown') AS harness
FROM otel_metrics_histogram
WHERE ResourceAttributes['tempa.tenant'] != '' AND MetricName = 'gen_ai.client.token.usage'
    AND ResourceAttributes['tempa.harness'] != 'gemini-cli';

-- One row per GenAI span (GitHub Copilot, TEMPA-165; names from the Copilot CLI command reference, "OpenTelemetry
-- monitoring"): agent turns (`invoke_agent`, the root), model calls (`chat`) and tool calls (`execute_tool`).
-- Tokens per day and model stay in token_usage (Copilot's counters, or its older histogram); a session's tokens
-- come from its `invoke_agent` spans (sessions, TEMPA-199), since the counters carry no session. `nano_aiu`
-- (1 AIU = 10^9) is on `invoke_agent` and `chat` alike: sum it over `invoke_agent` rows only, or it counts twice.
-- Defined before the KPI views, which read it.
CREATE OR REPLACE VIEW genai_spans SQL SECURITY INVOKER AS
SELECT
    if(ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'], 'unknown') AS harness,
    Timestamp AS ts,
    ResourceAttributes['tempa.tenant'] AS tenant,
    ResourceAttributes['tempa.node'] AS node,
    ResourceAttributes['tempa.node_path'] AS node_path,
    ResourceAttributes['tempa.team'] AS team,
    ResourceAttributes['tempa.device'] AS device,
    ResourceAttributes['tempa.user'] AS user_hash,
    ResourceAttributes['tempa.profile_version'] AS profile_version,
    ServiceName AS service,
    ResourceAttributes['service.version'] AS service_version,
    TraceId AS trace_id,
    SpanAttributes['gen_ai.conversation.id'] AS conversation_id,
    SpanName AS span,
    SpanAttributes['gen_ai.operation.name'] AS operation,
    if(SpanAttributes['gen_ai.response.model'] != '', SpanAttributes['gen_ai.response.model'],
        SpanAttributes['gen_ai.request.model']) AS model,
    toUInt64OrZero(SpanAttributes['github.copilot.nano_aiu']) AS nano_aiu,
    SpanAttributes['gen_ai.tool.name'] AS tool_name,
    Duration / 1000000 AS duration_ms,
    StatusCode AS status,
    SpanAttributes AS attributes
FROM otel_traces
WHERE ResourceAttributes['tempa.tenant'] != '' AND SpanAttributes['gen_ai.operation.name'] != '';

-- KPI views ------------------------------------------------------------------------------------------------

-- One row per harness session, from its events and its counters.
CREATE OR REPLACE VIEW sessions SQL SECURITY INVOKER AS
SELECT
    tenant,
    node,
    node_path,
    team,
    device,
    user_hash,
    session_id,
    -- One harness per session; events of an older CLI that did not name it say 'unknown'.
    if(countIf(row_harness != 'unknown') > 0, anyIf(row_harness, row_harness != 'unknown'), 'unknown') AS harness,
    min(at) AS started_at,
    max(at) AS last_seen_at,
    argMax(stamped_version, at) AS profile_version,
    countIf(activity = 'prompt') AS prompts,
    countIf(activity = 'api_request') AS api_requests,
    countIf(activity = 'api_error') AS api_errors,
    countIf(activity = 'tool_result') AS tool_results,
    countIf(name = 'policy.decision' AND attributes['decision'] = 'deny') AS policy_denials,
    -- Only Claude Code reports a cost in USD (docs/telemetry.md#harnesses).
    sumIf(amount, name = 'claude_code.cost.usage') AS cost_usd,
    -- Gemini CLI's cached tokens are part of its input (TEMPA-156), so its `cache` points are not added again.
    -- GitHub Copilot's CLI 1.0 counters carry no session (TEMPA-199): its session's tokens are those of its agent
    -- turns (`invoke_agent` spans). An older Copilot's histogram has the session, and then the spans are not added.
    sumIf(amount, name IN ('claude_code.token.usage', 'gen_ai.client.token.usage', 'codex.sse_event')
        OR (name = 'gemini_cli.token.usage' AND attributes['type'] != 'cache'))
        + if(countIf(name = 'gen_ai.client.token.usage') > 0, 0, sumIf(amount, name = 'span.invoke_agent'))
        AS tokens,
    sumIf(amount, name = 'claude_code.active_time.total') AS active_seconds,
    sumIf(amount, name IN ('claude_code.lines_of_code.count', 'gemini_cli.lines.changed')
        AND attributes['type'] = 'added') AS lines_added,
    sumIf(amount, name IN ('claude_code.lines_of_code.count', 'gemini_cli.lines.changed')
        AND attributes['type'] = 'removed') AS lines_removed,
    sumIf(amount, name = 'claude_code.commit.count') AS commits,
    sumIf(amount, name = 'claude_code.pull_request.count') AS pull_requests
FROM
(
    -- Codex reports tokens per response in its logs (`codex.sse_event`), not as metrics. Its input count includes
    -- the cached tokens and its output count the reasoning tokens (TEMPA-147), so input plus output is the total.
    SELECT tenant, node, node_path, team, device, user_hash, session_id, profile_version AS stamped_version,
        harness AS row_harness, activity, toDateTime(ts) AS at, event AS name, attributes,
        if(event = 'codex.sse_event', toFloat64OrZero(attributes['input_token_count'])
            + toFloat64OrZero(attributes['output_token_count']), toFloat64(0)) AS amount
    FROM events
    WHERE session_id != ''
    UNION ALL
    SELECT tenant, node, node_path, team, device, user_hash, session_id, profile_version AS stamped_version,
        harness AS row_harness, '' AS activity, ts AS at, metric AS name, attributes, value AS amount
    FROM metric_points
    WHERE session_id != '' AND is_delta
    UNION ALL
    -- A Copilot agent turn: its input (with the cached tokens) and output (with the reasoning tokens), as Codex's.
    -- `gen_ai.conversation.id` is the hook payloads' `sessionId`, the session of Tempa's own events.
    SELECT tenant, node, node_path, team, device, user_hash, conversation_id AS session_id,
        profile_version AS stamped_version, harness AS row_harness, '' AS activity, toDateTime(ts) AS at,
        'span.invoke_agent' AS name, attributes,
        toFloat64OrZero(attributes['gen_ai.usage.input_tokens'])
            + toFloat64OrZero(attributes['gen_ai.usage.output_tokens']) AS amount
    FROM genai_spans
    WHERE conversation_id != '' AND operation = 'invoke_agent'
)
GROUP BY tenant, node, node_path, team, device, user_hash, session_id;

-- `sessions` from the rows at or after {since} only: a parameterized view, read as
-- `FROM sessions_since(since = {lookback:DateTime})`. The bound sits on each source's own time column, below the
-- GROUP BY, so ClickHouse prunes the daily partitions; a filter on `started_at` or `last_seen_at` of `sessions`
-- cannot (it is an aggregate) and reads every row the retention keeps. The totals and `started_at` are those of
-- the session's rows since {since}: callers look back further than their window (tempa-api's ClickHouse store,
-- `telemetry_store/clickhouse/sql/`). Same columns and rules as `sessions` above; change both together.
-- `sessions` stays for callers (and older tempa-api images) that need the whole session.
CREATE OR REPLACE VIEW sessions_since SQL SECURITY INVOKER AS
SELECT
    tenant,
    node,
    node_path,
    team,
    device,
    user_hash,
    session_id,
    if(countIf(row_harness != 'unknown') > 0, anyIf(row_harness, row_harness != 'unknown'), 'unknown') AS harness,
    min(at) AS started_at,
    max(at) AS last_seen_at,
    argMax(stamped_version, at) AS profile_version,
    countIf(activity = 'prompt') AS prompts,
    countIf(activity = 'api_request') AS api_requests,
    countIf(activity = 'api_error') AS api_errors,
    countIf(activity = 'tool_result') AS tool_results,
    countIf(name = 'policy.decision' AND attributes['decision'] = 'deny') AS policy_denials,
    sumIf(amount, name = 'claude_code.cost.usage') AS cost_usd,
    sumIf(amount, name IN ('claude_code.token.usage', 'gen_ai.client.token.usage', 'codex.sse_event')
        OR (name = 'gemini_cli.token.usage' AND attributes['type'] != 'cache'))
        + if(countIf(name = 'gen_ai.client.token.usage') > 0, 0, sumIf(amount, name = 'span.invoke_agent'))
        AS tokens,
    sumIf(amount, name = 'claude_code.active_time.total') AS active_seconds,
    sumIf(amount, name IN ('claude_code.lines_of_code.count', 'gemini_cli.lines.changed')
        AND attributes['type'] = 'added') AS lines_added,
    sumIf(amount, name IN ('claude_code.lines_of_code.count', 'gemini_cli.lines.changed')
        AND attributes['type'] = 'removed') AS lines_removed,
    sumIf(amount, name = 'claude_code.commit.count') AS commits,
    sumIf(amount, name = 'claude_code.pull_request.count') AS pull_requests
FROM
(
    SELECT tenant, node, node_path, team, device, user_hash, session_id, profile_version AS stamped_version,
        harness AS row_harness, activity, toDateTime(ts) AS at, event AS name, attributes,
        if(event = 'codex.sse_event', toFloat64OrZero(attributes['input_token_count'])
            + toFloat64OrZero(attributes['output_token_count']), toFloat64(0)) AS amount
    FROM events
    WHERE ts >= {since:DateTime} AND session_id != ''
    UNION ALL
    SELECT tenant, node, node_path, team, device, user_hash, session_id, profile_version AS stamped_version,
        harness AS row_harness, '' AS activity, ts AS at, metric AS name, attributes, value AS amount
    FROM metric_points
    WHERE ts >= {since:DateTime} AND session_id != '' AND is_delta
    UNION ALL
    SELECT tenant, node, node_path, team, device, user_hash, conversation_id AS session_id,
        profile_version AS stamped_version, harness AS row_harness, '' AS activity, toDateTime(ts) AS at,
        'span.invoke_agent' AS name, attributes,
        toFloat64OrZero(attributes['gen_ai.usage.input_tokens'])
            + toFloat64OrZero(attributes['gen_ai.usage.output_tokens']) AS amount
    FROM genai_spans
    WHERE ts >= {since:DateTime} AND conversation_id != '' AND operation = 'invoke_agent'
)
GROUP BY tenant, node, node_path, team, device, user_hash, session_id;

-- Every tool decision: Tempa's policy engine (`policy.decision`, origin `tempa`, from the hook of whichever
-- harness) and the harnesses' own permission decisions (origin = the harness): `claude_code.tool_decision`,
-- `codex.tool_decision`, `gemini_cli.tool_call` and GitHub Copilot's `permission` spans (CLI 1.0, TEMPA-199:
-- `github.copilot.permission.kind` as the source, `...result` as the decision, such as
-- `denied-no-approval-rule-and-could-not-request-from-user`). Only denied calls had one in the recording, so
-- Tempa's hook stays the full record of Copilot's decisions (`decisions-from-hook`). `outcome` is allow, deny or ask
-- whatever the harness calls it.
CREATE OR REPLACE VIEW tool_decisions SQL SECURITY INVOKER AS
SELECT
    ts,
    tenant,
    node,
    node_path,
    team,
    device,
    user_hash,
    profile_version,
    session_id,
    harness,
    origin,
    tool_name,
    decision,
    multiIf(
        decision IN ('allow', 'guidance', 'accept', 'auto_accept', 'modify', 'approved', 'approved_for_session'),
            'allow',
        decision IN ('deny', 'reject', 'denied', 'abort'), 'deny',
        startsWith(decision, 'denied-'), 'deny',
        startsWith(decision, 'approved-'), 'allow',
        decision) AS outcome,
    decision_source,
    policy_ids,
    bundle_version,
    latency_ms
FROM
(
    SELECT ts, tenant, node, node_path, team, device, user_hash, profile_version, session_id, harness,
        if(event = 'policy.decision', 'tempa', harness) AS origin,
        if(attributes['tool_name'] != '', attributes['tool_name'], attributes['function_name']) AS tool_name,
        attributes['decision'] AS decision,
        attributes['source'] AS decision_source,
        arrayFilter(x -> x != '', if(startsWith(attributes['policy_ids'], '['),
            JSONExtract(attributes['policy_ids'], 'Array(String)'), splitByChar(',', attributes['policy_ids'])))
            AS policy_ids,
        attributes['bundle_version'] AS bundle_version,
        toFloat64OrNull(attributes['latency_ms']) AS latency_ms
    FROM events
    WHERE event IN ('policy.decision', 'claude_code.tool_decision', 'codex.tool_decision', 'gemini_cli.tool_call')
    UNION ALL
    SELECT Timestamp AS ts,
        ResourceAttributes['tempa.tenant'] AS tenant,
        ResourceAttributes['tempa.node'] AS node,
        ResourceAttributes['tempa.node_path'] AS node_path,
        ResourceAttributes['tempa.team'] AS team,
        ResourceAttributes['tempa.device'] AS device,
        ResourceAttributes['tempa.user'] AS user_hash,
        ResourceAttributes['tempa.profile_version'] AS profile_version,
        SpanAttributes['gen_ai.conversation.id'] AS session_id,
        if(ResourceAttributes['tempa.harness'] != '', ResourceAttributes['tempa.harness'], 'unknown') AS harness,
        harness AS origin,
        SpanAttributes['github.copilot.permission.tool_name'] AS tool_name,
        SpanAttributes['github.copilot.permission.result'] AS decision,
        SpanAttributes['github.copilot.permission.kind'] AS decision_source,
        CAST([], 'Array(String)') AS policy_ids,
        '' AS bundle_version,
        CAST(NULL, 'Nullable(Float64)') AS latency_ms
    FROM otel_traces
    WHERE ResourceAttributes['tempa.tenant'] != '' AND SpanName = 'permission'
        AND SpanAttributes['github.copilot.permission.result'] != ''
);

-- Tokens and cost per day, user, harness and model: Claude Code's and Gemini CLI's token counters, Copilot's
-- GenAI inference usage counters (its CLI 1.0) or token histograms (before), and Codex's per-response token counts.
-- Gemini's `thought` tokens count as output, its `tool` (tool-use prompt) tokens as input and its `cache` as cache
-- reads, taken out of its input, which includes them (promptTokenCount, TEMPA-156). Copilot's input includes the
-- cached tokens, read and written, and its output the reasoning tokens (the counters' descriptions, TEMPA-199): its
-- cache reads and writes are taken out of its input, its reasoning tokens are not added. Only Claude Code reports a
-- cost: cost_usd is NULL for the others.
CREATE OR REPLACE VIEW token_usage SQL SECURITY INVOKER AS
SELECT
    day,
    tenant,
    node,
    node_path,
    team,
    device,
    user_hash,
    harness,
    model,
    sumIf(tokens, token_type = 'input') AS input_tokens,
    sumIf(tokens, token_type IN ('output', 'thought')) AS output_tokens,
    sumIf(tokens, token_type IN ('cacheRead', 'cache')) AS cache_read_tokens,
    sumIf(tokens, token_type = 'cacheCreation') AS cache_creation_tokens,
    if(countIf(is_cost = 1) > 0, sumIf(tokens, is_cost = 1), NULL) AS cost_usd
FROM
(
    SELECT toDate(ts) AS day, tenant, node, node_path, team, device, user_hash, harness,
        multiIf(attributes['model'] != '', attributes['model'],
            attributes['gen_ai.response.model'] != '', attributes['gen_ai.response.model'],
            attributes['gen_ai.request.model']) AS model,
        multiIf(metric = 'gen_ai.client.token.usage', attributes['gen_ai.token.type'],
            metric = 'gemini_cli.token.usage' AND attributes['type'] = 'tool', 'input',
            metric = 'gen_ai.client.inference.usage.input_tokens', 'input',
            metric = 'gen_ai.client.inference.usage.output_tokens', 'output',
            metric = 'gen_ai.client.inference.usage.cache_read.input_tokens', 'cacheRead',
            metric = 'gen_ai.client.inference.usage.cache_write.input_tokens', 'cacheCreation',
            attributes['type']) AS token_type,
        toUInt8(metric = 'claude_code.cost.usage') AS is_cost,
        value AS tokens
    FROM metric_points
    WHERE metric IN ('claude_code.token.usage', 'claude_code.cost.usage', 'gemini_cli.token.usage',
        'gen_ai.client.token.usage', 'gen_ai.client.inference.usage.input_tokens',
        'gen_ai.client.inference.usage.output_tokens', 'gen_ai.client.inference.usage.cache_read.input_tokens',
        'gen_ai.client.inference.usage.cache_write.input_tokens') AND is_delta
    UNION ALL
    -- Copilot's input includes its cache reads and writes (TEMPA-199): input is what the cache did not serve or take.
    SELECT toDate(ts) AS day, tenant, node, node_path, team, device, user_hash, harness,
        multiIf(attributes['model'] != '', attributes['model'],
            attributes['gen_ai.response.model'] != '', attributes['gen_ai.response.model'],
            attributes['gen_ai.request.model']) AS model,
        'input' AS token_type, toUInt8(0) AS is_cost, -value AS tokens
    FROM metric_points
    WHERE metric IN ('gen_ai.client.inference.usage.cache_read.input_tokens',
        'gen_ai.client.inference.usage.cache_write.input_tokens') AND is_delta
    UNION ALL
    -- Gemini CLI's input includes the cached tokens (TEMPA-156): input is what was not read from the cache.
    SELECT toDate(ts) AS day, tenant, node, node_path, team, device, user_hash, harness,
        attributes['model'] AS model, 'input' AS token_type, toUInt8(0) AS is_cost, -value AS tokens
    FROM metric_points
    WHERE metric = 'gemini_cli.token.usage' AND attributes['type'] = 'cache' AND is_delta
    UNION ALL
    -- Codex counts cached tokens inside its input and reasoning tokens inside its output (its TokenUsage, TEMPA-147):
    -- input is what was not read from the cache, as for Claude Code.
    SELECT toDate(ts) AS day, tenant, node, node_path, team, device, user_hash, harness,
        attributes['model'] AS model, kind.1 AS token_type, toUInt8(0) AS is_cost, kind.2 AS tokens
    FROM events
    ARRAY JOIN [
        ('input', greatest(toFloat64OrZero(attributes['input_token_count'])
            - toFloat64OrZero(attributes['cached_token_count']), toFloat64(0))),
        ('output', toFloat64OrZero(attributes['output_token_count'])),
        ('cacheRead', toFloat64OrZero(attributes['cached_token_count']))] AS kind
    WHERE event = 'codex.sse_event' AND attributes['event.kind'] = 'response.completed'
)
GROUP BY day, tenant, node, node_path, team, device, user_hash, harness, model;

-- Every `tempa sync` that reported `profile.synced`. The event's own profile_version wins over the one in
-- the token, which may predate the sync.
CREATE OR REPLACE VIEW profile_syncs SQL SECURITY INVOKER AS
SELECT
    ts,
    tenant,
    node,
    node_path,
    team,
    device,
    user_hash,
    if(synced_version != '', synced_version, stamped_version) AS profile_version,
    attributes['changed'] = 'true' AS changed,
    toFloat64OrNull(attributes['duration_ms']) AS duration_ms,
    attributes,
    -- 'unknown' for a `tempa sync` in a terminal: no harness asked for it.
    harness
FROM
(
    SELECT ts, tenant, node, node_path, team, device, user_hash, attributes, harness,
        attributes['profile_version'] AS synced_version, profile_version AS stamped_version
    FROM events
    WHERE event = 'profile.synced'
);

-- The work board (TEMPA-E2): the CLI's work.item and work.step events of harness sessions, one row each.
-- work.item without a session (sent when `tempa work start` sets it) is left out: sessions repeat it.
CREATE OR REPLACE VIEW work_events SQL SECURITY INVOKER AS
SELECT
    ts,
    tenant,
    node,
    node_path,
    team,
    user_hash,
    session_id,
    work_board,
    event,
    -- GitHub and GitLab keys (org/repo#45) in lower case: CLIs before 0.1.2 kept the case of a URL, so one issue
    -- had two keys (from the prompt and from the branch). Jira, Azure DevOps and link keys are left alone.
    if(match(attributes['key'], '^[^#/: ]+/[^#: ]+#[0-9]+$'), lower(attributes['key']), attributes['key']) AS key,
    attributes['url'] AS url,
    attributes['title'] AS title,
    attributes['tracker'] AS tracker,
    attributes['source'] AS source,
    attributes['branch'] AS branch,
    attributes['cleared'] = 'true' AS cleared,
    attributes['step'] AS step,
    attributes['sub_step'] AS sub_step,
    harness
FROM events
WHERE service = 'tempa-cli' AND event IN ('work.item', 'work.step') AND session_id != '';

-- Rollups (#674) -------------------------------------------------------------------------------------------
--
-- The views above read the Map attributes of every raw row on every call. These tables hold the same numbers
-- added up per day at ingest: materialized views on the otel_* tables fill them as the collector inserts, so a
-- KPI reads a few rows per session and day instead of every event. docs/telemetry.md#rollups.
--
-- * `rollup_session_days`: one row per session, day and stamped retention, with the partial totals of the
--   `sessions` columns (four materialized views, one per source table, with the `sessions` rules).
-- * `rollup_decision_days`: Tempa's own decisions (`policy.decision`) per day, node, team, harness, policy and
--   decision (one materialized view on otel_logs).
--
-- Created with IF NOT EXISTS: re-applying this file never touches them or their rows. They only see rows
-- inserted after they were created; deploy/clickhouse/backfill-rollups.sql fills in the days before, once
-- (docs/operations.md, "ClickHouse rollups"). To change a materialized view's SELECT, drop it and the rollup
-- in a one-off step, apply this file and run the backfill again.
--
-- Retention: every row keeps the retention stamped on the raw rows it adds up (`tempa.retention_days`, the
-- same fallbacks and bounds as the TTLs above) and whether that is the events or the aggregates retention
-- (`retention_kind`), so the TTL and the retention purge (tempa-api, telemetry_retention.py) treat it as they
-- treat its raw rows. A day's row expires at the start of the day the retention ends, never later than its
-- raw rows. Partitioned per day like the otel_* tables, ordered by tenant then session.

CREATE TABLE IF NOT EXISTS rollup_session_days
(
    day Date,
    tenant String,
    session_id String,
    retention_kind LowCardinality(String),
    retention_days UInt16,
    node String,
    node_path String,
    team String,
    device String,
    user_hash String,
    -- The session's harness, '' when its rows only said 'unknown'.
    seen_harness SimpleAggregateFunction(max, String),
    first_at SimpleAggregateFunction(min, DateTime),
    last_at SimpleAggregateFunction(max, DateTime),
    version_state AggregateFunction(argMax, String, DateTime),
    prompts SimpleAggregateFunction(sum, UInt64),
    api_requests SimpleAggregateFunction(sum, UInt64),
    api_errors SimpleAggregateFunction(sum, UInt64),
    tool_results SimpleAggregateFunction(sum, UInt64),
    policy_denials SimpleAggregateFunction(sum, UInt64),
    cost_usd SimpleAggregateFunction(sum, Float64),
    -- `sessions.tokens` = counted_tokens + (agent_turn_tokens unless the session has token_points).
    counted_tokens SimpleAggregateFunction(sum, Float64),
    token_points SimpleAggregateFunction(sum, UInt64),
    agent_turn_tokens SimpleAggregateFunction(sum, Float64),
    active_seconds SimpleAggregateFunction(sum, Float64),
    lines_added SimpleAggregateFunction(sum, Float64),
    lines_removed SimpleAggregateFunction(sum, Float64),
    commits SimpleAggregateFunction(sum, Float64),
    pull_requests SimpleAggregateFunction(sum, Float64)
)
ENGINE = AggregatingMergeTree
PARTITION BY day
ORDER BY (tenant, session_id, day, retention_kind, retention_days, node_path, node, team, device, user_hash)
TTL toDateTime(day) + toIntervalDay(retention_days)
SETTINGS ttl_only_drop_parts = 0;

-- The four sources of `sessions`: log events, delta counters, the GenAI token histogram (Copilot before its
-- CLI 1.0, not Gemini CLI) and Copilot's agent turns. Each one turns its rows into (name, amount, attributes,
-- activity) as the `events`, `metric_points` and `genai_spans` views do, and adds them up with the `sessions`
-- rules. The SELECTs are copied verbatim into backfill-rollups.sql (a unit test checks it).
CREATE MATERIALIZED VIEW IF NOT EXISTS rollup_session_days_logs TO rollup_session_days AS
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
GROUP BY day, tenant, session_id, retention_days, node, node_path, team, device, user_hash;

CREATE MATERIALIZED VIEW IF NOT EXISTS rollup_session_days_metrics TO rollup_session_days AS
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
GROUP BY day, tenant, session_id, retention_days, node, node_path, team, device, user_hash;

CREATE MATERIALIZED VIEW IF NOT EXISTS rollup_session_days_histograms TO rollup_session_days AS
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
GROUP BY day, tenant, session_id, retention_days, node, node_path, team, device, user_hash;

CREATE MATERIALIZED VIEW IF NOT EXISTS rollup_session_days_agent_turns TO rollup_session_days AS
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
GROUP BY day, tenant, session_id, retention_days, node, node_path, team, device, user_hash;

CREATE TABLE IF NOT EXISTS rollup_decision_days
(
    day Date,
    tenant String,
    retention_kind LowCardinality(String),
    retention_days UInt16,
    node_path String,
    node String,
    team String,
    harness LowCardinality(String),
    -- One row per policy that decided ('(none)' when none did), as the policy_decisions KPI counts them.
    policy_id String,
    decision LowCardinality(String),
    outcome LowCardinality(String),
    -- Rows per policy, and the decisions themselves (each decision once, on its first policy).
    decisions UInt64,
    decision_events UInt64
)
ENGINE = SummingMergeTree((decisions, decision_events))
PARTITION BY day
ORDER BY (tenant, day, node_path, team, harness, policy_id, decision, outcome, node, retention_kind, retention_days)
TTL toDateTime(day) + toIntervalDay(retention_days)
SETTINGS ttl_only_drop_parts = 0;

-- Tempa's own decisions as `tool_decisions` reads them (origin 'tempa': a `policy.decision` event of the tempa
-- CLI), with its policy ids and outcome rules. Copied verbatim into backfill-rollups.sql.
CREATE MATERIALIZED VIEW IF NOT EXISTS rollup_decision_days_logs TO rollup_decision_days AS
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
GROUP BY day, tenant, retention_days, node_path, node, team, harness, policy_id, decision, outcome;

-- The asks report (#679) pairs each of Tempa's asks with the developer's answer, which the harness logs as its
-- own decision. The two arrive from two exporters in separate inserts, and a materialized view only sees one
-- insert: so the rollups keep one narrow row per ask and per answer (no Map columns, only the calls that
-- matter), and `tempa_asks_between` pairs them when it is read.
--
-- * `rollup_ask_calls`: every `policy.decision` with decision `ask`, with its rule (`policy_ids`), the call's
--   shape (`command_shape`, never its arguments) and the harness's id for the call (`tool_use_id`).
-- * `rollup_answer_calls`: the harnesses' own decisions a person gave (`claude_code.tool_decision`,
--   `codex.tool_decision`, `gemini_cli.tool_call` with a decision): not those their config took
--   (`source` config), a hook's own (`source` hook: Tempa's or another PreToolUse or PermissionRequest hook's
--   decision, no one's answer) or Gemini's `auto_accept`. `answer` is approved, rejected or abandoned.
CREATE TABLE IF NOT EXISTS rollup_ask_calls
(
    day Date,
    tenant String,
    retention_kind LowCardinality(String),
    retention_days UInt16,
    at DateTime64(9),
    ask_id UUID,
    node_path String,
    node String,
    team String,
    user_hash String,
    harness LowCardinality(String),
    session_id String,
    tool_name String,
    tool_use_id String,
    policy_ids Array(String),
    command_shape String
)
ENGINE = MergeTree
PARTITION BY day
ORDER BY (tenant, session_id, at)
TTL toDateTime(day) + toIntervalDay(retention_days)
SETTINGS ttl_only_drop_parts = 0;

-- Copied verbatim into backfill-rollups.sql.
CREATE MATERIALIZED VIEW IF NOT EXISTS rollup_ask_calls_logs TO rollup_ask_calls AS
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
);

CREATE TABLE IF NOT EXISTS rollup_answer_calls
(
    day Date,
    tenant String,
    retention_kind LowCardinality(String),
    retention_days UInt16,
    at DateTime64(9),
    harness LowCardinality(String),
    session_id String,
    tool_name String,
    call_id String,
    answer LowCardinality(String)
)
ENGINE = MergeTree
PARTITION BY day
ORDER BY (tenant, session_id, at)
TTL toDateTime(day) + toIntervalDay(retention_days)
SETTINGS ttl_only_drop_parts = 0;

-- Claude Code's `user_abort` (the developer pressed Esc) and Codex's `abort` are abandoned. Copied verbatim into
-- backfill-rollups.sql.
-- `_v2`: the first definition (`rollup_answer_calls_logs`) also kept Claude Code's `source` hook decisions as
-- answers. A materialized view `IF NOT EXISTS` is never redefined, so the old one is dropped and this one gets a
-- new name; the backfill recomputes the days before (docs/operations.md, "ClickHouse rollups").
DROP VIEW IF EXISTS rollup_answer_calls_logs;
CREATE MATERIALIZED VIEW IF NOT EXISTS rollup_answer_calls_logs_v2 TO rollup_answer_calls AS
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
    AND lower(source) NOT IN ('config', 'hook');

-- `sessions_since` from the rollup: the same columns and, for the same {since}, the same rows. Whole days from
-- the day after {since} come from rollup_session_days; the rows from {since} to that midnight from the raw
-- views (nothing when {since} is a midnight). Read as `FROM sessions_rollup_since(since = {lookback:DateTime})`.
CREATE OR REPLACE VIEW sessions_rollup_since SQL SECURITY INVOKER AS
SELECT
    tenant,
    node,
    node_path,
    team,
    device,
    user_hash,
    session_id,
    -- toString and toDateTime: the plain types of `sessions_since`, not the rollup's SimpleAggregateFunction.
    if(max(seen_harness) != '', toString(max(seen_harness)), 'unknown') AS harness,
    toDateTime(min(first_at)) AS started_at,
    toDateTime(max(last_at)) AS last_seen_at,
    argMaxMerge(version_state) AS profile_version,
    sum(prompts) AS prompts,
    sum(api_requests) AS api_requests,
    sum(api_errors) AS api_errors,
    sum(tool_results) AS tool_results,
    sum(policy_denials) AS policy_denials,
    sum(cost_usd) AS cost_usd,
    sum(counted_tokens) + if(sum(token_points) > 0, 0, sum(agent_turn_tokens)) AS tokens,
    sum(active_seconds) AS active_seconds,
    sum(lines_added) AS lines_added,
    sum(lines_removed) AS lines_removed,
    sum(commits) AS commits,
    sum(pull_requests) AS pull_requests
FROM
(
    SELECT tenant, node, node_path, team, device, user_hash, session_id, seen_harness, first_at, last_at,
        version_state, prompts, api_requests, api_errors, tool_results, policy_denials, cost_usd, counted_tokens,
        token_points, agent_turn_tokens, active_seconds, lines_added, lines_removed, commits, pull_requests
    FROM rollup_session_days
    WHERE day >= toDate(toStartOfDay(addSeconds({since:DateTime}, 86399)))
    UNION ALL
    SELECT
        tenant, node, node_path, team, device, user_hash, session_id,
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
        SELECT tenant, node, node_path, team, device, user_hash, session_id, profile_version AS stamped_version,
            harness AS row_harness, activity, toDateTime(ts) AS at, event AS name, attributes,
            if(event = 'codex.sse_event', toFloat64OrZero(attributes['input_token_count'])
                + toFloat64OrZero(attributes['output_token_count']), toFloat64(0)) AS amount
        FROM events
        WHERE ts >= {since:DateTime} AND ts < toStartOfDay(addSeconds({since:DateTime}, 86399))
            AND session_id != ''
        UNION ALL
        SELECT tenant, node, node_path, team, device, user_hash, session_id, profile_version AS stamped_version,
            harness AS row_harness, '' AS activity, ts AS at, metric AS name, attributes, value AS amount
        FROM metric_points
        WHERE ts >= {since:DateTime} AND ts < toStartOfDay(addSeconds({since:DateTime}, 86399))
            AND session_id != '' AND is_delta
        UNION ALL
        SELECT tenant, node, node_path, team, device, user_hash, conversation_id AS session_id,
            profile_version AS stamped_version, harness AS row_harness, '' AS activity, toDateTime(ts) AS at,
            'span.invoke_agent' AS name, attributes,
            toFloat64OrZero(attributes['gen_ai.usage.input_tokens'])
                + toFloat64OrZero(attributes['gen_ai.usage.output_tokens']) AS amount
        FROM genai_spans
        WHERE ts >= {since:DateTime} AND ts < toStartOfDay(addSeconds({since:DateTime}, 86399))
            AND conversation_id != '' AND operation = 'invoke_agent'
    )
    GROUP BY tenant, node, node_path, team, device, user_hash, session_id
)
GROUP BY tenant, node, node_path, team, device, user_hash, session_id;

-- Tempa's decisions in [{since}, {until}), per node, team, harness, policy, decision and outcome: the whole days
-- inside the period from rollup_decision_days, the hours at either end from `tool_decisions`. `decisions` counts
-- one per policy (as the policy_decisions KPI does), `decision_events` each decision once.
CREATE OR REPLACE VIEW tempa_decisions_between SQL SECURITY INVOKER AS
SELECT
    tenant,
    node,
    node_path,
    team,
    harness,
    policy_id,
    decision,
    outcome,
    sum(decisions) AS decisions,
    sum(decision_events) AS decision_events
FROM
(
    SELECT tenant, node, node_path, team, harness, policy_id, decision, outcome, decisions, decision_events
    FROM rollup_decision_days
    WHERE day >= toDate(toStartOfDay(addSeconds({since:DateTime}, 86399)))
        AND day < toDate(toStartOfDay({until:DateTime}))
    UNION ALL
    SELECT tenant, node, node_path, team, harness, policy_id, decision, outcome,
        count() AS decisions,
        countIf(n = 1) AS decision_events
    FROM tool_decisions
    ARRAY JOIN
        if(empty(policy_ids), ['(none)'], policy_ids) AS policy_id,
        arrayEnumerate(if(empty(policy_ids), ['(none)'], policy_ids)) AS n
    WHERE origin = 'tempa'
        AND ((ts >= {since:DateTime}
                AND ts < least(toStartOfDay(addSeconds({since:DateTime}, 86399)), {until:DateTime}))
            OR (toStartOfDay({until:DateTime}) >= toStartOfDay(addSeconds({since:DateTime}, 86399))
                AND ts >= toStartOfDay({until:DateTime}) AND ts < {until:DateTime}))
    GROUP BY tenant, node, node_path, team, harness, policy_id, decision, outcome
)
GROUP BY tenant, node, node_path, team, harness, policy_id, decision, outcome;

-- Tempa's asks in [{since}, {until}) (#679), one row each, with the developer's answer: the harness's own decision
-- in the same session from 5 seconds before to 15 minutes after the ask, on the same tool call (the ask's
-- `tool_use_id` is the answer's `call_id`), else, where either side has no id, on the same tool name; the first
-- one wins, an id over a name. `outcome`: approved, rejected or abandoned (Esc, or no answer in the window), and
-- `pending` while the window is still open. Asks and answers both come from their rollups.
CREATE OR REPLACE VIEW tempa_asks_between SQL SECURITY INVOKER AS
SELECT
    ask_id,
    any(a_tenant) AS tenant,
    any(a_node) AS node,
    any(a_node_path) AS node_path,
    any(a_team) AS team,
    any(a_harness) AS harness,
    any(a_user_hash) AS user_hash,
    any(a_session_id) AS session_id,
    any(a_at) AS at,
    any(a_tool_name) AS tool_name,
    any(a_policy_ids) AS policy_ids,
    any(a_command_shape) AS command_shape,
    multiIf(
        countIf(pairing > 0) > 0, argMinIf(h_answer, (pairing, h_at), pairing > 0),
        any(a_at) > now64(9) - INTERVAL 15 MINUTE, 'pending',
        'abandoned') AS outcome
FROM
(
    SELECT
        a.ask_id AS ask_id, a.tenant AS a_tenant, a.node AS a_node, a.node_path AS a_node_path, a.team AS a_team,
        a.harness AS a_harness, a.user_hash AS a_user_hash, a.session_id AS a_session_id, a.at AS a_at,
        a.tool_name AS a_tool_name, a.policy_ids AS a_policy_ids, a.command_shape AS a_command_shape,
        h.answer AS h_answer, h.at AS h_at,
        multiIf(
            h.at < a.at - INTERVAL 5 SECOND OR h.at > a.at + INTERVAL 15 MINUTE, 0,
            a.tool_use_id != '' AND h.call_id = a.tool_use_id, 1,
            (a.tool_use_id = '' OR h.call_id = '') AND h.tool_name = a.tool_name, 2,
            0) AS pairing
    FROM
    (
        SELECT ask_id, tenant, node, node_path, team, harness, user_hash, session_id, at, tool_name, tool_use_id,
            policy_ids, command_shape
        FROM rollup_ask_calls
        WHERE day >= toDate({since:DateTime}) AND day <= toDate({until:DateTime})
            AND at >= {since:DateTime} AND at < {until:DateTime}
    ) AS a
    LEFT JOIN
    (
        SELECT tenant, session_id, at, tool_name, call_id, answer
        FROM rollup_answer_calls
        WHERE day >= toDate({since:DateTime} - INTERVAL 1 DAY) AND day <= toDate({until:DateTime} + INTERVAL 1 DAY)
            AND at >= {since:DateTime} - INTERVAL 5 SECOND AND at < {until:DateTime} + INTERVAL 15 MINUTE
    ) AS h
    ON a.tenant = h.tenant AND a.session_id = h.session_id
)
GROUP BY ask_id;

-- Access -------------------------------------------------------------------------------------------------
--
-- tempa-api's KPI queries run as the read-only user Terraform creates next to the writer
-- (in the deployment's infrastructure code). The provider can only make a user admin or not,
-- so the read grant lives here, run by the writer. Idempotent.

GRANT SELECT ON tempa.* TO tempa_reader;
-- No tenant column, so no row policy: the reader does not get the exporter's trace-id index at all.
REVOKE SELECT ON tempa.otel_traces_trace_id_ts FROM tempa_reader;
REVOKE SELECT ON tempa.otel_traces_trace_id_ts_mv FROM tempa_reader;
-- The rollups' materialized views only insert; the reader reads the rollup tables (row policies below).
REVOKE SELECT ON tempa.rollup_session_days_logs FROM tempa_reader;
REVOKE SELECT ON tempa.rollup_session_days_metrics FROM tempa_reader;
REVOKE SELECT ON tempa.rollup_session_days_histograms FROM tempa_reader;
REVOKE SELECT ON tempa.rollup_session_days_agent_turns FROM tempa_reader;
REVOKE SELECT ON tempa.rollup_decision_days_logs FROM tempa_reader;
REVOKE SELECT ON tempa.rollup_ask_calls_logs FROM tempa_reader;
REVOKE SELECT ON tempa.rollup_answer_calls_logs_v2 FROM tempa_reader;

-- Tenant isolation (TEMPA-054) -------------------------------------------------------------------------------
--
-- The reader only ever sees the rows of one tenant: the one tempa-api binds per query in the custom setting
-- SQL_tempa_tenant (the HTTP parameter `SQL_tempa_tenant=<tenant>`, see api/tempa_api/telemetry_store/clickhouse/client.py). A query
-- without it, or with an empty one, sees no rows at all: the policy fails closed. The KPI SQL still filters
-- on the tenant itself (defence in depth).
--
-- `SQL_` is in the server's custom_settings_prefixes by default (the image's config.xml); keep it there if the
-- server config is ever overridden, or every KPI query fails with "unknown setting". Row policies only bind
-- the users they name: the writer (and any other user without a policy) keeps reading every row.

CREATE ROW POLICY OR REPLACE tempa_tenant ON otel_logs FOR SELECT
    USING ResourceAttributes['tempa.tenant'] != ''
      AND ResourceAttributes['tempa.tenant'] = getSettingOrDefault('SQL_tempa_tenant', '')
    TO tempa_reader;
CREATE ROW POLICY OR REPLACE tempa_tenant ON otel_metrics_sum FOR SELECT
    USING ResourceAttributes['tempa.tenant'] != ''
      AND ResourceAttributes['tempa.tenant'] = getSettingOrDefault('SQL_tempa_tenant', '')
    TO tempa_reader;
CREATE ROW POLICY OR REPLACE tempa_tenant ON otel_metrics_gauge FOR SELECT
    USING ResourceAttributes['tempa.tenant'] != ''
      AND ResourceAttributes['tempa.tenant'] = getSettingOrDefault('SQL_tempa_tenant', '')
    TO tempa_reader;
CREATE ROW POLICY OR REPLACE tempa_tenant ON otel_metrics_histogram FOR SELECT
    USING ResourceAttributes['tempa.tenant'] != ''
      AND ResourceAttributes['tempa.tenant'] = getSettingOrDefault('SQL_tempa_tenant', '')
    TO tempa_reader;
CREATE ROW POLICY OR REPLACE tempa_tenant ON otel_metrics_exponential_histogram FOR SELECT
    USING ResourceAttributes['tempa.tenant'] != ''
      AND ResourceAttributes['tempa.tenant'] = getSettingOrDefault('SQL_tempa_tenant', '')
    TO tempa_reader;
CREATE ROW POLICY OR REPLACE tempa_tenant ON otel_metrics_summary FOR SELECT
    USING ResourceAttributes['tempa.tenant'] != ''
      AND ResourceAttributes['tempa.tenant'] = getSettingOrDefault('SQL_tempa_tenant', '')
    TO tempa_reader;
CREATE ROW POLICY OR REPLACE tempa_tenant ON otel_traces FOR SELECT
    USING ResourceAttributes['tempa.tenant'] != ''
      AND ResourceAttributes['tempa.tenant'] = getSettingOrDefault('SQL_tempa_tenant', '')
    TO tempa_reader;
-- The rollups (#674) carry the tenant as a column of their own.
CREATE ROW POLICY OR REPLACE tempa_tenant ON rollup_session_days FOR SELECT
    USING tenant != ''
      AND tenant = getSettingOrDefault('SQL_tempa_tenant', '')
    TO tempa_reader;
CREATE ROW POLICY OR REPLACE tempa_tenant ON rollup_decision_days FOR SELECT
    USING tenant != ''
      AND tenant = getSettingOrDefault('SQL_tempa_tenant', '')
    TO tempa_reader;
CREATE ROW POLICY OR REPLACE tempa_tenant ON rollup_ask_calls FOR SELECT
    USING tenant != ''
      AND tenant = getSettingOrDefault('SQL_tempa_tenant', '')
    TO tempa_reader;
CREATE ROW POLICY OR REPLACE tempa_tenant ON rollup_answer_calls FOR SELECT
    USING tenant != ''
      AND tenant = getSettingOrDefault('SQL_tempa_tenant', '')
    TO tempa_reader;
