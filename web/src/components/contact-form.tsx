import type { ReactNode } from "react";
import type { ContactKind } from "@/lib/api-types";
import { CONTACT_ERRORS, CONTACT_KINDS, TEAM_SIZES } from "@/lib/contact";
import { CONTACT, PRODUCT } from "@/lib/product";
import { ContactLinks } from "./contact-links";
import { buttonClass, inputClass, labelClass } from "./ui";

/**
 * The contact page's content (TEMPA-109): the form while it is on, else the contact link; after a submit, a
 * thank-you or what went wrong. Plain HTML, no script: the form posts to this app's `/api/contact`.
 */

const areaClass =
  "min-h-32 w-full min-w-0 rounded-md border border-line bg-bg-elev px-3 py-2 text-sm text-fg outline-none placeholder:text-fg-subtle focus:border-accent";

export interface ContactPageState {
  /** Whether tempa-api files requests in Bridge. */
  open: boolean;
  sent: boolean;
  error: string | null;
  /** The kind a link chose (`?kind=demo`), else a demo. */
  kind: ContactKind;
  /** Chosen when the page is shown, so a double submit files one request. */
  requestId: string;
  contact: string;
}

function Field({
  id,
  label,
  hint,
  children,
}: {
  id: string;
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <div>
      <label htmlFor={id} className={labelClass}>
        {label}
        {hint ? <span className="ml-1 font-normal text-fg-subtle">{hint}</span> : null}
      </label>
      {children}
    </div>
  );
}

export function ContactContent({ state }: { state: ContactPageState }) {
  const message = state.error ? (CONTACT_ERRORS[state.error] ?? CONTACT_ERRORS.failed) : null;
  return (
    <article className="mx-auto w-full max-w-2xl px-4 py-12 md:py-16">
      <p className="tempa-eyebrow">Contact</p>
      <h1 className="mt-2 font-display text-3xl font-semibold text-fg">Talk to us about Tempa</h1>
      <p className="mt-3 text-fg-muted">
        Access for your team, an enterprise offer or a question: tell us what you need and a person at
        Devleaps gets back to you. We are open to a limited set of customers for now. We do not send automatic
        e-mails.
      </p>

      {state.sent ? (
        <p role="status" className="mt-8 rounded-lg border border-ok/40 bg-bg-elev px-5 py-4 text-fg">
          Thank you. Your request has reached our team; we will get back to you by e-mail.
        </p>
      ) : null}

      {message ? (
        <p role="alert" className="mt-8 rounded-lg border border-err/30 bg-err/10 px-5 py-4 text-sm text-fg">
          {message}
        </p>
      ) : null}

      {state.open && !state.sent ? (
        <form action="/api/contact" method="post" className="mt-8 flex flex-col gap-5">
          <input type="hidden" name="request_id" value={state.requestId} />
          <fieldset>
            <legend className={labelClass}>What would you like?</legend>
            <div className="mt-1 flex flex-col gap-2 sm:flex-row sm:gap-5">
              {CONTACT_KINDS.map((kind) => (
                <label key={kind.value} className="flex items-center gap-2 text-sm text-fg">
                  <input
                    type="radio"
                    name="kind"
                    value={kind.value}
                    defaultChecked={kind.value === state.kind}
                  />
                  {kind.label}
                </label>
              ))}
            </div>
          </fieldset>
          <div className="grid grid-cols-1 gap-5 sm:grid-cols-2">
            <Field id="contact-name" label="Name">
              <input
                id="contact-name"
                name="name"
                required
                maxLength={200}
                autoComplete="name"
                className={inputClass}
              />
            </Field>
            <Field id="contact-email" label="Work e-mail">
              <input
                id="contact-email"
                name="email"
                type="email"
                required
                maxLength={254}
                autoComplete="email"
                placeholder="you@company.com"
                className={inputClass}
              />
            </Field>
            <Field id="contact-company" label="Company">
              <input
                id="contact-company"
                name="company"
                required
                maxLength={200}
                autoComplete="organization"
                className={inputClass}
              />
            </Field>
            <Field id="contact-role" label="Role" hint="(optional)">
              <input
                id="contact-role"
                name="role"
                maxLength={200}
                autoComplete="organization-title"
                className={inputClass}
              />
            </Field>
            <Field id="contact-team" label="Developers" hint="(optional)">
              <select id="contact-team" name="team_size" defaultValue="" className={inputClass}>
                <option value="">Choose…</option>
                {TEAM_SIZES.map((size) => (
                  <option key={size} value={size}>
                    {size}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          <Field id="contact-message" label="Message" hint="(optional)">
            <textarea
              id="contact-message"
              name="message"
              maxLength={4000}
              placeholder="Which coding agents your teams use, what you want to govern, when you want to start."
              className={areaClass}
            />
          </Field>
          {/* The honeypot: hidden from people and assistive technology; a bot fills it and is dropped. */}
          <div className="hidden" aria-hidden="true">
            <label htmlFor="contact-website">Website</label>
            <input id="contact-website" name="website" tabIndex={-1} autoComplete="off" />
          </div>
          <p className="text-xs text-fg-muted">
            We use what you send only to answer you. It goes to Devleaps&apos; sales system; no cookies, no
            tracking.
          </p>
          <div>
            <button type="submit" className={`${buttonClass} h-11 px-5 text-base`}>
              Send
            </button>
          </div>
        </form>
      ) : null}

      <section aria-labelledby="direct" className={state.open ? "mt-10 border-t border-line pt-6" : "mt-8"}>
        <h2 id="direct" className="text-sm font-medium text-fg">
          {state.open ? "Or reach us directly" : "Reach us directly"}
        </h2>
        <p className="mt-1 text-sm text-fg-muted">We reply within one business day.</p>
        <ContactLinks className="mt-4" />
        {state.contact !== `mailto:${CONTACT.email}` ? (
          <p className="mt-3 text-sm text-fg-muted">
            <a href={state.contact} className="text-fg underline underline-offset-2">
              Contact {PRODUCT.maker}
            </a>
          </p>
        ) : null}
      </section>
    </article>
  );
}
