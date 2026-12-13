import type { ReactNode } from "react";
import type { PublishApprovals, SettingSource, TenantSettings } from "@/lib/api-types";
import { Badge, Mono, TableFrame, td } from "./ui";

/**
 * The tenant's platform settings, read-only (TEMPA-052), each with where its value comes from: the tenant, the
 * environment (home tenant) or the default. Changed with the update_tenant_settings MCP tool or
 * PATCH /v1/tenant/settings, and on the pages that have a form for one (the config source and the publishing
 * settings on Config, Source and publishing, TEMPA-272; the login policy). Split by the page they belong to:
 * signing in, limits and features.
 */
function SettingRow({
  label,
  source,
  children,
}: {
  label: string;
  source: SettingSource;
  children: ReactNode;
}) {
  return (
    <tr>
      <th scope="row" className={`${td} whitespace-nowrap text-left font-normal text-fg-muted`}>
        {label}
      </th>
      <td className={`${td} break-all`}>{children}</td>
      <td className={`${td} text-right`}>
        <Badge tone={source === "tenant" ? "ok" : "neutral"}>{source}</Badge>
      </td>
    </tr>
  );
}

function none(text = "none"): ReactNode {
  return <span className="text-xs text-fg-subtle">{text}</span>;
}

/** The approvals policy (TEMPA-088) in a line: "1 per draft; team: 2". */
export function approvalsText(policy: PublishApprovals): string {
  const kinds = Object.entries(policy.by_kind).map(([kind, n]) => `${kind}: ${n}`);
  return [`${policy.required} per draft`, ...kinds].join("; ");
}

/** Who may administer and sign in: the bootstrap admins and the Entra directories. */
export function SignInSettingsTable({ settings }: { settings: TenantSettings }) {
  const { platform: p, sources: s } = settings;
  return (
    <TableFrame label="Sign-in settings">
      <tbody>
        <SettingRow label="Bootstrap admins" source={s.bootstrap_admins}>
          {p.bootstrap_admins.length ? <Mono>{p.bootstrap_admins.join(", ")}</Mono> : none()}
        </SettingRow>
        <SettingRow label="Entra directories" source={s.entra_tenant_ids}>
          {p.entra_tenant_ids.length ? <Mono>{p.entra_tenant_ids.join(", ")}</Mono> : none()}
        </SettingRow>
      </tbody>
    </TableFrame>
  );
}

/** Features and limits set for the tenant: feature flags, rate limits, the oldest CLI it supports. */
export function LimitSettingsTable({ settings }: { settings: TenantSettings }) {
  const { platform: p, sources: s } = settings;
  const flags = Object.entries(p.feature_flags);
  // An api from before TEMPA-056 sends no limits.
  const limits = Object.entries(p.limits ?? {});
  return (
    <TableFrame label="Features and limits">
      <tbody>
        <SettingRow label="Feature flags" source={s.feature_flags}>
          {flags.length ? (
            <Mono>{flags.map(([f, on]) => `${f}: ${on ? "on" : "off"}`).join(", ")}</Mono>
          ) : (
            none()
          )}
        </SettingRow>
        <SettingRow label="Rate limit overrides" source={s.limits ?? "default"}>
          {limits.length ? (
            <Mono>{limits.map(([key, n]) => `${key}: ${n}`).join(", ")}</Mono>
          ) : (
            none("none, the installation's defaults")
          )}
        </SettingRow>
        <SettingRow label="Oldest supported CLI" source={s.min_cli_version ?? "default"}>
          {p.min_cli_version ? <Mono>{p.min_cli_version}</Mono> : none("every version")}
        </SettingRow>
      </tbody>
    </TableFrame>
  );
}
