import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { NoAccess } from "@/components/no-access";
import { Badge, Card, EmptyState, Mono, PageHeader, TableFrame, labelClass, td, th } from "@/components/ui";
import { COLLECTED_HREF } from "@/lib/collected";
import { plural } from "@/lib/format";
import { evidenceReader } from "@/lib/nav";
import { rolesWith } from "@/lib/permissions";
import {
  type NodePrivacy,
  type TenantPrivacy,
  accountPolicyLabel,
  depth,
  kept,
  purgeLabel,
  retentionLabel,
  summary,
} from "@/lib/privacy";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Privacy" };

/** Who may read it (TEMPA-292): the evidence report's readers, bound on the tenant node itself. */
const PRIVACY_READERS = `${rolesWith("evidence.read")} of the whole tenant`;

const KEPT_TONE = { kept: "warn", dropped: "ok", off: "neutral" } as const;

/** The tree's depth as an indent (static classes, so Tailwind sees them). */
const INDENT = ["", "pl-4", "pl-8", "pl-12", "pl-16"] as const;

function Kept({ node, what }: { node: NodePrivacy; what: "prompts" | "tool_details" }) {
  const state = kept(node, what);
  return <Badge tone={KEPT_TONE[state]}>{state}</Badge>;
}

function Names({ label, nodes, none }: { label: string; nodes: string[]; none: string }) {
  return (
    <div>
      <dt className={labelClass}>{label}</dt>
      <dd className="text-sm">
        {nodes.length ? (
          nodes.map((n) => (
            <Mono key={n} className="mr-2 inline-block">
              {n}
            </Mono>
          ))
        ) : (
          <span className="text-fg-muted">{none}</span>
        )}
      </dd>
    </div>
  );
}

function Nodes({ nodes }: { nodes: NodePrivacy[] }) {
  return (
    <TableFrame label="Telemetry per node">
      <thead>
        <tr>
          <th className={th}>Node</th>
          <th className={th}>Telemetry</th>
          <th className={th}>Prompt text</th>
          <th className={th}>Tool details</th>
          <th className={th}>Work board</th>
          <th className={th}>Claude accounts</th>
        </tr>
      </thead>
      <tbody>
        {nodes.map((n) => (
          <tr key={n.node}>
            <td className={td}>
              <span className={`inline-block ${INDENT[Math.min(depth(n), INDENT.length - 1)]}`}>
                <Mono>{n.node}</Mono> <span className="text-xs text-fg-subtle">{n.kind}</span>
              </span>
            </td>
            <td className={td}>{n.telemetry ? <Badge tone="ok">on</Badge> : <Badge>off</Badge>}</td>
            <td className={td}>
              <Kept node={n} what="prompts" />
            </td>
            <td className={td}>
              <Kept node={n} what="tool_details" />
            </td>
            <td className={td}>
              {n.work_board === "named" ? (
                <>
                  <Badge tone="warn">names people</Badge>
                  {n.approved_ref ? (
                    <span className="mt-1 block break-all text-xs text-fg-muted">on {n.approved_ref}</span>
                  ) : null}
                </>
              ) : (
                <span className="text-fg-muted">team only</span>
              )}
            </td>
            <td className={`${td} text-xs text-fg-muted`}>{accountPolicyLabel(n.account_policy)}</td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

function Privacy({ data }: { data: TenantPrivacy }) {
  const s = summary(data.nodes);
  return (
    <>
      <Card title="What is kept" className="mb-4">
        <dl className="grid gap-3 sm:grid-cols-2">
          <Names label="Prompt text kept" nodes={s.prompts} none="nowhere" />
          <Names label="Tool details kept" nodes={s.tools} none="nowhere" />
          <Names label="Work board names people" nodes={s.named} none="nowhere" />
          <Names label="Telemetry off" nodes={s.off} none="nowhere" />
        </dl>
        <p className="mt-4 border-t border-line pt-3 text-xs text-fg-muted">
          Prompt text and tool details are dropped on arrival unless the repository&apos;s node switches them
          on. E-mail addresses, account ids and computer names are always replaced by a code. Every field is
          on the public page{" "}
          <Link href={COLLECTED_HREF} className="text-fg underline underline-offset-2">
            What Tempa collects
          </Link>
          .
        </p>
      </Card>
      <Card title="How long" className="mb-4">
        <p className="text-sm">{retentionLabel(data.retention)}</p>
        <p className="mt-2 text-sm text-fg-muted">{purgeLabel(data.purge)}</p>
      </Card>
      {data.decision_trail ? (
        <Card title="Decision trail" className="mb-4">
          {data.decision_trail.included ? (
            <>
              <Names
                label="Whole sessions are kept on"
                nodes={data.nodes.filter((n) => n.decision_trail).map((n) => n.node)}
                none="no node"
              />
              <p className="mt-3 text-sm text-fg-muted">
                Every session with a coding agent, from the first prompt to the last answer, with its tool
                calls, their output and its subagents: also a session that never creates a pull request.
                Secrets are redacted on the computer and again on arrival. The commits a session made are
                linked to it, by their ids. A session with a commit or a pull request is kept{" "}
                {data.decision_trail.retention_days} days after the last capture, any other session{" "}
                {data.decision_trail.unlinked_retention_days} days. Only auditors and platform owners read it,
                every read logged. Kept now: {plural(data.decision_trail.sessions, "session")} and{" "}
                {plural(data.decision_trail.trails, "pull request")}.
              </p>
            </>
          ) : (
            <p className="text-sm text-fg-muted">
              Not kept: the decision trail is part of the {data.decision_trail.needs_plan ?? "Enterprise"}{" "}
              plan.
            </p>
          )}
        </Card>
      ) : null}
      <Card
        title="Per node"
        className="mb-4"
        actions={data.live_version ? <Mono>{data.live_version.slice(0, 12)}</Mono> : undefined}
      >
        {data.nodes.length ? (
          <Nodes nodes={data.nodes} />
        ) : (
          <EmptyState title="No config is live yet">
            Each node&apos;s switches show here once a config version is published.
          </EmptyState>
        )}
      </Card>
    </>
  );
}

export default async function PrivacyPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!evidenceReader(me.roles)) {
    return <NoAccess section="The Privacy page" roles={PRIVACY_READERS} />;
  }
  const result = await load((api) => api.privacy());
  return (
    <>
      <PageHeader
        eyebrow="Evidence"
        title="Privacy"
        description="What your organisation's telemetry keeps, per node, and for how long. For a works council or a data protection officer; it names no one."
      />
      {"error" in result ? (
        <ApiErrorState error={result.error} what="the Privacy page" />
      ) : (
        <Privacy data={result.data} />
      )}
    </>
  );
}
