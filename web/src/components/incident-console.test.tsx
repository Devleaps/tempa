import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { NewIncident } from "@/lib/api-types";
import {
  IncidentPreview,
  NewIncidentConfirm,
  NewIncidentForm,
  UpdateConfirmActions,
} from "./incident-console";
import { QueryProvider } from "./query-provider";

const noop = () => undefined;
const CATALOGUE = { api: "API", web: "Admin console" };
const INCIDENT: NewIncident = {
  title: "Slow policy decisions",
  severity: "sev2",
  components: ["api"],
  message: "Decisions take longer than usual. We are looking into it.",
};

describe("an incident goes public only after its preview (TEMPA-282)", () => {
  it("the form's only submit builds the preview; nothing on it publishes", () => {
    const html = renderToStaticMarkup(
      <QueryProvider>
        <NewIncidentForm catalogue={CATALOGUE} onDone={noop} />
      </QueryProvider>,
    );
    expect(html).toContain(">Preview<");
    expect(html).not.toContain("Publish on the status page");
    expect(html).not.toContain("Post on the status page");
    expect(html).toContain("once you confirm the preview");
  });

  it("the confirmation shows what customers will read, with the component names, and publishes", () => {
    const html = renderToStaticMarkup(
      <NewIncidentConfirm
        incident={INCIDENT}
        catalogue={CATALOGUE}
        pending={false}
        error={null}
        onEdit={noop}
        onPublish={noop}
      />,
    );
    expect(html).toContain("Publish this incident?");
    expect(html).toContain("Slow policy decisions");
    expect(html).toContain("API");
    expect(html).toContain("Decisions take longer than usual.");
    expect(html).toContain("public status page as soon as you publish it");
    expect(html).toContain("Publish on the status page");
    expect(html).toContain(">Edit<");
  });

  it("no confirmation is open before a preview is asked for", () => {
    const html = renderToStaticMarkup(
      <NewIncidentConfirm
        incident={null}
        catalogue={CATALOGUE}
        pending={false}
        error={null}
        onEdit={noop}
        onPublish={noop}
      />,
    );
    expect(html).not.toContain("Publish on the status page");
  });

  it("an update's preview shows its new status, and its own publish button", () => {
    const preview = renderToStaticMarkup(
      <IncidentPreview
        title="Slow policy decisions"
        severity="sev2"
        components={["api"]}
        status="resolved"
        message="Back to normal."
      />,
    );
    expect(preview).toContain("Resolved");
    expect(preview).toContain("Back to normal.");
    const actions = renderToStaticMarkup(
      <UpdateConfirmActions pending={false} onEdit={noop} onPublish={noop} />,
    );
    expect(actions).toContain("Publish update");
    expect(actions).not.toContain('type="submit"');
  });
});
