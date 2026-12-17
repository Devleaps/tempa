import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ExportButton, ExportDialog } from "./export-button";

const noop = () => undefined;
const ACTION = "/api/operator/tenants/acme/export";

describe("Export behind a confirmation (TEMPA-282)", () => {
  it("the button only opens the confirmation: no form posts the export", () => {
    const html = renderToStaticMarkup(<ExportButton action={ACTION} subject="acme" />);
    expect(html).toContain('aria-label="Export all data of acme"');
    expect(html).toContain('type="button"');
    expect(html).not.toContain(`action="${ACTION}"`);
    expect(html).not.toContain('type="submit"');
  });

  it("the open confirmation names what the file holds and starts the download", () => {
    const html = renderToStaticMarkup(<ExportDialog open onClose={noop} action={ACTION} subject="acme" />);
    expect(html).toContain("Export all data of acme?");
    expect(html).toContain("e-mail address");
    expect(html).toContain("audit log");
    expect(html).toContain("Secrets, tokens and telemetry are left out");
    expect(html).toContain(`action="${ACTION}"`);
    expect(html).toContain('method="post"');
    expect(html).toContain("Download the export");
  });

  it("a closed confirmation holds no form", () => {
    const html = renderToStaticMarkup(
      <ExportDialog open={false} onClose={noop} action={ACTION} subject="acme" />,
    );
    expect(html).not.toContain(`action="${ACTION}"`);
  });
});
