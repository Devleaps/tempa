import { describe, expect, it, vi } from "vitest";
import { API_CALLS, ApiError, buildPath, createApiClient, errorDetail, timingLine } from "./api";
import { errorCopy } from "./error-copy";

function fakeFetch(status: number, body: unknown) {
  return vi.fn<(url: string | URL | Request, init?: RequestInit) => Promise<Response>>(
    async () =>
      new Response(body === undefined ? null : typeof body === "string" ? body : JSON.stringify(body), {
        status,
        headers: { "content-type": "application/json" },
      }),
  );
}

describe("buildPath", () => {
  it("fills and encodes path parameters", () => {
    expect(buildPath("effective", { id: "team platform" })).toBe("/v1/nodes/team%20platform/effective");
  });

  it("drops empty query values and repeats arrays", () => {
    expect(
      buildPath(
        "audit",
        {},
        { action: ["auth.login", "role.change"], actor: "", node: undefined, limit: 50 },
      ),
    ).toBe("/v1/audit?action=auth.login&action=role.change&limit=50");
  });

  it("refuses a missing path parameter", () => {
    expect(() => buildPath("node")).toThrow(/missing path parameter id/);
  });
});

describe("createApiClient", () => {
  it("sends the bearer token and returns the JSON", async () => {
    const fetch = fakeFetch(200, { email: "a@example.com", roles: [] });
    const api = createApiClient({ baseUrl: "http://api/", token: "tok", fetch });
    await expect(api.me()).resolves.toMatchObject({ email: "a@example.com" });
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe("http://api/v1/me");
    expect(init?.method).toBe("GET");
    expect((init?.headers as Record<string, string>).authorization).toBe("Bearer tok");
  });

  it("posts the login and passes query parameters", async () => {
    const fetch = fakeFetch(200, {});
    const api = createApiClient({ baseUrl: "http://api", token: "t", fetch });
    await api.login();
    await api.effective("team-platform", "dev@example.com");
    await api.kpi("enrolment", { node: "devleaps", from: "2026-10-01T00:00:00Z" });
    expect(fetch.mock.calls[0]![1]?.method).toBe("POST");
    expect(fetch.mock.calls[1]![0]).toBe(
      "http://api/v1/nodes/team-platform/effective?user=dev%40example.com",
    );
    expect(fetch.mock.calls[2]![0]).toBe(
      "http://api/v1/kpis/enrolment?node=devleaps&from=2026-10-01T00%3A00%3A00Z",
    );
  });

  it("turns a 403 into a forbidden ApiError with the API's detail", async () => {
    const api = createApiClient({
      baseUrl: "http://api",
      token: "t",
      fetch: fakeFetch(403, { detail: "outside your part of the tree" }),
    });
    const err = await api.node("team-data").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    const apiError = err as ApiError;
    expect(apiError.forbidden).toBe(true);
    expect(apiError.status).toBe(403);
    expect(apiError.detail).toBe("outside your part of the tree");
    expect(apiError.call).toBe("node");
    expect(errorCopy(apiError, "node team-data").title).toBe("Outside your part of the tree");
  });

  it("classifies 401, 404 and 503", async () => {
    const make = (status: number): Promise<ApiError> =>
      createApiClient({ baseUrl: "http://api", token: "t", fetch: fakeFetch(status, { detail: "x" }) })
        .devices()
        .then(
          () => {
            throw new Error("expected an error");
          },
          (e: ApiError) => e,
        );
    expect((await make(401)).unauthorized).toBe(true);
    expect((await make(404)).notFound).toBe(true);
    const unavailable = await make(503);
    expect(unavailable.unavailable).toBe(true);
    expect(errorCopy(unavailable).kind).toBe("unavailable");
    expect(errorCopy(await make(500)).kind).toBe("other");
  });

  it("reports an unreachable API as status 0", async () => {
    const fetch = vi.fn(async () => {
      throw new TypeError("fetch failed");
    });
    const err = (await createApiClient({ baseUrl: "http://api", token: "t", fetch })
      .nodes()
      .catch((e: unknown) => e)) as ApiError;
    expect(err.status).toBe(0);
    expect(err.unavailable).toBe(true);
    expect(errorCopy(err).title).toMatch(/cannot be reached/);
  });

  it("copes with an error body that is not JSON", async () => {
    const err = (await createApiClient({
      baseUrl: "http://api",
      token: "t",
      fetch: fakeFetch(502, "<html>bad gateway</html>"),
    })
      .nodes()
      .catch((e: unknown) => e)) as ApiError;
    expect(err.status).toBe(502);
    expect(err.detail).toBeTruthy();
  });

  it("has a method for every registered call and the modules' two, nothing else", () => {
    const api = createApiClient({ baseUrl: "http://api", token: "t", fetch: fakeFetch(200, {}) });
    expect(Object.keys(api).sort()).toEqual([...Object.keys(API_CALLS), "moduleGet", "moduleRaw"].sort());
    for (const call of Object.values(API_CALLS)) expect(call.path.startsWith("/v1/")).toBe(true);
  });

  it("calls a module's route with the token, and refuses a path outside version 1 (TEMPA-324)", async () => {
    const fetch = fakeFetch(200, { ok: true });
    const api = createApiClient({ baseUrl: "http://api", token: "t", fetch });
    expect(await api.moduleGet("/v1/tenant/evidence-report", { from: "2026-11-01" })).toEqual({ ok: true });
    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://api/v1/tenant/evidence-report?from=2026-11-01");
    expect((init.headers as Record<string, string>).authorization).toBe("Bearer t");
    for (const path of ["/v2/x", "/v1/../admin", "https://evil.example/v1/x", "/v1/x?y=1"]) {
      await expect(api.moduleGet(path)).rejects.toThrow("not a module route");
    }
  });

  it("names a module's failed call by its path", async () => {
    const api = createApiClient({
      baseUrl: "http://api",
      token: "t",
      fetch: fakeFetch(404, { detail: "no" }),
    });
    await expect(api.moduleRaw("/v1/tenant/dpia-starter")).rejects.toThrow(
      "GET /v1/tenant/dpia-starter: 404 no",
    );
  });

  it("makes the operator calls with their methods, query and body", async () => {
    const fetch = fakeFetch(200, {});
    const api = createApiClient({ baseUrl: "http://api", token: "t", fetch });
    await api.deleteTenant("acme", "acme");
    await api.operatorSettings("acme", { limits: null });
    await api.suspendTenant("acme", "unpaid");
    await api.tenantSupportEffective("acme", "team-a");
    const exported = await api.exportTenant("acme");
    expect(fetch.mock.calls[0]![0]).toBe("http://api/v1/operator/tenants/acme?confirm=acme");
    expect(fetch.mock.calls[0]![1]?.method).toBe("DELETE");
    expect(fetch.mock.calls[1]![1]?.method).toBe("PATCH");
    expect(fetch.mock.calls[1]![1]?.body).toBe('{"limits":null}');
    expect(fetch.mock.calls[2]![1]?.body).toBe('{"reason":"unpaid"}');
    expect(fetch.mock.calls[3]![0]).toBe(
      "http://api/v1/operator/tenants/acme/support/nodes/team-a/effective",
    );
    // The export comes back as the raw response, to stream on.
    expect(exported).toBeInstanceOf(Response);
    expect(fetch.mock.calls[4]![0]).toBe("http://api/v1/operator/tenants/acme/export");
  });

  it("sends JSON bodies and DELETEs for the people calls", async () => {
    const fetch = fakeFetch(200, {});
    const api = createApiClient({ baseUrl: "http://api", token: "t", fetch });
    await api.invite("team-data", { email: "new@example.com", role: "developer" });
    await api.revokeRole("team-data", "u-1", "developer");
    await api.acceptInvite("tinv_x");
    const [inviteUrl, inviteInit] = fetch.mock.calls[0]!;
    expect(inviteUrl).toBe("http://api/v1/nodes/team-data/invitations");
    expect(inviteInit?.method).toBe("POST");
    expect(inviteInit?.body).toBe('{"email":"new@example.com","role":"developer"}');
    expect((inviteInit?.headers as Record<string, string>)["content-type"]).toBe("application/json");
    expect(fetch.mock.calls[1]![0]).toBe("http://api/v1/nodes/team-data/members/u-1/roles/developer");
    expect(fetch.mock.calls[1]![1]?.method).toBe("DELETE");
    expect(fetch.mock.calls[1]![1]?.body).toBeUndefined();
    expect(fetch.mock.calls[2]![1]?.body).toBe('{"token":"tinv_x","confirm_mismatch":false}');
  });

  it("makes the partner calls with their methods, query and body (TEMPA-168)", async () => {
    const fetch = fakeFetch(200, {});
    const api = createApiClient({ baseUrl: "http://api", token: "t", fetch });
    await api.revokeRole("client-a", "u-1", "developer", "partner");
    await api.createPartnerClient({ id: "client-a", name: "Client A" });
    await api.grantPartnerAccess("client-a", { email: "con@example.com", role: "developer" });
    await api.revokePartnerAccess("client-a", "u-1", "developer", "team-x");
    await api.setTenantPartner("client-a", { partner_id: null });
    await api.directoryRequests("pending");
    const calls = fetch.mock.calls.map(([url, init]) => [init?.method, url, init?.body ?? null]);
    expect(calls).toEqual([
      ["DELETE", "http://api/v1/nodes/client-a/members/u-1/roles/developer?source=partner", null],
      ["POST", "http://api/v1/partner/clients", '{"id":"client-a","name":"Client A"}'],
      [
        "POST",
        "http://api/v1/partner/clients/client-a/access",
        '{"email":"con@example.com","role":"developer"}',
      ],
      ["DELETE", "http://api/v1/partner/clients/client-a/access/u-1/roles/developer?node=team-x", null],
      ["PATCH", "http://api/v1/operator/tenants/client-a/partner", '{"partner_id":null}'],
      ["GET", "http://api/v1/operator/directory-requests?status=pending", null],
    ]);
  });

  it("lists a partner's people and revokes one everywhere with a confirmation (TEMPA-291)", async () => {
    const fetch = fakeFetch(200, {});
    const api = createApiClient({ baseUrl: "http://api", token: "t", fetch });
    await api.partnerPeople();
    await api.revokePartnerPerson("acc-1");
    const calls = fetch.mock.calls.map(([url, init]) => [init?.method, url, init?.body ?? null]);
    expect(calls).toEqual([
      ["GET", "http://api/v1/partner/people", null],
      ["POST", "http://api/v1/partner/people/acc-1/revoke", '{"confirm":true}'],
    ]);
  });

  it("sends no token from the browser: the BFF proxy adds it", async () => {
    const fetch = fakeFetch(200, { members: [] });
    await createApiClient({ baseUrl: "/api/tempa", fetch }).members("team-data");
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe("/api/tempa/v1/nodes/team-data/members");
    expect((init?.headers as Record<string, string>).authorization).toBeUndefined();
  });

  it("logs tempa-api's Server-Timing of a timed call, and nothing for the others (#674)", async () => {
    const timing = 'total;dur=812.4, ch1;dur=640.2;desc="active_use 182340 rows"';
    const fetch = vi.fn(async (url: string | URL | Request) =>
      typeof url === "string" && url.includes("/v1/kpis/")
        ? new Response(JSON.stringify({ rows: [] }), { status: 200, headers: { "server-timing": timing } })
        : new Response(JSON.stringify({ email: "a@example.com", roles: [] }), { status: 200 }),
    );
    const lines: string[] = [];
    const api = createApiClient({
      baseUrl: "http://api",
      token: "t",
      fetch,
      logTiming: (l) => lines.push(l),
    });
    await api.kpi("active_use", { node: "devleaps" });
    await api.me();
    expect(lines).toHaveLength(1);
    const line = JSON.parse(lines[0]!) as Record<string, unknown>;
    expect(line).toMatchObject({
      event: "tempa_api_timing",
      call: "kpi",
      status: 200,
      server_timing: timing,
    });
    expect(typeof line.ms).toBe("number");
  });
});

describe("timingLine", () => {
  it("is one JSON line with the call, the status, the wait and tempa-api's timings", () => {
    expect(timingLine("workNow", 200, 1234.56, "total;dur=1200.0")).toBe(
      '{"event":"tempa_api_timing","call":"workNow","status":200,"ms":1235,"server_timing":"total;dur=1200.0"}',
    );
  });
});

describe("errorDetail", () => {
  it("reads FastAPI's string and validation details", () => {
    expect(errorDetail({ detail: "nope" }, "f")).toBe("nope");
    expect(errorDetail({ detail: [{ msg: "field required" }, { msg: "bad date" }] }, "f")).toBe(
      "field required; bad date",
    );
    expect(errorDetail(null, "fallback")).toBe("fallback");
    expect(errorDetail({ detail: [] }, "fallback")).toBe("fallback");
  });
});
