"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { McpSignIn, McpSignInList, McpSignInStatus } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { formatDateTime } from "@/lib/format";
import { STATUS_LABEL, actionsFor, safeAuthorizeUrl, serverName } from "@/lib/mcp-servers";
import { Dialog } from "./dialog";
import {
  Badge,
  EmptyState,
  Mono,
  TableFrame,
  buttonClass,
  cn,
  dangerButtonClass,
  secondaryButtonClass,
  td,
  th,
} from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
const KEY = ["mcp-sign-ins"];
const small = "h-8 px-3 text-xs";
const TONE: Record<McpSignInStatus, "ok" | "warn" | "neutral"> = {
  connected: "ok",
  needs_reconnect: "warn",
  not_connected: "neutral",
};

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return err instanceof Error ? err.message : "Something went wrong. Try again.";
}

/** Starts the sign-in: this browser gets the binding cookie, then goes to the server's own sign-in page. */
async function connect(endpoint: string): Promise<void> {
  const response = await fetch("/api/me/servers/connect", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ endpoint }),
  });
  const body = (await response.json().catch(() => ({}))) as { authorize_url?: unknown; detail?: unknown };
  const url = safeAuthorizeUrl(body.authorize_url);
  if (!response.ok || !url) {
    throw new Error(
      typeof body.detail === "string" ? body.detail : "The sign-in could not start. Try again.",
    );
  }
  window.location.assign(url);
}

/** The per-user MCP servers with their status; the actions come in as callbacks. */
export function McpServersTable({
  items,
  highlight,
  busy,
  onConnect,
  onDisconnect,
}: {
  items: McpSignIn[];
  highlight: string | null;
  busy: boolean;
  onConnect: (item: McpSignIn) => void;
  onDisconnect: (item: McpSignIn) => void;
}) {
  if (!items.length) {
    return (
      <EmptyState title="Nothing to sign in to">
        Your profile has no MCP server you sign in to yourself. When your organisation adds one (such as the
        second brain), it shows up here to connect.
      </EmptyState>
    );
  }
  return (
    <TableFrame label="MCP servers">
      <thead>
        <tr>
          <th className={th}>Server</th>
          <th className={th}>Status</th>
          <th className={th}>Connected</th>
          <th className={th}>Last used</th>
          <th className={th}>
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {items.map((item) => {
          const actions = actionsFor(item);
          return (
            <tr key={item.endpoint} className={cn(item.endpoint === highlight && "bg-accent/5")}>
              <td className={`${td} break-all`}>
                <p className="text-sm font-medium text-fg">{item.description ?? item.endpoint}</p>
                <p className="text-xs text-fg-muted">
                  <Mono>{item.endpoint}</Mono>
                  {item.origin ? <> at {item.origin}</> : null}
                  {item.in_profile ? null : " · no longer in your profile"}
                </p>
              </td>
              <td className={td}>
                <Badge tone={TONE[item.status]}>{STATUS_LABEL[item.status]}</Badge>
              </td>
              <td className={td}>{item.connected_at ? formatDateTime(item.connected_at) : "never"}</td>
              <td className={td}>{item.last_used_at ? formatDateTime(item.last_used_at) : "never"}</td>
              <td className={`${td} whitespace-nowrap text-right`}>
                {actions.connect ? (
                  <button
                    type="button"
                    className={cn(actions.connect === "Connect" ? buttonClass : secondaryButtonClass, small)}
                    disabled={busy}
                    onClick={() => onConnect(item)}
                    aria-label={`${actions.connect} ${serverName(item)}`}
                  >
                    {actions.connect}
                  </button>
                ) : null}
                {actions.disconnect ? (
                  <button
                    type="button"
                    className={cn(dangerButtonClass, small, "ml-2")}
                    disabled={busy}
                    onClick={() => onDisconnect(item)}
                    aria-label={`Disconnect ${serverName(item)}`}
                  >
                    Disconnect
                  </button>
                ) : null}
              </td>
            </tr>
          );
        })}
      </tbody>
    </TableFrame>
  );
}

/**
 * Me, MCP servers (TEMPA-283): the per-user MCP servers of the viewer's profile with Connect, Reconnect and
 * Disconnect (asked first). `highlight` is the server a link pointed at (`?connect=`), `connected` the one that
 * just came back from its sign-in (`?connected=`).
 */
export function McpServersView({
  initial,
  highlight,
  connected,
}: {
  initial: McpSignInList;
  highlight?: string | null;
  connected?: string | null;
}) {
  const queryClient = useQueryClient();
  const { data, error } = useQuery({ queryKey: KEY, queryFn: () => api.mySignIns(), initialData: initial });
  const [ending, setEnding] = useState<McpSignIn | null>(null);
  const [status, setStatus] = useState<string | null>(
    connected ? `${connected} is connected: your coding agent now sees what you may see there.` : null,
  );

  const start = useMutation({ mutationFn: (item: McpSignIn) => connect(item.endpoint) });
  const disconnect = useMutation({
    mutationFn: (item: McpSignIn) => api.disconnectSignIn(item.endpoint),
    onSuccess: (_, item) => {
      setEnding(null);
      setStatus(
        `${serverName(item)} is disconnected: your coding agent cannot reach it until you connect again.`,
      );
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });

  return (
    <>
      <p role="status" aria-live="polite" className="sr-only">
        {status}
      </p>
      {status ? (
        <p className="mb-3 rounded-md border border-ok/40 px-3 py-2 text-sm text-fg" aria-hidden>
          {status}
        </p>
      ) : null}
      {error || start.error ? (
        <p role="alert" className="mb-3 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {message(error ?? start.error)}
        </p>
      ) : null}

      <McpServersTable
        items={data.connections}
        highlight={highlight ?? null}
        busy={start.isPending || disconnect.isPending}
        onConnect={(item) => start.mutate(item)}
        onDisconnect={(item) => {
          disconnect.reset();
          setEnding(item);
        }}
      />

      <Dialog
        open={ending !== null}
        onClose={() => setEnding(null)}
        title={ending ? `Disconnect ${serverName(ending)}?` : ""}
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setEnding(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={dangerButtonClass}
              disabled={disconnect.isPending}
              onClick={() => ending && disconnect.mutate(ending)}
            >
              Disconnect
            </button>
          </>
        }
      >
        <p>
          Tempa forgets your sign-in and asks the server to revoke it. Your coding agent cannot reach this
          server until you connect again.
        </p>
        {disconnect.error ? (
          <p role="alert" className="mt-3 text-sm text-err">
            {message(disconnect.error)}
          </p>
        ) : null}
      </Dialog>
    </>
  );
}
