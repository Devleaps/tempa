import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Invitation, Member } from "@/lib/api-types";
import { InvitationsTable, MembersTable } from "./people-tables";

const members: Member[] = [
  {
    user_id: "u1",
    email: "ann@example.com",
    name: "Ann",
    roles: [
      { role: "team_lead", source: "config" },
      { role: "developer", source: "manual" },
    ],
  },
  { user_id: "u2", email: "bob@example.com", name: null, roles: [{ role: "auditor", source: "config" }] },
];

const invitation: Invitation = {
  id: "i1",
  email: "new@example.com",
  role: "node_admin",
  node: "team-data",
  status: "pending",
  invited_by: "owner@example.com",
  created_at: "2026-11-01T10:00:00Z",
  expires_at: "2026-11-08T10:00:00Z",
};

const noop = () => undefined;

describe("MembersTable", () => {
  it("shows every role with its source and an accessible action per person", () => {
    const html = renderToStaticMarkup(
      <MembersTable members={members} assignable={["developer", "team_lead"]} onDetails={noop} />,
    );
    expect(html).toContain("Team lead · Config repo");
    expect(html).toContain("Developer · Tempa");
    expect(html).toContain('aria-label="Roles of ann@example.com"');
    // Ann has a role the viewer may revoke: "Manage"; Bob only config roles: "Details".
    expect(html).toContain('aria-label="Details of Ann (ann@example.com)">Manage<');
    expect(html).toContain('aria-label="Details of bob@example.com">Details<');
    expect(html).toContain('role="region"'); // scrolls sideways on a phone instead of the page
  });

  it("labels a role the tenant's partner gave, and lets the viewer manage it (TEMPA-168)", () => {
    const consultant: Member = {
      user_id: "u3",
      email: "con@example.com",
      name: null,
      roles: [{ role: "developer", source: "partner" }],
    };
    const html = renderToStaticMarkup(
      <MembersTable members={[consultant]} assignable={["developer"]} onDetails={noop} />,
    );
    expect(html).toContain("Developer · Partner");
    expect(html).toContain('aria-label="Details of con@example.com">Manage<');
  });

  it("only reads without a details action, as on a team's hub", () => {
    const html = renderToStaticMarkup(<MembersTable members={members} assignable={["developer"]} />);
    expect(html).toContain("Team lead · Config repo");
    expect(html).not.toContain("<button");
    expect(html).not.toContain("Actions");
  });

  it("says so when nobody has a role on the node itself", () => {
    expect(renderToStaticMarkup(<MembersTable members={[]} assignable={[]} onDetails={noop} />)).toContain(
      "Nobody has a role on this node itself",
    );
  });
});

describe("InvitationsTable", () => {
  it("offers to withdraw only invites for roles the viewer may hand out", () => {
    const can = renderToStaticMarkup(
      <InvitationsTable invitations={[invitation]} assignable={["node_admin"]} onRevoke={noop} />,
    );
    expect(can).toContain("new@example.com");
    expect(can).toContain('aria-label="Withdraw the invite for new@example.com"');
    const cannot = renderToStaticMarkup(
      <InvitationsTable invitations={[invitation]} assignable={["developer"]} onRevoke={noop} />,
    );
    expect(cannot).not.toContain("Withdraw");
    expect(
      renderToStaticMarkup(<InvitationsTable invitations={[]} assignable={[]} onRevoke={noop} />),
    ).toContain("No pending invites");
  });
});
