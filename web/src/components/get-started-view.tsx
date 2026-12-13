import Link from "next/link";
import type { ReactNode } from "react";
import {
  CHECK_COMMANDS,
  INSTALL_DOCS,
  loginCommand,
  prerequisites,
  terminalLogin,
  type HarnessGuide,
} from "@/lib/get-started";
import { CopyButton } from "./copy-button";
import { Badge, Card, Mono } from "./ui";

const link = "text-fg underline underline-offset-2 hover:text-accent";

/** Text with `code` in backticks, the code set in mono. */
export function Inline({ text }: { text: string }) {
  return <>{text.split("`").map((part, i) => (i % 2 ? <Mono key={i}>{part}</Mono> : part))}</>;
}

/** One command per line, each with its own copy button. */
export function Commands({ lines, label }: { lines: string[]; label: string }) {
  return (
    <ul aria-label={label} className="mt-2 flex flex-col gap-1.5">
      {lines.map((line) => (
        <li key={line} className="flex items-start gap-2 rounded-md border border-line bg-bg py-1 pr-1 pl-3">
          <pre className="min-w-0 flex-1 overflow-x-auto py-1 font-mono text-[12.5px] leading-5 text-fg">
            <code>{line}</code>
          </pre>
          <CopyButton text={line} label={line} />
        </li>
      ))}
    </ul>
  );
}

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <li className="flex flex-col gap-1">
      <h3 className="text-sm font-semibold text-fg">
        {n}. {title}
      </h3>
      <div className="text-sm text-fg-muted">{children}</div>
    </li>
  );
}

function Notes({ items }: { items: string[] }) {
  return (
    <ul className="mt-2 flex list-disc flex-col gap-1 pl-5">
      {items.map((item) => (
        <li key={item}>
          <Inline text={item} />
        </li>
      ))}
    </ul>
  );
}

function LoginStep({ guide, tenant, tenantName }: Context & { guide: HarnessGuide }) {
  const lines = [loginCommand(guide.login, tenant)];
  return (
    <Step n={3} title="Log in">
      <p>
        Run this <Inline text={guide.loginWhere} />:
      </p>
      <Commands lines={lines} label={`Log in for ${guide.name}`} />
      {guide.id === "claude-code" ? (
        <>
          <p className="mt-2">
            Or in a terminal, with the <Mono>tempa</Mono> CLI on your PATH:
          </p>
          <Commands lines={[terminalLogin(tenant)]} label="Log in from a terminal" />
        </>
      ) : null}
      <p className="mt-2">
        Your browser opens on Tempa&apos;s device page with a code. Sign in with one of the ways your company
        allows: your work account with Microsoft, Google or GitHub, or a sign-in link Tempa sends to your
        e-mail address. Then confirm the code. One login serves every harness on the laptop.
      </p>
      {tenant ? (
        <p className="mt-2">
          You work in {tenantName ?? tenant} (<Mono>{tenant}</Mono>) here, not in the tenant you signed in
          with, so the command names it with <Mono>--tenant {tenant}</Mono>: the device page names it before
          you sign in. Without <Mono>--tenant</Mono> the device logs in to your sign-in&apos;s own tenant.
        </p>
      ) : null}
    </Step>
  );
}

function CheckStep({ guide, tenantName }: Context & { guide: HarnessGuide }) {
  return (
    <Step n={4} title="Check it works">
      <Notes items={guide.check} />
      <p className="mt-2">The first message of a session names the profile that applies, for example:</p>
      <pre className="mt-2 overflow-x-auto rounded-md border border-dashed border-line px-3 py-2 font-mono text-[12.5px] leading-5 whitespace-pre-wrap text-fg-muted">
        {`Tempa profile for <your team> (${tenantName ?? "<your company>"}), config <version>, signed, valid until <date>.`}
      </pre>
      <p className="mt-2">
        With <Mono>tempa</Mono> in your terminal: <Mono>tempa status</Mono> shows the endpoint, your user,
        tenant and login state; <Mono>tempa doctor</Mono> checks the install, and every failed check comes
        with a one-line fix.
      </p>
      <Commands lines={[...CHECK_COMMANDS]} label={`Check Tempa for ${guide.name}`} />
    </Step>
  );
}

function HarnessSection({ guide, ...context }: Context & { guide: HarnessGuide }) {
  return (
    <Card
      id={guide.id}
      title={
        <span className="flex flex-wrap items-center gap-2">
          {guide.name}
          <Badge tone={guide.supported ? "ok" : "neutral"}>{guide.supported ? "supported" : "planned"}</Badge>
        </span>
      }
      className="scroll-mt-6"
    >
      {guide.supported ? (
        <>
          <ol className="flex flex-col gap-5">
            <Step n={1} title="What you need">
              <Notes items={prerequisites(guide)} />
            </Step>
            <Step n={2} title="Install">
              <p>In a terminal:</p>
              <Commands lines={guide.install} label={`Install Tempa for ${guide.name}`} />
              <Notes items={guide.installNotes} />
            </Step>
            <LoginStep guide={guide} {...context} />
            <CheckStep guide={guide} {...context} />
          </ol>
          <p className="mt-5 text-sm">
            <Link href={guide.docs} className={link}>
              The full guide for {guide.name}
            </Link>
            , with updates and troubleshooting.
          </p>
        </>
      ) : (
        <p className="text-sm text-fg-muted">
          Tempa does not support {guide.name} yet, so there is nothing to install here.
        </p>
      )}
    </Card>
  );
}

interface Context {
  /** The tenant to name in the login (`loginTenant`), or null for the sign-in's own. */
  tenant: string | null;
  /** The current tenant's name, when the API said. */
  tenantName: string | null;
}

/**
 * The Get started page: per harness what you need, the install and login commands (each with a copy button)
 * and how to check it works. Built from docs/install.md; the support level is the capability matrix's.
 */
export function GetStartedView({
  guides,
  tenant,
  tenantName,
}: {
  guides: HarnessGuide[];
  tenant: string | null;
  tenantName: string | null;
}) {
  const context: Context = { tenant, tenantName };
  return (
    <div className="flex flex-col gap-4">
      <Card title="How it works">
        <p className="text-sm text-fg-muted">
          Tempa brings your company&apos;s standards, skills, guardrails and shared context into the coding
          agent you already use. Install the plugin for your harness, log in once, and start a session in a
          repo: about two minutes. With the <Mono>tempa</Mono> CLI already in your terminal,{" "}
          <Mono>tempa setup</Mono> finds the harnesses on your machine and prints the install commands below
          for each; <Mono>tempa setup --yes</Mono> runs them.
        </p>
        <nav aria-label="Harnesses" className="mt-4 flex flex-wrap gap-2">
          {guides.map((guide) => (
            <a
              key={guide.id}
              href={`#${guide.id}`}
              className="rounded-full border border-line-strong px-3 py-1 text-xs text-fg-muted hover:text-fg"
            >
              {guide.name}
              {guide.supported ? "" : " (planned)"}
            </a>
          ))}
        </nav>
      </Card>
      {guides.map((guide) => (
        <HarnessSection key={guide.id} guide={guide} {...context} />
      ))}
      <p className="text-sm text-fg-muted">
        Everything above, and more (Windows, updates, removing Tempa):{" "}
        <Link href={INSTALL_DOCS} className={link}>
          the install guide
        </Link>
        .
      </p>
    </div>
  );
}
