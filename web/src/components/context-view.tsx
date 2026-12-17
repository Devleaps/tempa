import Link from "next/link";
import type { ContextEndpoint, ContextNode, McpContext, TenantSignInCounts } from "@/lib/api-types";
import {
  AUTH_LABEL,
  CONTEXT_DRAFTS_HREF,
  noneReason,
  nodesWith,
  signInsLabel,
  signInsOf,
  toolsLabel,
} from "@/lib/context";
import { MY_SERVERS_HREF, TEAMS_HREF } from "@/lib/nav";
import { AssetIcon } from "./asset-tables";
import { Badge, Card, EmptyState, Mono, TableFrame, td, th } from "./ui";

const link = "text-fg underline underline-offset-2 hover:text-accent";

function NodeLink({ node }: { node: Pick<ContextNode, "node" | "name"> }) {
  return (
    <Link href={`${TEAMS_HREF}/${encodeURIComponent(node.node)}`} className={link}>
      {node.name}
    </Link>
  );
}

function EndpointRow({
  endpoint,
  nodes,
  counts,
}: {
  endpoint: ContextEndpoint;
  nodes: readonly ContextNode[];
  counts: TenantSignInCounts | null;
}) {
  const reached = nodesWith(endpoint.name, nodes);
  const signIns = signInsOf(counts, endpoint);
  return (
    <tr>
      <td className={`${td} break-all`}>
        <span className="flex flex-wrap items-center gap-1.5">
          <AssetIcon kind="mcp" />
          <Mono className="text-sm font-medium">{endpoint.name}</Mono>
          {endpoint.pack ? <Badge>pack {endpoint.pack}</Badge> : null}
          {endpoint.withdrawn ? <Badge tone="err">withdrawn</Badge> : null}
        </span>
        {endpoint.description ? <p className="text-xs text-fg-muted">{endpoint.description}</p> : null}
        <p className="text-xs text-fg-subtle">
          <Mono>{endpoint.url}</Mono> · <Mono>{endpoint.source}</Mono>
        </p>
      </td>
      <td className={td}>{AUTH_LABEL[endpoint.auth]}</td>
      <td className={`${td} text-sm`}>{toolsLabel(endpoint.tools)}</td>
      <td className={td}>
        {reached.length ? (
          <span className="text-sm">
            {reached.map((node, i) => (
              <span key={node.node}>
                {i ? ", " : null}
                <NodeLink node={node} />
              </span>
            ))}
          </span>
        ) : (
          <span className="text-sm text-fg-muted">none in your part of the tree</span>
        )}
      </td>
      {counts ? (
        <td className={`${td} text-sm`}>
          {signIns ? signInsLabel(signIns) : <span className="text-fg-muted">no sign-in needed</span>}
        </td>
      ) : null}
    </tr>
  );
}

/** The live config's MCP endpoints, with the nodes in view that get each and, for owners, sign-in counts. */
export function EndpointTable({
  endpoints,
  nodes,
  counts,
}: {
  endpoints: readonly ContextEndpoint[];
  nodes: readonly ContextNode[];
  counts: TenantSignInCounts | null;
}) {
  if (!endpoints.length) {
    return (
      <EmptyState title="No MCP endpoints in the live config">
        Coding agents reach no company context through Tempa yet. Add an endpoint (such as the second brain)
        in a{" "}
        <Link href={CONTEXT_DRAFTS_HREF} className={link}>
          config draft
        </Link>
        .
      </EmptyState>
    );
  }
  return (
    <TableFrame label="MCP endpoints">
      <thead>
        <tr>
          <th className={th}>Endpoint</th>
          <th className={th}>How it signs in</th>
          <th className={th}>Tools</th>
          <th className={th}>Teams and repos</th>
          {counts ? <th className={th}>Signed in</th> : null}
        </tr>
      </thead>
      <tbody>
        {endpoints.map((endpoint) => (
          <EndpointRow key={endpoint.name} endpoint={endpoint} nodes={nodes} counts={counts} />
        ))}
      </tbody>
    </TableFrame>
  );
}

/** Per node in view: the endpoints and tools its developers get, and the level that set each. */
export function NodeTable({ nodes }: { nodes: readonly ContextNode[] }) {
  if (!nodes.length) {
    return (
      <EmptyState title="No part of the tree in your scope">
        The nodes where you may read the config show here.
      </EmptyState>
    );
  }
  return (
    <TableFrame label="MCP endpoints per node">
      <thead>
        <tr>
          <th className={th}>Node</th>
          <th className={th}>Repos</th>
          <th className={th}>Endpoints and tools</th>
        </tr>
      </thead>
      <tbody>
        {nodes.map((node) => (
          <tr key={node.node}>
            <td className={td}>
              <NodeLink node={node} /> <span className="text-xs text-fg-subtle">{node.kind}</span>
              <p className="text-xs text-fg-subtle">
                <Mono>{node.path}</Mono>
              </p>
            </td>
            <td className={`${td} break-all text-xs`}>
              {node.repos.length ? (
                node.repos.map((repo) => (
                  <Mono key={repo} className="block">
                    {repo}
                  </Mono>
                ))
              ) : (
                <span className="text-fg-muted">none</span>
              )}
            </td>
            <td className={td}>
              {node.endpoints.length ? (
                <ul className="flex flex-col gap-1 text-sm">
                  {node.endpoints.map((e) => (
                    <li key={e.name}>
                      <Mono>{e.name}</Mono>: {toolsLabel(e.tools)}
                      <span className="block text-xs text-fg-subtle">
                        set on <Mono>{e.from}</Mono>
                      </span>
                    </li>
                  ))}
                </ul>
              ) : (
                <span className="text-sm text-fg-muted">{noneReason(node)}</span>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </TableFrame>
  );
}

/**
 * The Context page's body (gap audit 5.4, step 8). `counts` is the sign-in counts for platform owners of the
 * whole tenant, null for anyone else: the API decides both, the page only shows what it got.
 */
export function ContextView({ data, counts }: { data: McpContext; counts: TenantSignInCounts | null }) {
  if (data.version === null) {
    return (
      <EmptyState title="No config is live yet">
        The MCP endpoints and who gets them show here once a config version is published.
      </EmptyState>
    );
  }
  return (
    <>
      <Card
        title="Endpoints"
        description="Every MCP endpoint in the live config, who gets it, and how it signs in."
        className="mb-4"
        actions={<Mono>{data.version.slice(0, 12)}</Mono>}
      >
        <EndpointTable endpoints={data.endpoints} nodes={data.nodes} counts={counts} />
        {counts ? (
          <p className="mt-3 text-xs text-fg-muted">
            Sign-ins are counted, never named. Each person manages their own under{" "}
            <Link href={MY_SERVERS_HREF} className={link}>
              Me, MCP servers
            </Link>
            .
          </p>
        ) : null}
      </Card>
      <Card
        title="Per team and repo"
        description="What a developer working on each node gets, as their profile carries it."
        className="mb-4"
      >
        <NodeTable nodes={data.nodes} />
        {data.strict_repos ? (
          <p className="mt-3 text-xs text-fg-muted">
            Strict mode is on: a repo that no node registered gets no MCP endpoint.
          </p>
        ) : null}
      </Card>
    </>
  );
}
