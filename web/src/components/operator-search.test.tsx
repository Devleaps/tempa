import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { OperatorSearch } from "@/lib/api-types";
import { OperatorSearchBox } from "./operator-nav";
import { OperatorSearchResults } from "./operator-search";

const FOUND: OperatorSearch = {
  query: "acme",
  tenants: [{ id: "acme", name: "Acme", status: "active" }],
  people: [
    { user_id: "u-1", email: "dev@acme.example", name: "Dana Dev", tenant: "acme", tenant_name: "Acme" },
  ],
  devices: [
    {
      id: "0b0e7c3a-0000-4000-8000-000000000001",
      name: "acme-laptop",
      owner: "dev@acme.example",
      tenant: "acme",
      tenant_name: "Acme",
      last_seen_at: null,
      revoked: true,
    },
  ],
  limit: 20,
  truncated: false,
};

describe("the operators' search (TEMPA-282)", () => {
  it("shows tenants, people and devices, each linking to its tenant's operator page", () => {
    const html = renderToStaticMarkup(<OperatorSearchResults found={FOUND} />);
    expect(html).toContain("Tenants");
    expect(html).toContain("dev@acme.example");
    expect(html).toContain("acme-laptop");
    expect(html).toContain("revoked");
    expect(html.match(/href="\/operator\/tenants\/acme"/g)).toHaveLength(3);
    expect(html).not.toContain("only the first");
  });

  it("says when nothing was found, and when results were cut off", () => {
    const empty = { ...FOUND, tenants: [], people: [], devices: [] };
    expect(renderToStaticMarkup(<OperatorSearchResults found={empty} />)).toContain(
      "Nothing found for &quot;acme&quot;",
    );
    const truncated = renderToStaticMarkup(<OperatorSearchResults found={{ ...FOUND, truncated: true }} />);
    expect(truncated).toContain("only the first 20 are shown");
  });

  it("the box is one GET form to the search page", () => {
    const html = renderToStaticMarkup(<OperatorSearchBox query="acme" />);
    expect(html).toContain('action="/operator/search"');
    expect(html).toContain('name="q"');
    expect(html).toContain('value="acme"');
    expect(html).toContain('minLength="2"');
  });
});
