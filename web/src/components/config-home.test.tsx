import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CONNECT_REPO_HREF, EDIT_CONFIG_HREF, type ConfigHome } from "@/lib/config-home";
import { ConfigHomeNote, NoConfigYet } from "./config-home";

const MANAGED: ConfigHome = { managed: true, name: null, url: null, files: null };
const OWN_REPO: ConfigHome = {
  managed: false,
  name: "Coa/tempa-config",
  url: "https://github.com/Coa/tempa-config",
  files: { repo: { url: "https://github.com/Coa/tempa-config", branch: "main" }, folder: "" },
};

describe("no configuration published yet", () => {
  it("tells someone who may edit the config the next step: a draft, or a Git repo", () => {
    const html = renderToStaticMarkup(<NoConfigYet canEdit />);
    expect(html).toContain("No configuration published yet");
    expect(html).toContain(`href="${EDIT_CONFIG_HREF}"`);
    expect(html).toContain(`href="${CONNECT_REPO_HREF}"`);
    expect(html).toContain("Start a draft");
  });

  it("is a neutral line for everyone else, with nothing to click", () => {
    const html = renderToStaticMarkup(<NoConfigYet canEdit={false} />);
    expect(html).toContain("No configuration published yet");
    expect(html).toContain("have not published");
    expect(html).not.toContain("href=");
  });
});

describe("where the config is changed, in a page's description", () => {
  it("says a managed tenant's config is changed here, with no repo link", () => {
    const html = renderToStaticMarkup(<ConfigHomeNote home={MANAGED} canEdit />);
    expect(html).toContain("managed in Tempa");
    expect(html).toContain(`href="${EDIT_CONFIG_HREF}"`);
    expect(html).not.toContain("github.com");
  });

  it("links the tenant's own repo, not the installation's", () => {
    const html = renderToStaticMarkup(<ConfigHomeNote home={OWN_REPO} canEdit={false} />);
    expect(html).toContain('href="https://github.com/Coa/tempa-config"');
    expect(html).not.toContain("tempa-config-example");
    expect(html).not.toContain(EDIT_CONFIG_HREF);
  });

  it("says nothing when the home is unknown", () => {
    const unknown: ConfigHome = { managed: false, name: null, url: null, files: null };
    expect(renderToStaticMarkup(<ConfigHomeNote home={unknown} canEdit />)).toBe("");
  });
});
