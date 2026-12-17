import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { AuditForwarding, AuditForwardingState, TenantSecretList } from "@/lib/api-types";
import { AuditForwardingView } from "./audit-forwarding-view";

const SECRET_NAMES = { webhook: "audit_webhook_secret", otlp: "audit_otlp_credential" } as const;

function destination(overrides: Partial<AuditForwarding> = {}): AuditForwarding {
  return {
    kind: "webhook",
    url: "https://siem.example.com/tempa",
    host: "siem.example.com",
    secret_name: "audit_webhook_secret",
    has_secret: true,
    enabled: true,
    cursor: 40,
    pending: 2,
    failures: 0,
    last_error: null,
    last_success_at: "2026-11-15T09:58:00Z",
    next_attempt_at: null,
    updated_by: "owner@example.com",
    updated_at: "2026-11-14T09:00:00Z",
    ...overrides,
  };
}

function state(forwarding: AuditForwarding | null): AuditForwardingState {
  return { forwarding, secret_names: SECRET_NAMES, interval_seconds: 60 };
}

function secrets(enabled = true): TenantSecretList {
  return {
    store: { enabled, provider: enabled ? "env" : null, kek_id: null },
    secrets: [],
    environment_fallback: [],
  };
}

function view(initial: AuditForwardingState, list: TenantSecretList | null = secrets()): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <AuditForwardingView initial={initial} secrets={list} />
    </QueryClientProvider>,
  );
}

describe("the audit forwarding settings (TEMPA-133)", () => {
  it("offers to set a destination when none is set", () => {
    const html = view(state(null));
    expect(html).toContain("The audit log is not forwarded");
    expect(html).toContain(">Set a destination<");
    expect(html).not.toContain(">Remove<");
  });

  it("shows the destination, its status and last delivery, with Change and Remove", () => {
    const html = view(state(destination()));
    expect(html).toContain(">Delivering<");
    expect(html).toContain("2 entries wait for the next delivery.");
    expect(html).toContain("https://siem.example.com/tempa");
    expect(html).toContain("Webhook, signed with HMAC-SHA256");
    expect(html).toContain("15 Nov 2026");
    expect(html).toContain(">Change<");
    expect(html).toContain(">Remove<");
  });

  it("says a secret is set without ever showing a value", () => {
    const html = view(state(destination({ kind: "otlp", secret_name: "audit_otlp_credential" })));
    expect(html).toContain("Set (<");
    expect(html).toContain("The value is never shown.");
    expect(html).not.toMatch(/Bearer|value="[^"]+"/);
  });

  it("shows a failing destination's error and next try", () => {
    const html = view(
      state(destination({ failures: 3, last_error: "HTTP 503", next_attempt_at: "2026-11-15T10:04:00Z" })),
    );
    expect(html).toContain(">Failing<");
    expect(html).toContain("3 deliveries failed in a row: HTTP 503.");
    expect(html).toContain("Last error");
  });

  it("warns that a secret is missing", () => {
    const html = view(state(destination({ has_secret: false })));
    expect(html).toContain(">Secret missing<");
    expect(html).toContain("Not stored (");
  });

  it("explains why nothing can be set while the secret store is off", () => {
    const html = view(state(null), secrets(false));
    expect(html).toContain("The secret store is not configured on this installation");
    expect(html).not.toContain(">Set a destination<");
  });
});
