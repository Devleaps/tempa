/** MCP connections (TEMPA-099): presentational tables, the action comes in as a callback. */
import type { McpClientInfo, McpConnection } from "@/lib/api-types";
import { formatDateTime } from "@/lib/format";
import { Badge, EmptyState, Mono, TableFrame, dangerButtonClass, td, th } from "./ui";

const smallDanger = `${dangerButtonClass} h-8 px-3 text-xs`;

const PROVIDERS: Record<string, string> = {
  entra: "Microsoft",
  google: "Google",
  github: "GitHub",
  oidc: "Single sign-on (OIDC)",
  email: "E-mail link",
};

/** The login a connection was made with, in words. */
export function providerLabel(provider: string): string {
  return PROVIDERS[provider] ?? provider;
}

/** Who a connection acts as, for the tenant-wide list. */
export function personLabel(connection: McpConnection): string {
  const person = connection.person;
  if (!person) return "a removed member";
  return person.name ? `${person.name} (${person.email})` : person.email;
}

/** Connections, each with Disconnect: the viewer's own, or (`showPerson`) every member's with who it acts as. */
export function ConnectionsTable({
  connections,
  busy,
  onDisconnect,
  showPerson = false,
}: {
  connections: McpConnection[];
  /** The id of the connection being disconnected. */
  busy: string | null;
  onDisconnect: (connection: McpConnection) => void;
  showPerson?: boolean;
}) {
  if (!connections.length) {
    return showPerson ? (
      <EmptyState title="No connected apps">
        Nobody in this organisation has connected an app to Tempa yet. When someone adds Tempa to Claude Code,
        claude.ai, Codex, Gemini CLI or Copilot and signs in, the connection shows up here.
      </EmptyState>
    ) : (
      <EmptyState title="No connected apps">
        Add Tempa to Claude Code, claude.ai, Codex, Gemini CLI or Copilot with its MCP URL and sign in; the
        connection shows up here, and you can end it here.
      </EmptyState>
    );
  }
  return (
    <TableFrame label="Connected apps">
      <thead>
        <tr>
          {showPerson ? <th className={th}>Person</th> : null}
          <th className={th}>App</th>
          <th className={th}>Signed in with</th>
          <th className={th}>Connected</th>
          <th className={th}>Last used</th>
          <th className={th}>Ends</th>
          <th className={th}>
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {connections.map((c) => (
          <tr key={c.id}>
            {showPerson ? <td className={`${td} break-all`}>{personLabel(c)}</td> : null}
            <td className={`${td} break-all`}>
              <p className="text-sm font-medium text-fg">{c.client_name}</p>
              <p className="text-xs text-fg-muted">
                returns to <Mono>{c.redirect_host}</Mono>
              </p>
              {c.scopes.includes("offline_access") ? null : (
                <Badge tone="neutral" title="Without offline_access the connection ends with its first token">
                  one hour
                </Badge>
              )}
            </td>
            <td className={td}>{providerLabel(c.provider)}</td>
            <td className={td}>{formatDateTime(c.connected_at)}</td>
            <td className={td}>{c.last_used_at ? formatDateTime(c.last_used_at) : "never"}</td>
            <td className={td}>{formatDateTime(c.ends_at)}</td>
            <td className={`${td} text-right`}>
              <button
                type="button"
                className={smallDanger}
                disabled={busy === c.id}
                onClick={() => onDisconnect(c)}
                aria-label={
                  showPerson
                    ? `Disconnect ${c.client_name} of ${personLabel(c)}`
                    : `Disconnect ${c.client_name}`
                }
              >
                Disconnect
              </button>
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

/** The operators' list of registered MCP clients: no people, only counts. */
export function McpClientsTable({ clients }: { clients: McpClientInfo[] }) {
  if (!clients.length) {
    return (
      <EmptyState title="No registered clients">
        An MCP client registers itself the first time someone connects it to this installation.
      </EmptyState>
    );
  }
  return (
    <TableFrame label="Registered MCP clients">
      <thead>
        <tr>
          <th className={th}>Client</th>
          <th className={th}>Redirect URIs</th>
          <th className={th}>Registered</th>
          <th className={th}>Last used</th>
          <th className={`${th} text-right`}>Connections</th>
        </tr>
      </thead>
      <tbody>
        {clients.map((c) => (
          <tr key={c.client_id}>
            <td className={`${td} break-all`}>
              <p className="text-sm font-medium text-fg">{c.client_name}</p>
              <Mono className="text-xs text-fg-muted">{c.client_id}</Mono>
              {c.software_id ? (
                <p className="text-xs text-fg-muted">
                  {c.software_id}
                  {c.software_version ? ` ${c.software_version}` : ""}
                </p>
              ) : null}
            </td>
            <td className={`${td} break-all`}>
              <ul className="flex flex-col gap-0.5">
                {c.redirect_uris.map((uri) => (
                  <li key={uri}>
                    <Mono className="text-xs">{uri}</Mono>
                  </li>
                ))}
              </ul>
            </td>
            <td className={td}>{formatDateTime(c.created_at)}</td>
            <td className={td}>{c.last_used_at ? formatDateTime(c.last_used_at) : "never"}</td>
            <td className={`${td} text-right`}>{c.active_connections}</td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}
