"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { createApiClient } from "@/lib/api";
import type { KillSwitchMode, RoleBinding, RolloutOverview } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { formatDateTime } from "@/lib/format";
import { VIA_LABELS, VIA_TONES, depth, switchEffect, switchTarget, switchableNodes } from "@/lib/rollout";
import { Dialog } from "./dialog";
import { NodePicker } from "./node-picker";
import { FormAlert } from "./form-alert";
import {
  Badge,
  Card,
  EmptyState,
  Mono,
  TableFrame,
  buttonClass,
  dangerButtonClass,
  inputClass,
  labelClass,
  secondaryButtonClass,
  td,
  th,
} from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
const KEY = ["config", "rollout"];

type Confirm = { kind: "promote" } | { kind: "abort" } | { kind: "release"; node: string | null };

/**
 * Staged rollouts and kill switches (TEMPA-091): per node which version it gets and why, the staged
 * rollout with Promote and Abort (platform owners), and the kill switches of the tenant and its nodes with
 * Engage and Release (platform owners, node admins in their subtree). Every action asks for confirmation.
 */
export function RolloutView({
  initial,
  roles,
  canPublish,
}: {
  initial: RolloutOverview;
  roles: RoleBinding[];
  canPublish: boolean;
}) {
  const queryClient = useQueryClient();
  const { data } = useQuery({ queryKey: KEY, queryFn: () => api.rollout(), initialData: initial });
  const [confirm, setConfirm] = useState<Confirm | null>(null);
  const [reason, setReason] = useState("");
  const [target, setTarget] = useState("");
  const [mode, setMode] = useState<KillSwitchMode>("last_good");
  const [why, setWhy] = useState("");
  const refresh = () => {
    setConfirm(null);
    void queryClient.invalidateQueries({ queryKey: KEY });
  };
  const promote = useMutation({ mutationFn: () => api.promoteRollout(), onSuccess: refresh });
  const abort = useMutation({
    mutationFn: () => api.abortRollout(reason.trim() || undefined),
    onSuccess: refresh,
  });
  const release = useMutation({
    mutationFn: (node: string | null) => api.releaseKillSwitch(node),
    onSuccess: refresh,
  });
  const tenant = data.nodes.find((n) => n.kind === "tenant");
  const switchable = switchableNodes(data.nodes, roles);
  const engaged = new Set(data.kill_switches.map((s) => s.node ?? ""));
  /** The select's value of a node: "" for the tenant (a switch on the whole tenant has no node). */
  const valueOf = (n: { kind: string; node: string }) => (n.kind === "tenant" ? "" : n.node);
  const choices = switchable.filter((n) => !engaged.has(valueOf(n)));
  const selected = choices.some((n) => valueOf(n) === target)
    ? target
    : choices[0]
      ? valueOf(choices[0])
      : "";
  const engage = useMutation({
    mutationFn: () => api.engageKillSwitch({ node: selected || null, mode, reason: why.trim() }),
    onSuccess: () => {
      setWhy("");
      refresh();
    },
  });

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (why.trim()) engage.mutate();
  };

  return (
    <>
      <Card
        title="Staged rollout"
        description="A draft published to canary nodes first: they and their subtrees get it, everyone else keeps live"
        className="mb-4"
        actions={
          data.rollout && canPublish ? (
            <>
              <button type="button" className={buttonClass} onClick={() => setConfirm({ kind: "promote" })}>
                Promote to every node
              </button>
              <button
                type="button"
                className={secondaryButtonClass}
                onClick={() => setConfirm({ kind: "abort" })}
              >
                Abort
              </button>
            </>
          ) : null
        }
      >
        {data.rollout ? (
          <p className="text-sm">
            Version <Mono>{data.rollout.version?.ref ?? "?"}</Mono> on{" "}
            {data.rollout.nodes.map((n, i) => (
              <span key={n}>
                {i ? ", " : ""}
                <Mono>{n}</Mono>
              </span>
            ))}{" "}
            since {formatDateTime(data.rollout.created_at)} by <Mono>{data.rollout.created_by}</Mono>. Live
            stays <Mono>{data.live?.ref ?? "none"}</Mono> elsewhere.
          </p>
        ) : (
          <EmptyState title="No staged rollout">
            Publish a draft with canary nodes on its page to try it on a few teams first.
          </EmptyState>
        )}
      </Card>

      <Card
        title="Kill switches"
        description="An emergency fallback for the tenant or a node and its subtree, from the next sync; profiles stay signed"
        className="mb-4"
      >
        {data.kill_switches.length ? (
          <ul className="mb-3 flex flex-col gap-2">
            {data.kill_switches.map((s) => (
              <li key={s.id} className="flex flex-wrap items-center gap-2 text-sm">
                <Badge tone={s.mode === "minimal" ? "err" : "warn"}>{s.mode}</Badge>
                <span>
                  {switchTarget(s)} gets {switchEffect(s)}. {s.reason} (<Mono>{s.created_by}</Mono>,{" "}
                  {formatDateTime(s.created_at)})
                </span>
                {switchable.some((n) => valueOf(n) === (s.node ?? "")) ? (
                  <button
                    type="button"
                    className={secondaryButtonClass}
                    onClick={() => setConfirm({ kind: "release", node: s.node })}
                  >
                    Release
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        ) : (
          <p className="mb-3 text-sm text-fg-muted">No kill switch is engaged.</p>
        )}
        {choices.length ? (
          <form onSubmit={submit} className="grid gap-3 sm:grid-cols-[1fr_1fr_2fr_auto] sm:items-end">
            <div>
              <label htmlFor="kill-switch-node" className={labelClass}>
                Where
              </label>
              <NodePicker
                id="kill-switch-node"
                nodes={choices.map((n) => ({
                  id: n.node,
                  name: n.kind === "tenant" ? `${n.name} (the whole tenant)` : n.name,
                  kind: n.kind,
                  path: n.path,
                }))}
                value={choices.find((n) => valueOf(n) === selected)?.node ?? ""}
                onChange={(id) => {
                  const chosen = choices.find((n) => n.node === id);
                  if (chosen) setTarget(valueOf(chosen));
                }}
              />
            </div>
            <label>
              <span className={labelClass}>Fall back to</span>
              <select
                className={inputClass}
                value={mode}
                onChange={(e) => setMode(e.target.value as KillSwitchMode)}
              >
                <option value="last_good" disabled={!data.last_good}>
                  Last good version{data.last_good ? ` (${data.last_good.ref})` : " (none yet)"}
                </option>
                <option value="minimal">Minimal profile</option>
              </select>
            </label>
            <label>
              <span className={labelClass}>Reason (audited)</span>
              <input className={inputClass} value={why} onChange={(e) => setWhy(e.target.value)} required />
            </label>
            <button
              type="submit"
              className={dangerButtonClass}
              disabled={engage.isPending || !why.trim() || (mode === "last_good" && !data.last_good)}
            >
              Engage
            </button>
          </form>
        ) : null}
        <FormAlert error={engage.error ?? release.error} />
      </Card>

      <Card title="Per node" description="Which version every node gets at its next sync, and why">
        <TableFrame label="Versions per node">
          <thead>
            <tr>
              <th className={th}>Node</th>
              <th className={th}>Gets</th>
              <th className={th}>Version</th>
            </tr>
          </thead>
          <tbody>
            {data.nodes.map((n) => (
              <tr key={n.node}>
                <td className={td}>
                  <span style={{ paddingLeft: `${depth(n)}rem` }}>{n.name}</span>{" "}
                  <span className="text-xs text-fg-subtle">{n.node}</span>
                </td>
                <td className={td}>
                  <Badge tone={VIA_TONES[n.via]}>{VIA_LABELS[n.via]}</Badge>
                </td>
                <td className={`${td} break-all`}>
                  <Mono>{n.version}</Mono>
                </td>
              </tr>
            ))}
          </tbody>
        </TableFrame>
        {tenant ? null : <p className="mt-2 text-sm text-fg-muted">Nothing is live yet.</p>}
      </Card>

      <Dialog
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        title={
          confirm?.kind === "promote"
            ? "Promote to every node?"
            : confirm?.kind === "abort"
              ? "Abort the staged rollout?"
              : "Release this kill switch?"
        }
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setConfirm(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={confirm?.kind === "promote" ? buttonClass : dangerButtonClass}
              disabled={promote.isPending || abort.isPending || release.isPending}
              onClick={() => {
                if (confirm?.kind === "promote") promote.mutate();
                else if (confirm?.kind === "abort") abort.mutate();
                else if (confirm?.kind === "release") release.mutate(confirm.node);
              }}
            >
              {confirm?.kind === "promote" ? "Promote" : confirm?.kind === "abort" ? "Abort" : "Release"}
            </button>
          </>
        }
      >
        {confirm?.kind === "promote" ? (
          <p>Every developer gets the staged version at their next sync; it becomes the live version.</p>
        ) : confirm?.kind === "abort" ? (
          <label className="block">
            <span className={labelClass}>Why (optional, audited)</span>
            <input className={inputClass} value={reason} onChange={(e) => setReason(e.target.value)} />
            <span className="mt-1 block text-xs text-fg-muted">
              The canary nodes get the live version again at their next sync.
            </span>
          </label>
        ) : (
          <p>Its developers get what the config says again at their next sync.</p>
        )}
        <FormAlert error={promote.error ?? abort.error ?? release.error} />
      </Dialog>
    </>
  );
}
