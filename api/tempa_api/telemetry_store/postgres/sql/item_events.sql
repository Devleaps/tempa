-- query: item_events
-- engine: postgres-telemetry
-- Every event of the given sessions since :since, oldest first, with the attributes the work item log shows.
-- Never prompt text or tool parameters.
SELECT
    ts AS at,
    session_id,
    event,
    user_hash,
    work_board,
    node,
    team,
    profile_version,
    coalesce(attributes ->> 'tool_name', '') AS tool,
    coalesce(attributes ->> 'decision', '') AS verdict,
    coalesce(attributes ->> 'source', '') AS origin_source,
    coalesce(attributes ->> 'policy_ids', '') AS policies,
    coalesce(attributes ->> 'step', '') AS step_id,
    coalesce(attributes ->> 'sub_step', '') AS sub_step_id,
    coalesce(attributes ->> 'key', '') AS item_key,
    coalesce(attributes ->> 'url', '') AS item_url,
    coalesce(attributes ->> 'title', '') AS item_title,
    coalesce(attributes ->> 'tracker', '') AS item_tracker,
    coalesce(attributes ->> 'success', '') AS success,
    coalesce(attributes ->> 'duration_ms', '') AS duration_ms,
    coalesce(attributes ->> 'model', '') AS model,
    coalesce(attributes ->> 'cost_usd', '') AS cost_usd,
    coalesce(attributes ->> 'status_code', '') AS status_code
FROM telemetry_logs
WHERE tenant_id = :tenant
  AND session_id = ANY (CAST(:sessions AS text[]))
  AND ts >= :since
  AND EXISTS (SELECT 1 FROM unnest(CAST(:paths AS text[])) AS p (path)
              WHERE node_path = p.path OR starts_with(node_path, p.path || '.'))
ORDER BY ts
LIMIT 5001
