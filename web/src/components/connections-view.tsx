"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { McpConnection, McpConnectionList } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { ConnectionsTable, personLabel } from "./connection-tables";
import { Dialog } from "./dialog";
import { dangerButtonClass, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

/** `mine`: the viewer's own connections (Me). `tenant`: every member's, for platform owners (Settings). */
export type ConnectionScope = "mine" | "tenant";

const CALLS = {
  mine: { key: ["mcp-connections"], list: api.mcpConnections, end: api.disconnectMcpConnection },
  tenant: {
    key: ["tenant-mcp-connections"],
    list: api.tenantMcpConnections,
    end: api.disconnectTenantMcpConnection,
  },
} as const;

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

/**
 * MCP connections (TEMPA-099) with Disconnect, which asks first: the app must sign in again to use Tempa. The
 * viewer's own, or (`scope="tenant"`) every member's with who each acts as. Reads and writes through TanStack
 * Query and the BFF proxy; the server renders the first state.
 */
export function ConnectionsView({
  initial,
  scope = "mine",
}: {
  initial: McpConnectionList;
  scope?: ConnectionScope;
}) {
  const calls = CALLS[scope];
  const queryClient = useQueryClient();
  const { data, error } = useQuery({
    queryKey: calls.key,
    queryFn: () => calls.list(),
    initialData: initial,
  });
  const [ending, setEnding] = useState<McpConnection | null>(null);
  const [status, setStatus] = useState<string | null>(null);

  const disconnect = useMutation({
    mutationFn: (connection: McpConnection) => calls.end(connection.id),
    onSuccess: (_, connection) => {
      setEnding(null);
      setStatus(`${connection.client_name} is disconnected: it signs in again to use Tempa.`);
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: calls.key }),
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
      {error ? (
        <p role="alert" className="mb-3 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {message(error)}
        </p>
      ) : null}

      <ConnectionsTable
        connections={data.connections}
        showPerson={scope === "tenant"}
        busy={disconnect.isPending ? (disconnect.variables?.id ?? null) : null}
        onDisconnect={(c) => {
          disconnect.reset();
          setEnding(c);
        }}
      />

      <Dialog
        open={ending !== null}
        onClose={() => setEnding(null)}
        title={ending ? `Disconnect ${ending.client_name}?` : ""}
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
          {scope === "tenant" && ending
            ? `${ending.client_name} stops working with Tempa at once for ${personLabel(ending)}, in this organisation. To use it again, they connect it again and sign in.`
            : "The app stops working with Tempa at once, in this organisation. To use it again, connect it again and sign in."}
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
