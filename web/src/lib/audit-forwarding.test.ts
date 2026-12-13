import { describe, expect, it } from "vitest";
import type { AuditForwarding } from "./api-types";
import {
  checkDestinationUrl,
  forwardingForm,
  forwardingFromForm,
  forwardingStatus,
  parseHeaders,
  saveEffect,
} from "./audit-forwarding";

const NOW = new Date("2026-11-15T10:00:00Z");

function destination(overrides: Partial<AuditForwarding> = {}): AuditForwarding {
  return {
    kind: "webhook",
    url: "https://siem.example.com/tempa",
    host: "siem.example.com",
    secret_name: "audit_webhook_secret",
    has_secret: true,
    enabled: true,
    cursor: 40,
    pending: 0,
    failures: 0,
    last_error: null,
    last_success_at: "2026-11-15T09:58:00Z",
    next_attempt_at: null,
    updated_by: "owner@example.com",
    updated_at: "2026-11-14T09:00:00Z",
    ...overrides,
  };
}

describe("the destination URL (as tempa-api checks it)", () => {
  it("takes an https URL with a host and a path", () => {
    expect(checkDestinationUrl("https://siem.example.com/tempa")).toBeNull();
    expect(checkDestinationUrl("https://otel.example.com:443/v1/logs")).toBeNull();
  });

  it("refuses what tempa-api refuses, with its reason", () => {
    expect(checkDestinationUrl("")).toBe("A destination URL is 1 to 2048 characters without spaces.");
    expect(checkDestinationUrl(" https://siem.example.com")).toContain("without spaces");
    expect(checkDestinationUrl("http://siem.example.com")).toBe("A destination URL is https://.");
    expect(checkDestinationUrl("https://user:pw@siem.example.com")).toBe(
      "No credentials in the URL: store them as the destination's secret.",
    );
    expect(checkDestinationUrl("https://siem.example.com/?token=x")).toContain("no query string");
    expect(checkDestinationUrl("https://siem.example.com/#x")).toContain("no query string");
    expect(checkDestinationUrl("https://siem.example.com:8443/")).toContain("port 443");
    expect(checkDestinationUrl("https://[bad")).toBe("Not a valid URL (check the host and port).");
    expect(checkDestinationUrl(`https://siem.example.com/${"a".repeat(2048)}`)).toContain("1 to 2048");
  });
});

describe("the OTLP headers", () => {
  it("reads one `Name: value` per line, skipping blank lines", () => {
    expect(parseHeaders("Authorization: Bearer abc\n\nX-API-Key:  k1 \n")).toEqual({
      headers: { Authorization: "Bearer abc", "X-API-Key": "k1" },
    });
  });

  it("refuses a line without a colon, a bad name, an empty value, a duplicate and too many", () => {
    expect(parseHeaders("Authorization Bearer abc")).toEqual({
      error: "Line 1: write each header as Name: value.",
    });
    expect(parseHeaders("Bad Name: x")).toHaveProperty("error");
    expect(parseHeaders("Authorization:   ")).toEqual({
      error: "Line 1: the header Authorization has no value.",
    });
    expect(parseHeaders("X-Key: a\nx-key: b")).toEqual({ error: "Line 2: the header x-key is there twice." });
    const many = Array.from({ length: 21 }, (_, i) => `X-H${i}: v`).join("\n");
    expect(parseHeaders(many)).toEqual({ error: "At most 20 headers." });
    expect(parseHeaders(" \n ")).toEqual({
      error: "Fill in at least one header, such as Authorization: Bearer …",
    });
  });
});

describe("the forwarding status", () => {
  it("is off without a destination", () => {
    expect(forwardingStatus(null, 60, NOW)).toMatchObject({ label: "Off", tone: "neutral" });
  });

  it("is delivering after a recent success, with the entries that wait", () => {
    const status = forwardingStatus(destination({ pending: 3 }), 60, NOW);
    expect(status).toMatchObject({ label: "Delivering", tone: "ok" });
    expect(status.detail).toContain("3 entries wait for the next delivery");
  });

  it("names the error and the next try when deliveries fail", () => {
    const status = forwardingStatus(
      destination({ failures: 2, last_error: "HTTP 503", next_attempt_at: "2026-11-15T10:01:00Z" }),
      60,
      NOW,
    );
    expect(status).toMatchObject({ label: "Failing", tone: "err" });
    expect(status.detail).toContain("2 deliveries failed in a row");
    expect(status.detail).toContain("HTTP 503");
    expect(status.detail).toContain("Next try in 1 minute.");
  });

  it("is paused when delivery is off, and waiting before the first delivery", () => {
    expect(forwardingStatus(destination({ enabled: false }), 60, NOW)).toMatchObject({
      label: "Paused",
      tone: "warn",
    });
    expect(forwardingStatus(destination({ last_success_at: null, pending: 1 }), 60, NOW)).toMatchObject({
      label: "Waiting",
      tone: "neutral",
    });
  });

  it("warns when the secret is gone or the installation turned the job off", () => {
    expect(forwardingStatus(destination({ has_secret: false }), 60, NOW)).toMatchObject({
      label: "Secret missing",
      tone: "err",
    });
    expect(forwardingStatus(destination(), 0, NOW)).toMatchObject({ label: "Not running", tone: "warn" });
  });
});

describe("the forwarding form", () => {
  it("starts from the destination, never with a secret in it", () => {
    expect(forwardingForm(destination())).toEqual({
      kind: "webhook",
      url: "https://siem.example.com/tempa",
      enabled: true,
      start: "keep",
      secret: "",
      headers: "",
    });
    expect(forwardingForm(null)).toMatchObject({ kind: "webhook", url: "", start: "now", secret: "" });
  });

  it("asks for the secret when the kind's secret is not stored yet", () => {
    const form = { ...forwardingForm(null), url: "https://siem.example.com/tempa" };
    expect(forwardingFromForm(form, new Set(), null)).toEqual({
      error: "Fill in the signing secret: it is not stored yet.",
    });
    const otlp = { ...form, kind: "otlp" as const };
    expect(forwardingFromForm(otlp, new Set(), null)).toEqual({
      error: "Fill in the headers to send: they are not stored yet.",
    });
  });

  it("keeps a stored secret when the field is left empty", () => {
    const form = forwardingForm(destination());
    expect(forwardingFromForm(form, new Set(["audit_webhook_secret"]), destination())).toEqual({
      body: { kind: "webhook", url: "https://siem.example.com/tempa", enabled: true },
      secret: null,
    });
  });

  it("stores a new webhook secret of at least 16 characters", () => {
    const form = { ...forwardingForm(null), url: "https://siem.example.com/tempa", secret: "short" };
    expect(forwardingFromForm(form, new Set(), null)).toEqual({
      error: "The signing secret is at least 16 characters (openssl rand -base64 32).",
    });
    const ok = { ...form, secret: "a-long-enough-signing-secret" };
    expect(forwardingFromForm(ok, new Set(), null)).toEqual({
      body: { kind: "webhook", url: "https://siem.example.com/tempa", enabled: true, start: "now" },
      secret: { name: "audit_webhook_secret", value: { value: "a-long-enough-signing-secret" } },
    });
  });

  it("stores the OTLP headers, and refuses a bad URL before anything is sent", () => {
    const form = {
      ...forwardingForm(null),
      kind: "otlp" as const,
      url: "https://otel.example.com/v1/logs",
      headers: "Authorization: Bearer abc",
      start: "beginning" as const,
    };
    expect(forwardingFromForm(form, new Set(), null)).toEqual({
      body: { kind: "otlp", url: "https://otel.example.com/v1/logs", enabled: true, start: "beginning" },
      secret: { name: "audit_otlp_credential", value: { headers: { Authorization: "Bearer abc" } } },
    });
    expect(forwardingFromForm({ ...form, url: "http://otel.example.com" }, new Set(), null)).toEqual({
      error: "A destination URL is https://.",
    });
  });

  it("starts a new destination from the next entry when the form says keep", () => {
    const form = { ...forwardingForm(null), url: "https://siem.example.com/x", start: "keep" as const };
    expect(forwardingFromForm(form, new Set(["audit_webhook_secret"]), null)).toMatchObject({
      body: { start: "now" },
    });
  });
});

describe("what saving does", () => {
  it("names the host, where it starts and that entries name people", () => {
    const effect = saveEffect(
      { kind: "webhook", url: "https://siem.example.com/tempa", enabled: true, start: "beginning" },
      null,
    );
    expect(effect).toContain("siem.example.com");
    expect(effect).toContain("the whole audit log, from its first entry");
    expect(effect).toContain("Audit entries name people");
  });

  it("says when delivery stays paused and when the position is kept", () => {
    const effect = saveEffect(
      { kind: "webhook", url: "https://siem.example.com/tempa", enabled: false },
      destination(),
    );
    expect(effect).toContain("Delivery is paused");
    expect(effect).toContain("where it left off");
  });
});
