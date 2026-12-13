import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { ConfigPageTop } from "@/components/config-page";
import { NoAccess } from "@/components/no-access";
import { QueryProvider } from "@/components/query-provider";
import { RolloutView } from "@/components/rollout-view";
import { Card, EmptyState, Mono, TableFrame, td, th } from "@/components/ui";
import { KILL_SWITCH_VS_WITHDRAWN, configViewer } from "@/lib/config-pages";
import { canOnTenant } from "@/lib/drafts";
import { formatDateTime } from "@/lib/format";
import { hasPermission, rolesWith } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Rollout and safety" };

/**
 * Rollout and safety: staged rollouts and kill switches (TEMPA-091), which version every node gets, and the
 * withdrawn assets (the kill list), with how the two emergency tools differ.
 */
export default async function RolloutPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!hasPermission(me.roles, "config.read")) {
    return <NoAccess section="Rollout" roles={rolesWith("config.read")} />;
  }
  const [overview, killList, drafts] = await Promise.all([
    load((api) => api.rollout()),
    load((api) => api.killList()),
    load((api) => api.drafts()),
  ]);
  const viewer = configViewer(me.roles, "data" in drafts ? drafts.data.mode : null);
  return (
    <>
      <ConfigPageTop page="rollout" title="Rollout and safety" viewer={viewer} />
      {"error" in overview ? (
        <ApiErrorState error={overview.error} what="the rollout" />
      ) : (
        <QueryProvider>
          <RolloutView
            initial={overview.data}
            roles={me.roles}
            canPublish={canOnTenant(me.roles, "config.publish")}
          />
        </QueryProvider>
      )}

      <Card
        id="withdrawn"
        title="Withdrawn assets"
        description="Assets taken out of every profile at the next sync, whatever the config says"
      >
        <p className="mb-3 text-sm text-fg-muted">{KILL_SWITCH_VS_WITHDRAWN}</p>
        {"error" in killList ? (
          <ApiErrorState error={killList.error} what="the withdrawn assets" />
        ) : killList.data.entries.length ? (
          <TableFrame label="Withdrawn assets">
            <thead>
              <tr>
                <th className={th}>Asset</th>
                <th className={th}>Reason</th>
                <th className={th}>By</th>
                <th className={th}>When</th>
              </tr>
            </thead>
            <tbody>
              {killList.data.entries.map((e) => (
                <tr key={`${e.kind}:${e.name}`}>
                  <td className={td}>
                    <Mono>
                      {e.kind}:{e.name}
                    </Mono>
                  </td>
                  <td className={td}>{e.reason}</td>
                  <td className={`${td} break-all`}>
                    <Mono>{e.by}</Mono>
                  </td>
                  <td className={`${td} whitespace-nowrap text-fg-muted`}>{formatDateTime(e.at)}</td>
                </tr>
              ))}
            </tbody>
          </TableFrame>
        ) : (
          <EmptyState title="Nothing is withdrawn" />
        )}
      </Card>
    </>
  );
}
