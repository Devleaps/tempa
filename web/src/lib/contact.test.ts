import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import { contactOutcome, contactRequest, isContactKind, submitContact } from "./contact";

const ID = "6f1c2c56-8f43-4c4b-9a35-1a3f1c0b2a11";

function fields(values: Record<string, string> = {}): FormData {
  const form = new FormData();
  const all = {
    request_id: ID,
    kind: "demo",
    name: " Ada Example ",
    email: "ada@example.com",
    company: "Example BV",
    role: "",
    team_size: "51-200",
    message: "Hello",
    website: "",
    ...values,
  };
  for (const [key, value] of Object.entries(all)) form.set(key, value);
  return form;
}

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("the contact form (TEMPA-109)", () => {
  it("reads the form into tempa-api's request", () => {
    expect(contactRequest(fields())).toEqual({
      request_id: ID,
      kind: "demo",
      name: "Ada Example",
      email: "ada@example.com",
      company: "Example BV",
      role: "",
      team_size: "51-200",
      message: "Hello",
      website: "",
    });
    expect(contactRequest(fields({ team_size: "" }))?.team_size).toBeNull();
  });

  it("refuses a form without what is required, before asking tempa-api", () => {
    for (const missing of ["name", "email", "company", "request_id"]) {
      expect(contactRequest(fields({ [missing]: "  " })), missing).toBeNull();
    }
    expect(contactRequest(fields({ kind: "sales" }))).toBeNull();
    expect(contactRequest(fields({ team_size: "lots" }))).toBeNull();
  });

  it("knows the kinds a link may preselect", () => {
    expect(isContactKind("enterprise")).toBe(true);
    expect(isContactKind("<script>")).toBe(false);
  });

  it("words tempa-api's answer as the page's outcome, never with the visitor's data", () => {
    expect(contactOutcome(null)).toEqual({ sent: "1" });
    expect(contactOutcome(new ApiError("submitContact", 422, "x"))).toEqual({ error: "invalid" });
    expect(contactOutcome(new ApiError("submitContact", 429, "x"))).toEqual({ error: "rate_limited" });
    expect(contactOutcome(new ApiError("submitContact", 503, "x"))).toEqual({ error: "unavailable" });
    expect(contactOutcome(new ApiError("submitContact", 502, "x"))).toEqual({ error: "failed" });
    expect(contactOutcome(new Error("boom"))).toEqual({ error: "failed" });
  });

  it("forwards the request with the visitor's X-Forwarded-For and nothing else of theirs", async () => {
    vi.stubEnv("TEMPA_API_URL", "http://api.test");
    const fetchImpl = vi.fn<typeof fetch>(async () => Response.json({ received: true }, { status: 202 }));
    await submitContact(contactRequest(fields())!, "198.51.100.7", fetchImpl);
    const [url, init] = fetchImpl.mock.calls[0]!;
    expect(String(url)).toBe("http://api.test/v1/contact");
    expect(init?.method).toBe("POST");
    const headers = init?.headers as Record<string, string>;
    expect(headers["x-forwarded-for"]).toBe("198.51.100.7");
    expect(headers.authorization).toBeUndefined();
    expect(headers.cookie).toBeUndefined();
    expect(JSON.parse(String(init?.body))).toMatchObject({ email: "ada@example.com", website: "" });
  });
});
