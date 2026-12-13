import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { Onboarding, OnboardingStep } from "@/lib/api-types";
import { CONNECT_REPO_HREF, EDIT_CONFIG_HREF } from "@/lib/config-home";
import { NoConfigYet } from "./config-home";
import { OnboardingChecklist } from "./onboarding-checklist";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: () => undefined }) }));

const step = (
  id: OnboardingStep["id"],
  link: string,
  over: Partial<OnboardingStep> = {},
): OnboardingStep => ({
  id,
  title: id,
  done: false,
  detail: `${id} detail.`,
  link,
  ...over,
});

const ONBOARDING: Onboarding = {
  tenant: "acme",
  install_path: "private-plugin-repos",
  steps: [
    step("install_and_login", "/get-started", {
      title: "Install Tempa and log in on your laptop",
      done: true,
      detail: "Connected: Claude Code. 1 device logged in.",
      harnesses: [
        {
          id: "claude-code",
          name: "Claude Code",
          support: "supported",
          commands: [
            "claude plugin marketplace add Devleaps/tempa-claude-code",
            "claude plugin install tempa@devleaps",
          ],
          next: null,
        },
      ],
      commands: ["tempa setup", "tempa setup --yes"],
      login: ["/tempa:login", "tempa login --endpoint https://tempa.example.com --tenant acme"],
    }),
    step("first_decision", "/dashboard", { title: "See your first decision" }),
    step("own_baseline", "/library", { title: "Make the baseline your own" }),
    step("add_teams", "/tree", { title: "Add your teams" }),
    step("invite_developers", "/people", { title: "Invite your developers" }),
    step("choose_plan", "/settings/plan", { title: "Choose a plan" }),
  ],
  done: 1,
  total: 6,
  complete: false,
  dismissed: false,
  dismissed_at: null,
  dismissed_by: null,
};

function render(onboarding: Onboarding): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <OnboardingChecklist initial={onboarding} />
    </QueryClientProvider>,
  );
}

const notInstalled: Onboarding = {
  ...ONBOARDING,
  done: 0,
  steps: ONBOARDING.steps.map((s) => (s.id === "install_and_login" ? { ...s, done: false } : s)),
};

describe("the first-run checklist (TEMPA-106, TEMPA-255)", () => {
  it("shows the six steps in tempa-api's order, your own laptop first", () => {
    const html = render(ONBOARDING);
    expect(html).toContain("1 of 6 done");
    const titles = ONBOARDING.steps.map((s) => `${ONBOARDING.steps.indexOf(s) + 1}. ${s.title}`);
    const at = titles.map((t) => html.indexOf(t));
    expect(at.every((i) => i >= 0)).toBe(true);
    expect([...at].sort((a, b) => a - b)).toEqual(at);
    // The first step not done is the next one.
    expect(html).toContain('aria-current="step"');
    expect(html.indexOf('aria-current="step"')).toBeLessThan(html.indexOf("2. See your first decision"));
  });

  it("links every step that is still to do to where it is done", () => {
    const html = render(ONBOARDING);
    for (const href of ["/dashboard", "/library", "/tree", "/people", "/settings/plan"]) {
      expect(html).toContain(`href="${href}"`);
    }
  });

  it("shows the install commands and the login while the laptop is not set up", () => {
    const html = render(notInstalled);
    expect(html).toContain("claude plugin install tempa@devleaps");
    expect(html).toContain("tempa login --endpoint https://tempa.example.com --tenant acme");
    expect(html).toContain("plugin repositories on GitHub are private");
    expect(html).toContain('href="/get-started"');
    // A done step shows no instructions.
    const installed = render(ONBOARDING);
    expect(installed).toContain("Connected: Claude Code. 1 device logged in.");
    expect(installed).not.toContain("tempa login --endpoint");
    expect(installed).not.toContain('href="/get-started"');
  });

  it("holds what the separate no-config box said: a draft, or a Git repo", () => {
    const html = render(ONBOARDING);
    expect(html).toContain(`href="${EDIT_CONFIG_HREF}"`);
    expect(html).toContain(`href="${CONNECT_REPO_HREF}"`);
    expect(renderToStaticMarkup(<NoConfigYet canEdit />)).toContain(`href="${CONNECT_REPO_HREF}"`);
  });

  it("is a one-line way back once dismissed", () => {
    const html = render({ ...ONBOARDING, dismissed: true });
    expect(html).toContain("Show the checklist");
    expect(html).not.toContain("claude plugin install");
  });
});
