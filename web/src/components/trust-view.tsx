import type { ParsedDoc } from "@/lib/docs";
import {
  CLIENT_SIDE_NOTE,
  IDENTITY_PROVIDERS,
  LEGAL_DOCUMENTS,
  LEGAL_STATUS_LABELS,
  NOT_SUB_PROCESSORS,
  PLANNED_SUB_PROCESSORS,
  SECURITY_MEASURES,
  SUB_PROCESSORS,
  SUB_PROCESSORS_CHANGED,
  changedLabel,
} from "@/lib/trust";
import { DocContent } from "./docs-view";
import { Badge } from "./ui";

/** The trust pages (TEMPA-107): security, sub-processors and the legal documents' status. */

function PageHead({ eyebrow, title, lead }: { eyebrow: string; title: string; lead: string }) {
  return (
    <>
      <p className="tempa-eyebrow">{eyebrow}</p>
      <h1 className="mt-2 font-display text-3xl font-semibold text-fg md:text-4xl">{title}</h1>
      <p className="mt-4 max-w-3xl text-lg text-fg-muted">{lead}</p>
    </>
  );
}

const th = "border-b border-line px-4 py-2 text-left align-top text-xs font-medium text-fg-muted";
const td = "border-b border-line px-4 py-3 align-top text-sm text-fg-muted";

export function SecurityView({ policy, contact }: { policy: ParsedDoc | null; contact: string }) {
  return (
    <article className="mx-auto w-full max-w-4xl px-4 py-12 md:py-16">
      <PageHead
        eyebrow="Trust"
        title="Security"
        lead="Tempa is one shared installation that keeps each organisation's configuration, people, secrets, audit log and telemetry apart. These are the measures in place."
      />
      <section aria-labelledby="measures" className="mt-10">
        <h2 id="measures" className="font-display text-xl font-semibold text-fg">
          How Tempa protects your data
        </h2>
        <ul className="mt-5 grid grid-cols-1 gap-4 sm:grid-cols-2">
          {SECURITY_MEASURES.map((measure) => (
            <li key={measure.title} className="rounded-lg border border-line bg-bg-elev p-5">
              <h3 className="font-medium text-fg">{measure.title}</h3>
              <p className="mt-1 text-sm text-fg-muted">{measure.body}</p>
            </li>
          ))}
        </ul>
        <p className="mt-5 max-w-3xl text-sm text-fg-muted">{CLIENT_SIDE_NOTE}</p>
      </section>
      {/* SECURITY.md itself, its headings one level down (its title is this section's h2). */}
      <section aria-label="Vulnerability disclosure" className="mt-12 border-t border-line pt-8">
        {policy ? (
          <DocContent doc={policy} />
        ) : (
          <p className="text-fg-muted">
            To report a vulnerability, see{" "}
            <a href="/.well-known/security.txt" className="text-fg underline underline-offset-2">
              security.txt
            </a>{" "}
            or{" "}
            <a href={contact} className="text-fg underline underline-offset-2">
              contact us
            </a>
            .
          </p>
        )}
      </section>
    </article>
  );
}

export function SubProcessorsView({ contact }: { contact: string }) {
  return (
    <article className="mx-auto w-full max-w-4xl px-4 py-12 md:py-16">
      <PageHead
        eyebrow="Trust"
        title="Sub-processors"
        lead="The companies that process customer data for Tempa on Devleaps' behalf. This list is for information; the binding list is part of the data processing agreement, which is available on request."
      />
      <p className="mt-3 text-sm text-fg-subtle">{changedLabel(SUB_PROCESSORS_CHANGED)}</p>
      <section aria-labelledby="in-use" className="mt-10">
        <h2 id="in-use" className="font-display text-xl font-semibold text-fg">
          In use
        </h2>
        <div className="mt-4 overflow-x-auto rounded-lg border border-line bg-bg-elev">
          <table className="w-full min-w-[36rem] border-collapse">
            <thead>
              <tr>
                <th scope="col" className={th}>
                  Sub-processor
                </th>
                <th scope="col" className={th}>
                  Service
                </th>
                <th scope="col" className={th}>
                  Data
                </th>
                <th scope="col" className={th}>
                  Location
                </th>
              </tr>
            </thead>
            <tbody>
              {SUB_PROCESSORS.map((sub) => (
                <tr key={sub.name}>
                  <th scope="row" className={`${td} font-medium text-fg`}>
                    {sub.name}
                  </th>
                  <td className={td}>{sub.service}</td>
                  <td className={td}>{sub.data}</td>
                  <td className={td}>{sub.location}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <section aria-labelledby="identity" className="mt-10">
        <h2 id="identity" className="font-display text-xl font-semibold text-fg">
          Identity providers
        </h2>
        <p className="mt-2 max-w-3xl text-fg-muted">
          They sign people in when your organisation offers them and a person chooses them, and send Tempa
          only what sign-in needs: an identifier, the e-mail address and whether it is verified, the name, and
          for Microsoft the groups.
        </p>
        <ul className="mt-4 list-disc pl-5 text-fg-muted">
          {IDENTITY_PROVIDERS.map((idp) => (
            <li key={idp.name}>
              <span className="text-fg">{idp.name}</span>: {idp.when}
            </li>
          ))}
        </ul>
      </section>
      <section aria-labelledby="planned" className="mt-10">
        <h2 id="planned" className="font-display text-xl font-semibold text-fg">
          Planned
        </h2>
        <p className="mt-2 max-w-3xl text-fg-muted">
          Each is added to the list above, with notice to customers, before it processes customer data.
        </p>
        <ul className="mt-4 list-disc pl-5 text-fg-muted">
          {PLANNED_SUB_PROCESSORS.map((item) => (
            <li key={item.use}>
              <span className="text-fg">{item.use}</span>: {item.note}
            </li>
          ))}
        </ul>
      </section>
      <section aria-labelledby="not" className="mt-10">
        <h2 id="not" className="font-display text-xl font-semibold text-fg">
          Not sub-processors
        </h2>
        <ul className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
          {NOT_SUB_PROCESSORS.map((item) => (
            <li key={item.title} className="rounded-lg border border-line bg-bg-elev p-5">
              <h3 className="font-medium text-fg">{item.title}</h3>
              <p className="mt-1 text-sm text-fg-muted">{item.body}</p>
            </li>
          ))}
        </ul>
      </section>
      <p className="mt-10 text-sm text-fg-muted">
        Questions, or the data processing agreement?{" "}
        <a href={contact} className="text-fg underline underline-offset-2">
          Contact Devleaps
        </a>
        .
      </p>
    </article>
  );
}

export function LegalView({ contact }: { contact: string }) {
  return (
    <article className="mx-auto w-full max-w-4xl px-4 py-12 md:py-16">
      <PageHead
        eyebrow="Trust"
        title="Legal"
        lead="The terms of service, the privacy policy and the data processing agreement are being reviewed before they are published here."
      />
      <ul className="mt-10 flex flex-col gap-4">
        {LEGAL_DOCUMENTS.map((doc) => (
          <li
            key={doc.title}
            className="flex flex-col gap-2 rounded-lg border border-line bg-bg-elev p-5 sm:flex-row sm:items-start sm:justify-between"
          >
            <div>
              <h2 className="font-medium text-fg">{doc.title}</h2>
              <p className="mt-1 text-sm text-fg-muted">{doc.what}</p>
            </div>
            <Badge tone={doc.status === "on-request" ? "ok" : "neutral"}>
              {LEGAL_STATUS_LABELS[doc.status]}
            </Badge>
          </li>
        ))}
      </ul>
      <p className="mt-8 text-sm text-fg-muted">
        Need one of them for your review now?{" "}
        <a href={contact} className="text-fg underline underline-offset-2">
          Contact Devleaps
        </a>
        .
      </p>
    </article>
  );
}
