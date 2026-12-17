import { describe, expect, it } from "vitest";
import { buildPath } from "./api";
import {
  FIRST_TENANT_PAGE,
  INITIAL_TENANT_LIST,
  PARTNERS_QUERY,
  TENANT_PAGE_SIZE,
  afterTenantCreated,
  tenantListQuery,
  tenantPageText,
} from "./operator";
import { parseColleagues } from "./people";

describe("the operator's tenant list (TEMPA-253)", () => {
  it("starts on the page the server rendered", () => {
    expect(tenantListQuery(INITIAL_TENANT_LIST)).toEqual(FIRST_TENANT_PAGE);
  });

  it("asks tempa-api to search, filter, sort and page, leaving out empty filters", () => {
    const query = tenantListQuery({
      search: "  glob ",
      status: "suspended",
      kind: "standard",
      partner: "devleaps",
      billedTo: "partner",
      order: "created_at:desc",
      offset: 50,
    });
    expect(query).toEqual({
      q: "glob",
      status: "suspended",
      kind: "standard",
      partner: "devleaps",
      billed_to: "partner",
      sort: "created_at",
      order: "desc",
      limit: TENANT_PAGE_SIZE,
      offset: 50,
    });
    expect(buildPath("operatorTenants", {}, { ...query })).toBe(
      "/v1/operator/tenants?q=glob&status=suspended&kind=standard&partner=devleaps&billed_to=partner&sort=created_at&order=desc&limit=25&offset=50",
    );
    expect(tenantListQuery({ ...INITIAL_TENANT_LIST, search: "   " })).not.toHaveProperty("q");
  });

  it("asks for every partner in one page for the create dialog and the partner filter", () => {
    expect(buildPath("operatorTenants", {}, { ...PARTNERS_QUERY })).toBe(
      "/v1/operator/tenants?kind=partner&sort=name&limit=200",
    );
  });

  it("says which part of the server's count a page shows", () => {
    const rows = (n: number) => Array.from({ length: n }, () => ({}) as never);
    expect(tenantPageText({ offset: 25, total: 120, tenants: rows(25) })).toBe("26–50 of 120");
    expect(tenantPageText({ offset: 0, total: 0, tenants: [] })).toBe("No tenants match");
  });

  it("opens the new tenant's page, after the invite link when no mail was sent", () => {
    const invite = {
      id: "i",
      email: "boss@example.com",
      role: "platform_owner" as const,
      expires_at: "2026-12-01T00:00:00Z",
      delivered: false,
      accept_url: "https://tempa.example.com/invite/abc",
    };
    expect(afterTenantCreated({ id: "globex", platform_owner_invite: null })).toEqual({
      path: "/operator/tenants/globex",
      showLink: false,
    });
    expect(afterTenantCreated({ id: "globex", platform_owner_invite: invite }).showLink).toBe(true);
    expect(
      afterTenantCreated({
        id: "globex",
        platform_owner_invite: { ...invite, delivered: true, accept_url: null },
      }).showLink,
    ).toBe(false);
  });
});

describe("a partner's own people at create (TEMPA-253)", () => {
  it("reads colleagues' e-mail addresses once each, with one role, and keeps what is not one apart", () => {
    expect(parseColleagues("Con@Example.com, dev@example.com\ncon@example.com nope", "team_lead")).toEqual({
      colleagues: [
        { email: "con@example.com", role: "team_lead" },
        { email: "dev@example.com", role: "team_lead" },
      ],
      invalid: ["nope"],
    });
    expect(parseColleagues("  ", "developer")).toEqual({ colleagues: [], invalid: [] });
  });
});
