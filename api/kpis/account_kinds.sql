-- kpi: account_kinds
-- engine: postgres
-- title: Claude account kinds
-- Enrolled devices (not revoked, heartbeat within the stale window) per team and per kind of Claude account
-- their last session used (TEMPA-132), and how many of them attested that model training is off. Counts
-- only: never which account, developer or device. A device whose CLI does not report a kind is 'unreported'.
-- A device with several logins counts once, by its last seen one: tempa-api passes those (services/devices.py).
-- Parameters: :tenant, :paths (text[] of ltree paths in scope), :since (stale cut-off), :devices (uuid[])
SELECT
    n.key AS team,
    coalesce(d.account_kind, 'unreported') AS account_kind,
    count(*) AS devices,
    count(*) FILTER (WHERE d.training_attested_at IS NOT NULL) AS attested
FROM devices d
JOIN users u ON u.id = d.user_id
JOIN nodes n ON n.id = u.default_node_id
WHERE u.tenant_id = :tenant
  AND n.path <@ ANY (CAST(:paths AS ltree[]))
  AND d.id = ANY (CAST(:devices AS uuid[]))
  AND d.revoked_at IS NULL
  AND d.last_seen_at >= :since
GROUP BY n.key, coalesce(d.account_kind, 'unreported')
ORDER BY n.key, account_kind
