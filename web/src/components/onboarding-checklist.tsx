"use client";

import { useMutation } from "@tanstack/react-query";
import { Check, Circle } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useState } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { Onboarding, OnboardingStep } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { CONNECT_REPO_HREF, EDIT_CONFIG_HREF } from "@/lib/config-home";
import { GET_STARTED_HREF } from "@/lib/nav";
import { REFRESH_SECONDS, installPathNote, nextStep, progressLabel, refreshes } from "@/lib/onboarding";
import { AutoRefresh } from "./auto-refresh";
import { Badge, Card, Mono, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

/** Where the domain join is set up (TEMPA-065): the sign-in settings. */
const DOMAINS_HREF = "/settings/sign-in";

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

function TextLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link href={href} className="text-fg underline-offset-2 hover:underline">
      {children}
    </Link>
  );
}

function Commands({ lines, label }: { lines: string[]; label: string }) {
  return (
    <pre
      aria-label={label}
      className="mt-2 overflow-x-auto rounded-md border border-line bg-bg px-3 py-2 font-mono text-[12.5px] leading-5 text-fg"
    >
      {lines.join("\n")}
    </pre>
  );
}

function InstallBody({ step, onboarding }: { step: OnboardingStep; onboarding: Onboarding }) {
  const note = installPathNote(onboarding);
  const [inHarness, ...terminal] = step.login ?? [];
  return (
    <>
      <p className="mt-1 text-sm text-fg-muted">
        With the <Mono>tempa</Mono> CLI in your terminal, <Mono>tempa setup</Mono> finds your harnesses and
        prints these commands; <Mono>tempa setup --yes</Mono> runs them. Without it, run the commands for your
        harness:
      </p>
      <div className="mt-2 grid grid-cols-1 gap-3 md:grid-cols-2">
        {(step.harnesses ?? []).map((h) => (
          <div key={h.id}>
            <p className="text-xs font-medium text-fg">{h.name}</p>
            <Commands lines={h.commands} label={`Install Tempa for ${h.name}`} />
            {h.next ? <p className="mt-1 text-xs text-fg-muted">{h.next}</p> : null}
          </div>
        ))}
      </div>
      {note ? <p className="mt-2 text-xs text-fg-subtle">{note}</p> : null}
      <p className="mt-2 text-sm text-fg-muted">
        Then log in once: in Claude Code run <Mono>{inHarness ?? "/tempa:login"}</Mono>, or in a terminal{" "}
        {terminal.map((c) => (
          <Mono key={c}>{c}</Mono>
        ))}
        . Every harness on the laptop uses that login. Each step per harness is on{" "}
        <TextLink href={step.link ?? GET_STARTED_HREF}>Get started</TextLink>: send your developers there
        later.
      </p>
    </>
  );
}

function StepBody({ step, onboarding }: { step: OnboardingStep; onboarding: Onboarding }) {
  switch (step.id) {
    case "install_and_login":
      return <InstallBody step={step} onboarding={onboarding} />;
    case "first_decision":
      return (
        <p className="mt-1 text-sm text-fg-muted">
          Open a repo in your harness and let the agent run a shell command. It shows here within seconds, and
          on the <TextLink href={step.link ?? "/insights"}>dashboard</TextLink>.
        </p>
      );
    case "own_baseline":
      return (
        <p className="mt-1 text-sm text-fg-muted">
          {step.packs?.length ? `Subscribed: ${step.packs.join(", ")}. ` : ""}
          Add a starter pack from the <TextLink href={step.link ?? "/catalogue/library"}>library</TextLink>,
          or add a standard in <TextLink href={EDIT_CONFIG_HREF}>a draft</TextLink> and publish it. Or{" "}
          <TextLink href={CONNECT_REPO_HREF}>connect a Git repo</TextLink> and Tempa publishes its branch.
        </p>
      );
    case "add_teams":
      return (
        <p className="mt-1 text-sm text-fg-muted">
          On the <TextLink href={step.link ?? "/teams"}>tree</TextLink>, choose Add a team under your
          organisation and give it its repos.
        </p>
      );
    case "invite_developers":
      return (
        <p className="mt-1 text-sm text-fg-muted">
          Invite them on <TextLink href={step.link ?? "/people"}>People</TextLink>, or verify your
          company&apos;s e-mail domain in the <TextLink href={DOMAINS_HREF}>sign-in settings</TextLink> so
          colleagues can join.
        </p>
      );
    case "choose_plan":
      // Only where a module brings plans; the page is the module's, so only the link tempa-api gives.
      return step.link ? (
        <p className="mt-1 text-sm text-fg-muted">
          Compare the plans and subscribe on <TextLink href={step.link}>Plan and billing</TextLink>.
        </p>
      ) : null;
    default:
      // A step a newer tempa-api added: its own link.
      return step.link ? (
        <p className="mt-1 text-sm text-fg-muted">
          <TextLink href={step.link}>Open it</TextLink>
        </p>
      ) : null;
  }
}

/**
 * The first-run checklist (TEMPA-106, TEMPA-255) for the tenant's platform owners: Tempa on your own laptop and
 * its first decision first, then the baseline, the teams, the developers and the plan, each done or not as
 * tempa-api derives it, with where to do it. While open and not complete it re-reads the page every few
 * seconds, so the first decision shows up live. "Hide" puts it away for the whole tenant; "Show the
 * checklist" brings it back.
 */
export function OnboardingChecklist({ initial }: { initial: Onboarding }) {
  // The answer to Hide or Show, until the page's next read (a refresh) brings a newer one.
  const [answered, setAnswered] = useState<{ from: Onboarding; value: Onboarding } | null>(null);
  const onboarding = answered?.from === initial ? answered.value : initial;
  const toggle = useMutation({
    mutationFn: (dismissed: boolean) => api.updateOnboarding(dismissed),
    onSuccess: (value) => setAnswered({ from: initial, value }),
  });

  if (onboarding.dismissed) {
    return (
      <p className="mb-4 text-xs text-fg-subtle">
        The first-run checklist is hidden for this tenant.{" "}
        <button
          type="button"
          className="text-fg underline-offset-2 hover:underline"
          disabled={toggle.isPending}
          onClick={() => toggle.mutate(false)}
        >
          Show the checklist
        </button>
      </p>
    );
  }

  const next = nextStep(onboarding);
  return (
    <Card
      title="Get started"
      description={`Start on your own laptop: your first guardrail decision in about ten minutes, then bring in your team. ${progressLabel(onboarding)}.`}
      actions={
        <button
          type="button"
          className={secondaryButtonClass}
          disabled={toggle.isPending}
          onClick={() => toggle.mutate(true)}
        >
          Hide
        </button>
      }
      className="mb-6"
    >
      {refreshes(onboarding) ? <AutoRefresh seconds={REFRESH_SECONDS} /> : null}
      <ol className="flex flex-col gap-4">
        {onboarding.steps.map((step, index) => (
          <li key={step.id} className="flex gap-3" aria-current={step.id === next?.id ? "step" : undefined}>
            <span className="mt-0.5 shrink-0" aria-hidden>
              {step.done ? (
                <Check className="size-4 text-ok" />
              ) : (
                <Circle className="size-4 text-fg-subtle" />
              )}
            </span>
            <div className="min-w-0 flex-1">
              <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-fg">
                {index + 1}. {step.title}
                <Badge tone={step.done ? "ok" : step.id === next?.id ? "strong" : "neutral"}>
                  {step.done ? "done" : step.id === next?.id ? "next" : "to do"}
                </Badge>
              </p>
              <p
                className="text-xs text-fg-muted"
                aria-live={step.id === "first_decision" ? "polite" : undefined}
              >
                {step.detail}
              </p>
              {step.done ? null : <StepBody step={step} onboarding={onboarding} />}
            </div>
          </li>
        ))}
      </ol>
      {toggle.error ? (
        <p role="alert" className="mt-3 text-sm text-err">
          {message(toggle.error)}
        </p>
      ) : null}
    </Card>
  );
}
