import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ContactContent, type ContactPageState } from "./contact-form";

const STATE: ContactPageState = {
  open: true,
  sent: false,
  error: null,
  kind: "demo",
  requestId: "6f1c2c56-8f43-4c4b-9a35-1a3f1c0b2a11",
  contact: "https://example.com/contact",
};

function render(state: Partial<ContactPageState> = {}): string {
  return renderToStaticMarkup(<ContactContent state={{ ...STATE, ...state }} />);
}

describe("the contact page (TEMPA-109)", () => {
  it("posts the form to this app, with a request id, labelled fields and a hidden honeypot", () => {
    const html = render();
    expect(html).toContain('action="/api/contact"');
    expect(html).toContain('method="post"');
    expect(html).toContain(`name="request_id" value="${STATE.requestId}"`);
    for (const id of [
      "contact-name",
      "contact-email",
      "contact-company",
      "contact-role",
      "contact-team",
      "contact-message",
    ]) {
      expect(html).toContain(`for="${id}"`);
      expect(html).toContain(`id="${id}"`);
    }
    expect(html).toMatch(/<div class="hidden" aria-hidden="true">.*tabindex="-1"[^>]*name="website"/);
    expect(html.match(/<h1/g)).toHaveLength(1);
  });

  it("preselects the kind a link asked for", () => {
    expect(render({ kind: "enterprise" })).toMatch(/checked="" value="enterprise"/);
    expect(render({ kind: "enterprise" })).not.toMatch(/checked="" value="demo"/);
  });

  it("hides the form behind the contact link while it is off", () => {
    const html = render({ open: false });
    expect(html).not.toContain("<form");
    expect(html).toContain('href="https://example.com/contact"');
  });

  it("thanks the visitor after a submit and shows no form", () => {
    const html = render({ sent: true });
    expect(html).toContain('role="status"');
    expect(html).not.toContain("<form");
  });

  it("explains an error by its code only", () => {
    expect(render({ error: "rate_limited" })).toContain("try again in a minute");
    expect(render({ error: "<script>" })).toContain("could not be delivered");
    expect(render({ error: "<script>" })).not.toContain("<script>");
  });

  it("offers devleaps.nl's contact options: e-mail, WhatsApp, Signal and LinkedIn", () => {
    for (const html of [render(), render({ open: false })]) {
      expect(html).toContain('href="mailto:hello@devleaps.nl"');
      expect(html).toContain('href="https://wa.me/31612264319"');
      expect(html).toContain('href="https://signal.me/#p/+31612264319"');
      expect(html).toContain('href="https://www.linkedin.com/company/devleaps"');
      expect(html).toContain('target="_blank" rel="noopener noreferrer"');
      expect(html).toContain("Bijlmermeerstraat 18A · 2131 HG Hoofddorp · NL");
      expect(html).not.toContain("KvK");
    }
    // The default contact link is that same e-mail address, so it is not shown twice.
    expect(render({ contact: "mailto:hello@devleaps.nl" }).match(/mailto:hello@devleaps\.nl/g)).toHaveLength(
      1,
    );
  });

  it("promises no automatic e-mail and no tracking", () => {
    const html = render();
    expect(html).toContain("We do not send automatic e-mails");
    expect(html).toContain("no cookies, no tracking");
  });
});
