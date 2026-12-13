import type { ParsedDoc } from "@/lib/docs";
import { CLIENT_SIDE_NOTE, SECURITY_MEASURES } from "@/lib/trust";
import { DocContent } from "./docs-view";

/**
 * The core's trust page (TEMPA-107): security. The sub-processors and the legal documents' status of a hosted
 * service are the pages of the module that runs it.
 */

function PageHead({ eyebrow, title, lead }: { eyebrow: string; title: string; lead: string }) {
  return (
    <>
      <p className="tempa-eyebrow">{eyebrow}</p>
      <h1 className="mt-2 font-display text-3xl font-semibold text-fg md:text-4xl">{title}</h1>
      <p className="mt-4 max-w-3xl text-lg text-fg-muted">{lead}</p>
    </>
  );
}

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
