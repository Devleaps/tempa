import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type * as ApiModule from "@/lib/api";
import type * as InviteModule from "@/lib/invite";

const state = vi.hoisted(() => ({
  session: { email: "bob@example.com", tenant: "devleaps" } as { email: string; tenant?: string } | null,
  invite: null as string | null,
  tenants: [{ id: "acme", name: "Acme", roles: ["developer"], status: "active" }],
  preview: null as unknown,
}));

vi.mock("next/headers", () => ({
  cookies: async () => ({ get: () => (state.invite ? { value: state.invite } : undefined) }),
}));
vi.mock("@/lib/auth", () => ({ getSession: async () => state.session }));
vi.mock("@/lib/server-api", () => ({
  load: async () => ({ data: { current: "devleaps", signin: "devleaps", tenants: state.tenants } }),
}));
vi.mock("@/lib/invite", async (original) => ({
  ...(await original<typeof InviteModule>()),
  inviteFromCookie: (value: string | undefined) => value ?? null,
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof ApiModule>()),
  createApiClient: () => ({ invitePreview: async () => state.preview }),
}));

const { default: InvitePage, metadata } = await import("./page");

async function render(query: Record<string, string>): Promise<string> {
  return renderToStaticMarkup(await InvitePage({ searchParams: Promise.resolve(query) }));
}

const INVITATION = {
  tenant: "acme",
  organisation: "Acme",
  inviter: "owner@acme.example",
  role: "developer",
  role_label: "Developer",
  node: "team-data",
  email: "ann@example.com",
  expires_at: "2026-11-14T10:00:00+00:00",
};

describe("/invite page", () => {
  beforeEach(() => {
    state.invite = null;
    state.preview = null;
  });

  // `no-referrer` makes the browser send the accept form's Origin as null; the site's `same-origin` applies.
  it("keeps the site's referrer policy, so the accept form's post carries its origin", () => {
    expect(metadata.referrer).toBeUndefined();
  });

  it("renders the accepted page from the person's own tenants, never from the query (TEMPA-222)", async () => {
    const injected = await render({ accepted: "<script>x</script>", role: "platform_owner" });
    expect(injected).not.toContain("<script>x</script>");
    expect(injected).not.toContain("platform_owner");
    expect(injected).toContain("The invite was accepted.");
    const known = await render({ accepted: "acme" });
    expect(known).toContain("You joined <strong>Acme</strong>");
    expect(known).toContain("Switch to Acme"); // the session stays where it is until the person switches
  });

  it("shows who invites to what before Accept, and asks to confirm another address (TEMPA-222)", async () => {
    state.invite = "tinv_token";
    state.preview = { invitation: INVITATION };
    const page = await render({});
    for (const text of ["Acme", "owner@acme.example", "Developer on team-data", "ann@example.com"])
      expect(page).toContain(text);
    expect(page).toContain('name="confirm_mismatch" value="1"');
    expect(page).toContain("Accept as bob@example.com");
  });

  it("offers no Accept for a higher role sent to another address (TEMPA-222)", async () => {
    state.invite = "tinv_token";
    state.preview = { invitation: { ...INVITATION, role: "node_admin", role_label: "Node admin" } };
    const page = await render({});
    expect(page).toContain("Only <strong>ann@example.com</strong> can accept this invite");
    expect(page).not.toContain('action="/api/invite/accept"');
  });
});
