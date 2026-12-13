import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { parseDoc } from "@/lib/docs";
import { readSecurityPolicy } from "@/lib/docs-source";
import { LegalView, SecurityView, SubProcessorsView } from "./trust-view";

const CONTACT = "https://example.com/contact";

function headingsInOrder(html: string): void {
  expect(html.match(/<h1/g)).toHaveLength(1);
  const levels = [...html.matchAll(/<h([1-6])/g)].map((m) => Number(m[1]));
  levels.forEach((level, i) => {
    if (i > 0) expect(level - levels[i - 1]!).toBeLessThanOrEqual(1);
  });
}

describe("the trust pages (TEMPA-107)", () => {
  it("renders SECURITY.md under the measures, its headings one level down and its internal links as text", async () => {
    const source = await readSecurityPolicy();
    expect(source).not.toBeNull();
    const html = renderToStaticMarkup(<SecurityView policy={parseDoc(source!, 1)} contact={CONTACT} />);
    headingsInOrder(html);
    expect(html).toContain("Tenants kept apart by the database");
    expect(html).toContain('<h2 id="security-policy"');
    expect(html).toContain('id="reporting-a-vulnerability"');
    expect(html).not.toContain("TODO(human)");
    expect(html).not.toContain('href="docs/security');
    expect(html).toContain("threat-model.md");
  });

  it("still says how to report a vulnerability without SECURITY.md", () => {
    const html = renderToStaticMarkup(<SecurityView policy={null} contact={CONTACT} />);
    expect(html).toContain('href="/.well-known/security.txt"');
  });

  it("lists the sub-processors as an accessible table, marked informational", () => {
    const html = renderToStaticMarkup(<SubProcessorsView contact={CONTACT} />);
    headingsInOrder(html);
    expect(html).toContain('scope="row"');
    expect(html).toContain("Scaleway SAS (France)");
    expect(html).toContain("Microsoft Ireland Operations Ltd");
    expect(html).toContain("binding list is part of the data processing agreement");
    expect(html).toMatch(/Version [\d.]+, last changed on \d+ \w+ \d{4}/);
  });

  it("shows the legal documents' status, never their text", () => {
    const html = renderToStaticMarkup(<LegalView contact={CONTACT} />);
    headingsInOrder(html);
    expect(html).toContain("Coming soon");
    expect(html).toContain("Available on request");
    expect(html).toContain(`href="${CONTACT}"`);
    expect(html).not.toMatch(/DRAFT|governing law|liability/i);
  });
});
