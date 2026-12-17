# MCP endpoints

How company context (for example the company's documentation) reaches developers through Tempa, how an
endpoint is registered behind an MCP gateway such as Orq's, and how to add the next one. Story: TEMPA-026;
the proxy itself is TEMPA-020.

## How MCP context reaches a developer

```text
Claude Code ──stdio──▶ tempa mcp ──streamable HTTP + auth header──▶ MCP gateway (optional) ──▶ upstream MCP server
  (one "tempa" server        (local proxy, reads the                (for example one Orq          (a wiki such as
   in the plugin's .mcp.json) repo's signed profile)                 gateway = one virtual MCP)    Outline, others)
```

1. **Config repo.** Each endpoint is a file `mcp/<name>.yaml` in the tenant's config repo, and nodes switch
   it on with `settings.mcp`:

   ```yaml
   # mcp/company-docs.yaml
   name: company-docs # must equal the file name
   description: The company's documentation, read-only through the MCP gateway
   url: https://my.orq.ai/v3/mcp/acme-company-docs # the gateway's public_url
   auth: tempa-device # tempa-device (default), per-user (each person signs in, TEMPA-283) or none
   tools: [list_documents, list_collections, fetch] # allowlist; leave out to expose every tool
   ```

   ```yaml
   # tenant.yaml (or any node.yaml)
   settings:
     mcp: { mode: extendable, add: [company-docs] }
   ```

   **An endpoint's URL can be set per environment**, for when several environments read the same config
   repo: the tenant setting `mcp_urls` ([config.md](config.md#tenant-settings)) replaces the `url` of an
   endpoint by name in every profile, MCP session and admin view. The home tenant falls back to
   `TEMPA_MCP_URLS` on tempa-api, for example:

   | Environment | `TEMPA_MCP_URLS` |
   |-------------|------------------|
   | prd | `{"company-docs": "https://docs.example.com/mcp"}` |
   | dev | `{"company-docs": "https://docs.dev.example.com/mcp"}` |

   The upstream key goes in `TEMPA_MCP_CREDENTIALS` (`{"company-docs": {"Authorization": "Bearer <key>"}}`).
   Without either setting the `url` from `mcp/company-docs.yaml` is used.

   The validator (TEMPA-006) checks the file against the schema, that `name` matches the file name and that
   every name in `settings.mcp` exists.

2. **Profile.** The resolver (TEMPA-008) puts the endpoints that apply to the current repo's node into the
   signed profile as `mcp[]` entries (`name`, `url`, `auth`, `tools`, `why`). MCP endpoints combine as a
   union down the tree unless a level locks the list. The profile carries no secrets.

3. **`tempa mcp` proxy** (TEMPA-020). The Claude Code plugin ships one static MCP server, `tempa`, that runs
   `tempa mcp` over stdio, so no endpoint URL or token is ever in a plain `.mcp.json`. On start the proxy
   loads the profile of the repo it runs in (normalised git remote, falling back to the developer's default
   team), connects to each profile endpoint over **streamable HTTP**, adds the auth header (below), and
   forwards tools, resources and prompts. Tools that are not in the endpoint's `tools` allowlist are not
   exposed. Because the profile is per repo, context for one client never shows up in another client's
   repo. The other harnesses' plugins start the same proxy with their own `--harness` and find the repo their
   own way; Antigravity, which names no workspace for MCP servers, through its MCP roots or the workspace
   Tempa's hook saw last ([mcp-proxy.md](mcp-proxy.md#antigravity)).

4. **PreToolUse policy.** The policy hook denies every `mcp__*` tool call that is not in the profile's
   allowlist. That covers MCP servers a developer adds by hand (`claude mcp add ...`): they still connect,
   but their tools are refused and the denial is logged as telemetry. In locked mode (phase 3) Claude Code
   managed settings (`allowedMcpServers`) enforce the same list.

## An example upstream: an Outline wiki

Outline has an MCP server built in, at `https://<your wiki>/mcp`:

- It speaks streamable HTTP only and accepts OAuth or an Outline API key as `Authorization: Bearer <key>`
  ([Outline MCP docs](https://docs.getoutline.com/s/guide/doc/mcp-6j9jtENNKL)). A workspace admin can switch
  it off under Settings → Workspace → AI.
- Its tools: `list_documents` (search), `fetch`, `list_collections`, `list_users`, `create_document`,
  `update_document`, `move_document`, plus comment and attachment tools. Expose only the read tools.
- With `auth: per-user` ([below](#auth-model-for-the-proxy)) each developer signs in to the wiki themselves
  and sees exactly what they may see there; behind a gateway with one API key everyone sees what that key's
  user may see.

## Registering an endpoint in the Orq MCP gateway

Orq's MCP Portal has two objects: an **MCP Server** (one upstream, with its credentials and synced tool
list) and an **MCP Gateway** (one endpoint that bundles linked servers and exposes a chosen set of their
tools). A gateway is what the specs call a *virtual MCP*. Its URL is
`https://my.orq.ai/v3/mcp/<gateway-key>` (the API returns it as `public_url`). Docs:
[MCP Servers](https://docs.orq.ai/docs/ai-gateway/mcp-portal/mcp-servers.md),
[MCP Gateways](https://docs.orq.ai/docs/ai-gateway/mcp-portal/mcp-gateways.md),
[CLI](https://docs.orq.ai/reference/cli.md).

You need an Orq **Admin** in your workspace.

### 1. Prepare the upstream credential

1. In the upstream (for example the wiki), create a dedicated user for the gateway (for example
   `tempa-company-docs`), give it **read access only to the collections every developer may see** (leave out
   HR, finance and client-confidential collections), and create an API key for it.
2. Store the key in your secret manager, so it can be rotated. It goes into Orq once and is never committed
   anywhere.

### 2. Register the MCP server

UI: **AI Gateway → MCP Portal → MCP Servers → + MCP Server**.

| Field           | Value                                                       |
| --------------- | ----------------------------------------------------------- |
| Provider        | Custom                                                      |
| Key             | `wiki` (lowercase slug, cannot be changed later)            |
| Description     | The company wiki                                            |
| Connection type | HTTP                                                        |
| URL             | `https://docs.example.com/mcp`                              |
| Authentication  | Static headers: `Authorization: Bearer <wiki API key>`      |

**Test connection**, then **Create**. Orq syncs the tool list (re-sync from the server's detail page after
upstream upgrades). Do not use `{{variable}}` placeholders in the headers: such a server cannot be linked to
a gateway.

CLI or API instead: `orq mcp-servers create ...` or `POST https://my.orq.ai/v2/mcp-servers` with `key`,
`display_name`, `connection: {type: MCP_CONNECTION_TYPE_HTTP, url}` and
`auth: {type: MCP_AUTH_TYPE_STATIC_HEADERS, headers: [{key: Authorization, value: "Bearer ..."}]}`.

### 3. Create the gateway (the virtual MCP)

UI: **AI Gateway → MCP Portal → MCP Gateways → + MCP Gateway**.

1. Key: for example `acme-company-docs`. Mode: **Direct**, not Code: Code mode hides the real tools behind
   one meta tool, which defeats the Tempa allowlist.
2. Tool naming: prefix only on collision, so the tool names stay `list_documents`, `fetch`, ... (with
   "always prefix" they become prefixed and `mcp/company-docs.yaml` must list the prefixed names).
3. **MCP Servers** tab → **+ Add server** → `wiki`, tool exposure **Selected**: `list_documents`,
   `list_collections`, `fetch` (or the read-only filter). Only a server that finished its first sync can be
   linked.
4. **Settings → Access control**: **Custom**, enable only the Orq project(s) Tempa uses (see below). Keep
   the default egress policy and consider the PII redaction plugin.
5. Copy the gateway URL into `url:` in `mcp/company-docs.yaml` and check the tool names with
   `orq mcp-gateways list-tools <gateway>`.

API: `POST /v2/mcp-gateways` with `key`, `mode: MCP_GATEWAY_MODE_DIRECT`,
`tool_naming: MCP_TOOL_NAMING_PREFIX_ON_COLLISION`,
`server_links: [{mcp_server_id, enabled: true, tool_exposure: {mode: MCP_TOOL_EXPOSURE_MODE_SELECTED, tool_ids: [...]}}]`
and `sharing: {selected: {project_ids: [...]}}`.

### 4. Access control per team or project node

Two layers decide who can use an endpoint:

- **Tempa** decides which developers get it: an endpoint is only in the profile of nodes whose
  `settings.mcp` adds it, and the PreToolUse policy refuses it everywhere else.
- **Orq** decides which credential can call it: a gateway is shared with Orq projects, and an Orq API key
  is scoped to one project. A project gets the gateway's whole exposed tool surface or nothing; Orq has no
  per-user tool grants.

So access is modelled as **one gateway per access tier**, and one Orq project per tier:

| Tier                    | Orq project       | Gateway                  | `mcp/` file              | Switched on at                          |
| ----------------------- | ----------------- | ------------------------ | ------------------------ | --------------------------------------- |
| Company-wide knowledge  | `tempa`           | `acme-company-docs`      | `company-docs.yaml`      | `tenant.yaml` (every developer)         |
| A team or client scope  | `tempa-<node-id>` | `<node-id>-<name>`       | `<node-id>-<name>.yaml`  | only that team or project `node.yaml`   |

A team-scoped gateway links its own upstream credential (for example a wiki user that can read that
client's collections). Developers outside the node never get it in their profile, and the key for the
company-wide project cannot call it.

## Auth model for the proxy

`auth: tempa-device` means the proxy authenticates with the developer's Tempa device credential (the OAuth
device grant against tempa-api, TEMPA-016), never with a token in a file. `auth: none` is for a public
endpoint and sends no header.

`auth: per-user` (TEMPA-283) means each developer signs in to the MCP server themselves, once, through
Tempa: the session carries their own access token, so the server shows them what they may see and nothing
more, and nobody shares a key. It needs an https url whose server follows the MCP authorization spec, and
takes an optional `scope` (default `read`):

```yaml
# mcp/company-docs.yaml
name: company-docs
description: The company's documentation
url: https://docs.example.com/mcp # replaced per environment by mcp_urls / TEMPA_MCP_URLS
auth: per-user
scope: read
tools: [list_documents, list_collections, list_collection_documents, fetch]
```

The flow, the 428 a person who has not connected gets, and the endpoints are in
[auth.md](auth.md#signing-in-to-mcp-servers-yourself-tempa-283). **Rollout:** a tempa-api older than this
change refuses `auth: per-user` (and `scope`) as an unknown value, so the config version with it stays invalid
there; switch an endpoint only once every environment that reads the config repo runs a tempa-api that knows
it.

This is the **proposed** model; TEMPA-020 builds it, and the endpoint name below is a proposal, not an
existing route:

1. The proxy asks tempa-api for an endpoint credential, presenting the device access token:
   `POST {api_url}/mcp/credentials {"endpoint": "company-docs", "repo": "<normalised remote>"}`.
2. tempa-api resolves the profile for that user and repo, refuses (403) when the endpoint is not in it, and
   otherwise returns the bearer header for the endpoint's Orq project with a short `expires_at`.
3. The proxy keeps it in memory only, sends it as `Authorization: Bearer <key>` on each streamable HTTP
   request to the gateway, and asks again when it expires or gets a 401.
4. tempa-api holds one Orq API key per Orq project (project scope **single**, permission mode
   **restricted** to MCP use, owner a service account, with `expires_at`), in the secret store, and rotates
   them. Revoking a device in tempa-web stops new credentials at once; the Orq key is rotated when a device
   is revoked for cause.

Trade-offs to settle in the TEMPA-020 auth spike:

- The Orq key does reach the laptop's memory. If that is not acceptable, tempa-api can relay instead
  (`tempa mcp` → tempa-api → Orq) so the key never leaves the server, at the cost of tempa-api carrying all
  MCP traffic.
- Orq sees one service identity per project, not the developer. Who called what stays visible in Tempa
  telemetry (PreToolUse and PostToolUse events carry the user), not in Orq. Orq's per-user alternative is
  its own OAuth sign-in per gateway, which the proxy could drive instead; it gives per-user identity in Orq
  but a browser sign-in per gateway.
- Upstream, the wiki sees the gateway's one user, so its per-user permissions do not apply. That is why the
  company-wide gateway uses a read-only user limited to company-wide collections.

## Adding the next endpoint

1. **Upstream.** Make sure the server speaks MCP over HTTP (streamable HTTP or SSE) and is reachable from
   Orq (Orq's egress policy blocks private networks). Create a least-privilege credential for it and store
   it in your secret manager.
2. **Orq server.** Register it under MCP Portal → MCP Servers (step 2 above) and wait for the first sync.
3. **Orq gateway.** Link it to an existing gateway of the right tier, or create a new gateway for a new
   tier (step 3), with **Selected** tools only and access control set to that tier's Orq project. For a new
   tier, create the Orq project and a project-scoped API key and give the key to tempa-api's secret store.
4. **Config repo.** Add `mcp/<name>.yaml` with the gateway URL, `auth: tempa-device` and the `tools`
   allowlist, and add `<name>` to `settings.mcp` on the node(s) that should get it. Run the validator:
   `cd api && uv run python -m tempa_config validate <config repo>`.
5. **Review.** Open the PR; CODEOWNERS sends `mcp/` to the platform owners. After merge, check with a
   developer on that node that `tempa mcp` lists the tools and that a developer on another node does not get
   them.
