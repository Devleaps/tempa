import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { JoinRequest, TenantDomain } from "@/lib/api-types";
import { DomainsTable, JoinRequestsTable } from "./domain-tables";

const verified: TenantDomain = {
  domain: "acme.com",
  status: "verified",
  join_policy: "approval",
  default_node: "team-data",
  record: { type: "TXT", name: "_tempa-verification.acme.com", value: "tempa-verification=abc123" },
  verified_at: "2026-11-01T10:00:00Z",
  checked_at: "2026-11-01T10:00:00Z",
  check_error: null,
  created_by: "owner@acme.com",
  created_at: "2026-11-01T09:00:00Z",
};
const pending: TenantDomain = {
  ...verified,
  domain: "acme.nl",
  status: "pending",
  join_policy: "off",
  default_node: null,
  record: { type: "TXT", name: "_tempa-verification.acme.nl", value: "tempa-verification=def456" },
  verified_at: null,
  check_error: "_tempa-verification.acme.nl has no TXT record",
};

const request: JoinRequest = {
  id: "r1",
  email: "ann@acme.com",
  node: "team-data",
  role: "developer",
  domain: "acme.com",
  status: "pending",
  created_at: "2026-11-01T10:00:00Z",
  decided_by: null,
  decided_at: null,
};

const noop = () => undefined;

describe("DomainsTable", () => {
  it("shows the record to publish, the status and what joining does, with an action per domain", () => {
    const html = renderToStaticMarkup(
      <DomainsTable
        domains={[verified, pending]}
        busy="acme.nl"
        onVerify={noop}
        onSettings={noop}
        onRemove={noop}
      />,
    );
    expect(html).toContain("_tempa-verification.acme.com");
    expect(html).toContain("tempa-verification=abc123");
    expect(html).toContain("Verified");
    expect(html).toContain("Not verified");
    expect(html).toContain("has no TXT record");
    expect(html).toContain("Ask an admin");
    expect(html).toContain("ask to join on team-data");
    expect(html).toContain('aria-label="Verify acme.com now"');
    expect(html).toContain("Checking…"); // acme.nl is being checked
    expect(html).toContain('aria-label="Remove acme.nl"');
    expect(html).toContain('role="region"');
  });

  it("explains what to do without domains", () => {
    const html = renderToStaticMarkup(
      <DomainsTable domains={[]} busy={null} onVerify={noop} onSettings={noop} onRemove={noop} />,
    );
    expect(html).toContain("No domains yet");
  });
});

describe("JoinRequestsTable", () => {
  it("lists who asks to join where, with approve and deny", () => {
    const html = renderToStaticMarkup(
      <JoinRequestsTable requests={[request]} busy={false} onApprove={noop} onDeny={noop} />,
    );
    expect(html).toContain("ann@acme.com");
    expect(html).toContain("verified address at acme.com");
    expect(html).toContain("Developer on");
    expect(html).toContain('aria-label="Approve ann@acme.com"');
    expect(html).toContain('aria-label="Deny ann@acme.com"');
    expect(
      renderToStaticMarkup(<JoinRequestsTable requests={[]} busy={false} onApprove={noop} onDeny={noop} />),
    ).toContain("No pending join requests");
  });
});
