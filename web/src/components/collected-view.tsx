import Link from "next/link";
import {
  CONTENT_CLI_NOTE,
  CONTENT_RULE,
  FIELD_GROUPS,
  KEPT_LABELS,
  OUTSIDE_TELEMETRY,
  PER_PERSON,
  RETENTION,
  RETENTION_RULES,
  planRetention,
  type FieldGroup,
  type Point,
} from "@/lib/collected";
import { Badge, Mono } from "./ui";

/**
 * The public page "What Tempa collects" (TEMPA-292): the same for every organisation, from `collected.json`.
 * Server-rendered and static: it reads no tenant's data and needs no sign-in.
 */

const th = "border-b border-line px-4 py-2 text-left align-top text-xs font-medium text-fg-muted";
const td = "border-b border-line px-4 py-2 align-top text-sm text-fg-muted";

function Points({ points }: { points: Point[] }) {
  return (
    <ul className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
      {points.map((point) => (
        <li key={point.title} className="rounded-lg border border-line bg-bg-elev p-5">
          <h3 className="font-medium text-fg">{point.title}</h3>
          <p className="mt-1 text-sm text-fg-muted">{point.body}</p>
        </li>
      ))}
    </ul>
  );
}

function Group({ group }: { group: FieldGroup }) {
  const id = `fields-${group.id}`;
  return (
    <section aria-labelledby={id} className="mt-8">
      <div className="flex flex-wrap items-center gap-2">
        <h3 id={id} className="font-medium text-fg">
          {group.title}
        </h3>
        <Badge tone={group.kept === "always" ? "neutral" : "ok"}>{KEPT_LABELS[group.kept]}</Badge>
      </div>
      <p className="mt-1 max-w-3xl text-sm text-fg-muted">{group.summary}</p>
      <div className="mt-3 overflow-x-auto rounded-lg border border-line bg-bg-elev">
        <table className="w-full min-w-[28rem] border-collapse">
          <thead>
            <tr>
              <th scope="col" className={th}>
                Field
              </th>
              <th scope="col" className={th}>
                What it holds
              </th>
            </tr>
          </thead>
          <tbody>
            {group.fields.map((field) => (
              <tr key={field.key}>
                <th scope="row" className={`${td} font-normal text-fg`}>
                  <Mono className="break-all">{field.key}</Mono>
                </th>
                <td className={td}>{field.what}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** "See also A, B and C.": the other trust pages this build serves, or nothing without any. */
function SeeAlso({ pages }: { pages: readonly { href: string; label: string }[] }) {
  if (!pages.length) return null;
  return (
    <>
      {" "}
      See also{" "}
      {pages.map((page, i) => (
        <span key={page.href}>
          {i === 0 ? "" : i === pages.length - 1 ? " and " : ", "}
          <Link href={page.href} className="text-fg underline underline-offset-2">
            {page.label}
          </Link>
        </span>
      ))}
      .
    </>
  );
}

/** `related`: the other trust pages, the core's and the modules' (`trustPages()` without this one). */
export function CollectedView({
  contact,
  related = [],
}: {
  contact: string;
  related?: readonly { href: string; label: string }[];
}) {
  return (
    <article className="mx-auto w-full max-w-4xl px-4 py-12 md:py-16">
      <p className="tempa-eyebrow">Trust</p>
      <h1 className="mt-2 font-display text-3xl font-semibold text-fg md:text-4xl">What Tempa collects</h1>
      <p className="mt-4 max-w-3xl text-lg text-fg-muted">
        What Tempa records about developers&apos; use of AI coding agents, what it keeps out, and for how
        long. This page is the same for every organisation and shows none of their data.
      </p>

      <section aria-labelledby="short" className="mt-10">
        <h2 id="short" className="font-display text-xl font-semibold text-fg">
          In short
        </h2>
        <ul className="mt-4 list-disc space-y-2 pl-5 text-fg-muted">
          <li>
            Tempa records what developers&apos; coding agents and its own hooks report: sessions, models,
            token counts and costs, which tools ran, what Tempa decided, and the key of the issue being worked
            on.
          </li>
          <li>
            E-mail addresses, account ids, computer names and repository addresses are replaced by a code on
            arrival.
          </li>
          <li>{CONTENT_RULE}</li>
          <li>
            Rows are kept {RETENTION.events_days} days by default, totals {RETENTION.aggregates_days} days,
            and never longer than the plan allows.
          </li>
          <li>Dashboards count per team. Only a work board you switch on names people.</li>
        </ul>
        <p role="note" className="mt-4 max-w-3xl rounded-lg border border-warn/40 bg-bg-elev p-4 text-sm">
          {CONTENT_CLI_NOTE}
        </p>
      </section>

      <section aria-labelledby="fields" className="mt-12">
        <h2 id="fields" className="font-display text-xl font-semibold text-fg">
          Every field
        </h2>
        <p className="mt-2 max-w-3xl text-fg-muted">
          Each row also has its time and the name of its event or measure. Tempa keeps only the fields below
          and drops any other field on arrival. If a new version of a coding agent adds a field, Tempa drops
          it and counts only its name, not its value, until the field is reviewed and listed here.
        </p>
        {FIELD_GROUPS.map((group) => (
          <Group key={group.id} group={group} />
        ))}
      </section>

      <section aria-labelledby="how-long" className="mt-12">
        <h2 id="how-long" className="font-display text-xl font-semibold text-fg">
          How long
        </h2>
        <ul className="mt-4 list-disc space-y-2 pl-5 text-fg-muted">
          {RETENTION_RULES.map((rule) => (
            <li key={rule}>{rule}</li>
          ))}
        </ul>
        <h3 className="mt-6 font-medium text-fg">The most each plan keeps</h3>
        <ul className="mt-2 list-disc pl-5 text-fg-muted">
          {RETENTION.plans.map((plan) => (
            <li key={plan.id}>{planRetention(plan)}</li>
          ))}
        </ul>
      </section>

      <section aria-labelledby="per-person" className="mt-12">
        <h2 id="per-person" className="font-display text-xl font-semibold text-fg">
          What is per person
        </h2>
        <Points points={PER_PERSON} />
      </section>

      <section aria-labelledby="outside" className="mt-12">
        <h2 id="outside" className="font-display text-xl font-semibold text-fg">
          Outside telemetry
        </h2>
        <Points points={OUTSIDE_TELEMETRY} />
      </section>

      <p className="mt-12 max-w-3xl text-sm text-fg-muted">
        Your organisation&apos;s own switches per team, and its retention, are on the Privacy page in Tempa,
        for its platform owners and auditors.
        <SeeAlso pages={related} /> Questions?{" "}
        <a href={contact} className="text-fg underline underline-offset-2">
          Contact Devleaps
        </a>
        .
      </p>
    </article>
  );
}
