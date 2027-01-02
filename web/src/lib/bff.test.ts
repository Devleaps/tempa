import { describe, expect, it, vi } from "vitest";
import { API_CALLS, matchCall } from "./api";
import { MAX_UPLOAD_BYTES, forward, isUploadCall, type BffRequest } from "./bff";

const ORIGIN = "https://tempa.example";

function apiFetch(status = 200, body: unknown = { ok: true }) {
  return vi.fn<(url: string | URL | Request, init?: RequestInit) => Promise<Response>>(
    async () =>
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }),
  );
}

function request(over: Partial<BffRequest> = {}): BffRequest {
  return {
    method: "GET",
    path: "/v1/nodes/team-data/members",
    origin: null,
    contentType: null,
    body: null,
    ...over,
  };
}

const context = (fetch: ReturnType<typeof apiFetch>, token: string | null = "tok") => ({
  apiBase: "http://api",
  token,
  expectedOrigin: ORIGIN,
  fetch,
});

describe("matchCall", () => {
  it("finds a registered call and its parameters", () => {
    expect(matchCall("DELETE", "/v1/nodes/team-data/members/u-1/roles/developer")).toEqual({
      name: "revokeRole",
      params: { id: "team-data", user: "u-1", role: "developer" },
    });
    expect(matchCall("POST", "/v1/nodes/team-data/members")?.name).toBe("grantRole");
    expect(matchCall("GET", "/v1/nodes/team-data/members")?.name).toBe("members");
  });

  it("refuses unknown calls, wrong methods and smuggled segments", () => {
    expect(matchCall("GET", "/v1/admin/secrets")).toBeNull();
    expect(matchCall("PUT", "/v1/nodes/team-data/members")).toBeNull();
    expect(matchCall("GET", "/v1/nodes/team%2Fdata/members")).toBeNull();
    expect(matchCall("GET", "/v1/nodes/%2E%2E/members")).toBeNull();
    expect(matchCall("GET", "/v1/nodes//members")).toBeNull();
    expect(matchCall("GET", "/v1/nodes/%E0%A4%A/members")).toBeNull();
  });
});

describe("the BFF proxy", () => {
  it("forwards a browser call with the server-side token, rebuilt from the registry", async () => {
    const fetch = apiFetch(200, { members: [] });
    const result = await forward(request(), context(fetch));
    expect(result).toEqual({ status: 200, body: { members: [] } });
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe("http://api/v1/nodes/team-data/members");
    expect((init?.headers as Record<string, string>).authorization).toBe("Bearer tok");
    expect(init?.body).toBeUndefined();
  });

  it("only forwards calls marked for the browser", async () => {
    const fetch = apiFetch();
    for (const path of [
      "/v1/me",
      "/v1/auth/login",
      "/v1/invitations/accept",
      "/v1/audit",
      "/v1/nope",
      "/v1/operator/health",
      "/v1/operator/tenants/acme/export",
    ]) {
      const method = ["/v1/me", "/v1/audit", "/v1/operator/health"].includes(path) ? "GET" : "POST";
      const result = await forward(request({ method, path, origin: ORIGIN }), context(fetch));
      expect(result.status, path).toBe(404);
    }
    expect(fetch).not.toHaveBeenCalled();
    const browserCalls = Object.entries(API_CALLS).filter(([, c]) => "browser" in c && c.browser);
    expect(browserCalls.map(([n]) => n).sort()).toEqual(
      [
        "grantRole",
        // The decision trail check: its settings, one pull request's check, and a person's declaration.
        "gitConnections",
        "setGitConnection",
        "removeGitConnection",
        "trailCheck",
        "declareCommits",
        "invite",
        "members",
        // The live node page's Explain panel (TEMPA-273).
        "explainNode",
        // My profile's Explain, against the viewer's own profile (TEMPA-258).
        "explainMine",
        "revokeInvite",
        "revokeRole",
        // Settings, Audit forwarding (TEMPA-133); its secret goes through setSecret.
        "auditForwarding",
        "setAuditForwarding",
        "removeAuditForwarding",
        // The operator console (TEMPA-057); the export streams through its own route, health renders on
        // the server.
        "operatorTenants",
        "createTenant",
        "operatorTenant",
        "suspendTenant",
        "reactivateTenant",
        "deleteTenant",
        "operatorSettings",
        "tenantSupport",
        "tenantSupportEffective",
        "telemetryDeletions",
        "runTelemetryDeletions",
        // Verified domains and join requests (TEMPA-065).
        "domains",
        "addDomain",
        "verifyDomain",
        "setDomainPolicy",
        "removeDomain",
        "joinRequests",
        "approveJoinRequest",
        "denyJoinRequest",
        // The login policy card (TEMPA-067).
        "updateTenantSettings",
        // The Drafts page (TEMPA-084).
        "drafts",
        "createDraft",
        "draft",
        "draftFile",
        "putDraftFile",
        "deleteDraftFile",
        "renameDraftFile",
        "draftDiff",
        "previewDraft",
        "rebaseDraft",
        "publishDraft",
        "discardDraft",
        // Approvals for managed tenants (TEMPA-088).
        "approveDraft",
        "withdrawDraftApproval",
        "openDraftPullRequest", // a Git tenant's draft as a pull request (TEMPA-089)
        // Staged rollouts and kill switches (TEMPA-091).
        "rollout",
        "promoteRollout",
        "abortRollout",
        "engageKillSwitch",
        "releaseKillSwitch",
        // The tree editor on a draft (TEMPA-085).
        "draftTree",
        "editDraftTree",
        "settingsCatalogue",
        // The asset editors on a draft (TEMPA-086).
        "draftAssets",
        "draftAsset",
        "editDraftAssets",
        // The policy editor on a draft (TEMPA-087).
        "draftPolicies",
        "draftPolicyFile",
        "editDraftPolicies",
        "testDraftPolicies",
        // Partner tenants (TEMPA-168); the client export streams through its own route.
        "setTenantPartner",
        "directoryRequests",
        "approveDirectoryRequest",
        "denyDirectoryRequest",
        "partnerClients",
        "createPartnerClient",
        "partnerClient",
        "suspendPartnerClient",
        "reactivatePartnerClient",
        "grantPartnerAccess",
        "revokePartnerAccess",
        // A partner's people across its clients (TEMPA-291).
        "partnerPeople",
        "revokePartnerPerson",
        "requestClientDirectory",
        // Config packages (TEMPA-082).
        "uploadConfig",
        // The config source card: syncs, sync now and the webhook secret (TEMPA-081).
        "configSource",
        "configSyncs",
        "syncConfig",
        // Test a config source before saving it (TEMPA-272).
        "testConfigSource",
        // Switching the source of truth (TEMPA-090); the zip streams through its own route.
        "exportConfigPush",
        "importConfig",
        "setConfigMode",
        "generateSecret",
        // Connecting a Git repository (TEMPA-210): the store's state and the HTTPS token, write-only.
        "tenantSecrets",
        "setSecret",
        // The GitHub App (TEMPA-080); its binding goes through the setup route on the server.
        "githubApp",
        "startGithubAppInstall",
        "unbindGithubApp",
        // The status page's incidents (TEMPA-131); the public status renders on the server.
        "operatorIncidents",
        "createIncident",
        "postIncidentUpdate",
        "draftIncidentNotification",
        // The fleet of reporting installations (TEMPA-346, the cloud module).
        "operatorInstallations",
        "createInstallation",
        "issueInstallationToken",
        "revokeInstallation",
        // Connected apps (TEMPA-099).
        "mcpConnections",
        "disconnectMcpConnection",
        // Every member's connected apps, for the tenant's platform owners (the API checks the role).
        "tenantMcpConnections",
        "disconnectTenantMcpConnection",
        // MCP servers the viewer signs in to themselves (TEMPA-283); connecting has its own server route.
        "mySignIns",
        "disconnectSignIn",
        // My devices (TEMPA-277): only the viewer's own.
        "myDevices",
        "revokeMyDevice",
        // Notifications (TEMPA-279): only the viewer's own settings.
        "myNotifications",
        "setMyNotifications",
        // Your logins (TEMPA-212): list and remove; adding goes through its own server route.
        "myLogins",
        "removeLogin",
        // My decisions and exception requests (TEMPA-278).
        "myDecisions",
        "myExceptionRequests",
        "requestException",
        "withdrawExceptionRequest",
        "exceptionRequests",
        "draftFromExceptionRequest",
        // Draft this change on the asks report (#679).
        "draftFromAsk",
        "declineExceptionRequest",
        // The Billing card (TEMPA-073): Stripe links, never a card or a key.
        "billing",
        "syncBilling",
        "startCheckout",
        "billingPortal",
        "invoices",
        // Plan changes (TEMPA-074).
        "changePlan",
        "withdrawPlanChange",
        "cancelSubscription",
        "resumeSubscription",
        // Partner billing (TEMPA-170).
        "partnerBilling",
        "setClientBilling",
        // Assigning a plan (TEMPA-209): operators for any tenant, partners for their clients.
        "operatorTenantPlan",
        "setOperatorTenantPlan",
        "partnerClientPlan",
        "setPartnerClientPlan",
        // A partner's client's branding (#676): partners only; tempa-api answers 403 to the client itself.
        "setClientBranding",
        "removeClientBranding",
        "previewClientBranding",
        // The partner overview, default packs and proposals to several clients (TEMPA-281).
        "partnerOverview",
        "setPartnerContentSettings",
        "proposePartnerPack",
        // Pack subscriptions on the Config page (TEMPA-118); the draft archive streams through its own route.
        "libraryPacks",
        "subscriptions",
        "subscribe",
        "setSubscriptionProposals",
        "unsubscribe",
        "proposePackUpdates",
        // The first-run checklist (TEMPA-106): hide it or bring it back.
        "updateOnboarding",
        // The Library page (TEMPA-121).
        "libraryVersion",
        "libraryAssets",
        "libraryFile",
        "previewSubscription",
      ].sort(),
    );
  });

  it("forwards only the query parameters a call names", async () => {
    const fetch = apiFetch(200, { tenant: "acme" });
    const result = await forward(
      request({
        method: "DELETE",
        path: "/v1/operator/tenants/acme",
        search: "?confirm=acme&cascade=everything",
        origin: ORIGIN,
      }),
      context(fetch),
    );
    expect(result.status).toBe(200);
    expect(fetch.mock.calls[0]![0]).toBe("http://api/v1/operator/tenants/acme?confirm=acme");
    await forward(request({ search: "?confirm=x" }), context(fetch));
    expect(fetch.mock.calls[1]![0]).toBe("http://api/v1/nodes/team-data/members");
  });

  it("forwards a PATCH like any other change", async () => {
    const fetch = apiFetch(200, {});
    const patch = { method: "PATCH", path: "/v1/operator/tenants/acme/settings", body: '{"limits":null}' };
    expect((await forward(request({ ...patch, origin: null }), context(fetch))).status).toBe(403);
    const ok = await forward(
      request({ ...patch, origin: ORIGIN, contentType: "application/json" }),
      context(fetch),
    );
    expect(ok.status).toBe(200);
    expect(fetch.mock.calls[0]![1]!.method).toBe("PATCH");
    expect(fetch.mock.calls[0]![1]!.body).toBe('{"limits":null}');
  });

  it("forwards a draft's file calls: PUT with JSON, the path as a query parameter (TEMPA-084)", async () => {
    const fetch = apiFetch(200, {});
    const put = {
      method: "PUT",
      path: "/v1/config/drafts/d-1/file",
      body: '{"path":"standards/a.md","content":"# A"}',
    };
    expect((await forward(request({ ...put, origin: null }), context(fetch))).status).toBe(403);
    const ok = await forward(
      request({ ...put, origin: ORIGIN, contentType: "application/json" }),
      context(fetch),
    );
    expect(ok.status).toBe(200);
    expect(fetch.mock.calls[0]![0]).toBe("http://api/v1/config/drafts/d-1/file");
    expect(fetch.mock.calls[0]![1]!.method).toBe("PUT");
    await forward(
      request({ path: "/v1/config/drafts/d-1/file", search: "?path=nodes%2Fa%2Fnode.yaml&x=1" }),
      context(fetch),
    );
    expect(fetch.mock.calls[1]![0]).toBe("http://api/v1/config/drafts/d-1/file?path=nodes%2Fa%2Fnode.yaml");
  });

  it("forwards a plan change as a PUT with its JSON body and the API's refusal (TEMPA-209)", async () => {
    for (const path of ["/v1/operator/tenants/acme/plan", "/v1/partner/clients/client-a/plan"]) {
      const put = { method: "PUT", path, body: '{"plan":null}', contentType: "application/json" };
      const fetch = apiFetch(200, { tenant: "acme", changed: true });
      expect((await forward(request({ ...put, origin: null }), context(fetch))).status).toBe(403);
      expect(
        (await forward(request({ ...put, origin: "https://evil.example" }), context(fetch))).status,
      ).toBe(403);
      expect(fetch).not.toHaveBeenCalled();
      const ok = await forward(request({ ...put, origin: ORIGIN }), context(fetch));
      expect(ok).toEqual({ status: 200, body: { tenant: "acme", changed: true } });
      const [url, init] = fetch.mock.calls[0]!;
      expect(url).toBe(`http://api${path}`);
      expect(init?.method).toBe("PUT");
      expect(init?.body).toBe('{"plan":null}');
      expect((init?.headers as Record<string, string>).authorization).toBe("Bearer tok");
      expect((await forward(request({ path }), context(fetch))).status).toBe(200);
      expect(fetch.mock.calls[1]![1]!.method).toBe("GET");
    }
    const refused = apiFetch(409, { detail: "tenant 'acme' is being deleted" });
    const put = {
      method: "PUT",
      path: "/v1/operator/tenants/acme/plan",
      body: '{"plan":"team"}',
      contentType: "application/json",
      origin: ORIGIN,
    };
    expect(await forward(request(put), context(refused))).toEqual({
      status: 409,
      body: { detail: "tenant 'acme' is being deleted" },
    });
    expect(matchCall("POST", "/v1/operator/tenants/acme/plan")).toBeNull();
  });

  it("forwards the Git token as a same-origin PUT and passes only the metadata back (TEMPA-210)", async () => {
    const path = "/v1/tenant/secrets/git_token";
    const put = { method: "PUT", path, body: '{"value":"example-token"}', contentType: "application/json" };
    const meta = { secret: { name: "git_token", kind: "git_token", has_value: true } };
    const fetch = apiFetch(200, meta);
    expect((await forward(request({ ...put, origin: "https://evil.example" }), context(fetch))).status).toBe(
      403,
    );
    expect(
      (await forward(request({ ...put, origin: ORIGIN, contentType: "text/plain" }), context(fetch))).status,
    ).toBe(415);
    expect(fetch).not.toHaveBeenCalled();
    expect(await forward(request({ ...put, origin: ORIGIN }), context(fetch))).toEqual({
      status: 200,
      body: meta,
    });
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe(`http://api${path}`);
    expect(init?.method).toBe("PUT");
    expect(init?.body).toBe('{"value":"example-token"}');
    // The store's state, and its 503 passed through for the dialog to word.
    expect(matchCall("GET", "/v1/tenant/secrets")?.name).toBe("tenantSecrets");
    const off = apiFetch(503, { detail: "the secret store is not configured on this installation" });
    expect((await forward(request({ ...put, origin: ORIGIN }), context(off))).status).toBe(503);
    // Deleting a secret is not something tempa-web does.
    expect(matchCall("DELETE", path)).toBeNull();
  });

  it("refuses a change from another origin or without JSON", async () => {
    const fetch = apiFetch();
    const post = { method: "POST", path: "/v1/nodes/team-data/invitations", body: '{"email":"a@b.c"}' };
    expect((await forward(request({ ...post, origin: "https://evil.example" }), context(fetch))).status).toBe(
      403,
    );
    expect((await forward(request({ ...post, origin: null }), context(fetch))).status).toBe(403);
    expect(
      (await forward(request({ ...post, origin: ORIGIN, contentType: "text/plain" }), context(fetch))).status,
    ).toBe(415);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("forwards a change with its JSON body and passes the API's answer through", async () => {
    const fetch = apiFetch(403, { detail: "outside your part of the tree" });
    const result = await forward(
      request({
        method: "POST",
        path: "/v1/nodes/team-data/invitations",
        origin: ORIGIN,
        contentType: "application/json",
        body: '{"email":"a@b.c","role":"developer"}',
      }),
      context(fetch),
    );
    expect(result).toEqual({ status: 403, body: { detail: "outside your part of the tree" } });
    const init = fetch.mock.calls[0]![1]!;
    expect(init.method).toBe("POST");
    expect(init.body).toBe('{"email":"a@b.c","role":"developer"}');
    expect((init.headers as Record<string, string>)["content-type"]).toBe("application/json");
  });

  it("forwards a config package as bytes, size-capped, with its query (TEMPA-082)", async () => {
    const fetch = apiFetch(201, { id: "d-1" });
    const bytes = new Uint8Array([0x50, 0x4b, 3, 4]);
    const post = {
      method: "POST",
      path: "/v1/config/uploads",
      search: "?filename=config.zip&title=New&other=x",
      origin: ORIGIN,
    };
    expect(isUploadCall("POST", "/v1/config/uploads")).toBe(true);
    expect(isUploadCall("POST", "/v1/config/drafts")).toBe(false);
    const ok = await forward(
      request({ ...post, contentType: "application/octet-stream", body: bytes }),
      context(fetch),
    );
    expect(ok).toEqual({ status: 201, body: { id: "d-1" } });
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe("http://api/v1/config/uploads?filename=config.zip&title=New");
    expect(init?.body).toBe(bytes);
    expect((init?.headers as Record<string, string>)["content-type"]).toBe("application/octet-stream");

    // JSON (or text) is no package, a package is no JSON, and a package has a size limit.
    const json = request({ ...post, contentType: "application/json", body: "{}" });
    expect((await forward(json, context(fetch))).status).toBe(415);
    const text = request({ ...post, contentType: "application/zip", body: "PK" });
    expect((await forward(text, context(fetch))).status).toBe(415);
    const asJson = request({
      method: "POST",
      path: "/v1/config/drafts",
      origin: ORIGIN,
      contentType: "application/zip",
      body: bytes,
    });
    expect((await forward(asJson, context(fetch))).status).toBe(415);
    const big = request({
      ...post,
      contentType: "application/zip",
      body: new Uint8Array(MAX_UPLOAD_BYTES + 1),
    });
    expect((await forward(big, context(fetch))).status).toBe(413);
    const elsewhere = request({ ...post, origin: "https://evil.example", contentType: "application/zip" });
    expect((await forward({ ...elsewhere, body: bytes }, context(fetch))).status).toBe(403);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("answers 401 without a session and 502 when tempa-api is down", async () => {
    expect((await forward(request(), context(apiFetch(), null))).status).toBe(401);
    const down = vi.fn(async () => {
      throw new Error("ECONNREFUSED");
    });
    expect((await forward(request(), { ...context(apiFetch()), fetch: down })).status).toBe(502);
  });
});
