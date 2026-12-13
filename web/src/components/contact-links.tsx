import { ArrowUpRight, Linkedin, Mail } from "lucide-react";
import type { ReactNode } from "react";
import { CONTACT, type ContactChannel } from "@/lib/product";
import { cn } from "./ui";

/**
 * Devleaps' contact options as devleaps.nl shows them: a row per channel (e-mail, WhatsApp, Signal, LinkedIn)
 * and the office on one line. The WhatsApp and Signal marks are the ones devleaps.nl uses.
 */

function WhatsAppMark() {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" className="size-5" aria-hidden>
      <path d="M17.472 14.382c-.297-.149-1.758-.867-2.03-.967-.273-.099-.471-.148-.67.15-.197.297-.767.966-.94 1.164-.173.199-.347.223-.644.075-.297-.15-1.255-.463-2.39-1.475-.883-.788-1.48-1.761-1.653-2.059-.173-.297-.018-.458.13-.606.134-.133.298-.347.446-.52.149-.174.198-.298.298-.497.099-.198.05-.371-.025-.52-.075-.149-.669-1.612-.916-2.207-.242-.579-.487-.5-.669-.51-.173-.008-.371-.01-.57-.01-.198 0-.52.074-.792.372-.272.297-1.04 1.016-1.04 2.479 0 1.462 1.065 2.875 1.213 3.074.149.198 2.096 3.2 5.077 4.487.709.306 1.262.489 1.694.625.712.227 1.36.195 1.871.118.571-.085 1.758-.719 2.006-1.413.248-.694.248-1.289.173-1.413-.074-.124-.272-.198-.57-.347m-5.421 7.403h-.004a9.87 9.87 0 01-5.031-1.378l-.361-.214-3.741.982.998-3.648-.235-.374a9.86 9.86 0 01-1.51-5.26c.001-5.45 4.436-9.884 9.888-9.884 2.64 0 5.122 1.03 6.988 2.898a9.825 9.825 0 012.893 6.994c-.003 5.45-4.437 9.884-9.885 9.884m8.413-18.297A11.815 11.815 0 0012.05 0C5.495 0 .16 5.335.157 11.892c0 2.096.547 4.142 1.588 5.945L.057 24l6.305-1.654a11.882 11.882 0 005.683 1.448h.005c6.554 0 11.89-5.335 11.893-11.893a11.821 11.821 0 00-3.48-8.413z" />
    </svg>
  );
}

function SignalMark() {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" className="size-5" aria-hidden>
      <path d="M12 0a12 12 0 1 0 0 24A12 12 0 0 0 12 0zm-.676 2.81a9.448 9.448 0 0 1 2.565.516l-.42.78a8.57 8.57 0 0 0-2.145-.42zm-1.404.587a9.39 9.39 0 0 1 .86-.208v.876a8.55 8.55 0 0 0-.648.167zm4.924.19a9.39 9.39 0 0 1 2.122 1.24l-.564.636a8.54 8.54 0 0 0-1.776-1.037zm-8.174.802A9.39 9.39 0 0 1 8.79 3.15l.564.636a8.54 8.54 0 0 0-1.776 1.037zM3.327 6.67a9.39 9.39 0 0 1 1.24-2.122l.636.564A8.54 8.54 0 0 0 4.166 6.89zm16.105-.552a9.39 9.39 0 0 1 .802 2.331l-.864.18a8.54 8.54 0 0 0-.671-1.947zM2.81 8.324A9.39 9.39 0 0 1 3.327 6l.839.348a8.54 8.54 0 0 0-.444 1.956zm18.38.348a9.39 9.39 0 0 1 .208.86l-.876.12a8.55 8.55 0 0 0-.167-.648zM2.618 10.4a9.448 9.448 0 0 1-.516-2.565l.876.072a8.57 8.57 0 0 0 .42 2.145zm18.88-.42.876-.072a9.448 9.448 0 0 1-.516 2.565l-.78-.42a8.57 8.57 0 0 0 .42-2.073zM8.25 12a3.75 3.75 0 1 1 7.5 0 3.75 3.75 0 0 1-7.5 0zm-5.632.324.864-.18a8.54 8.54 0 0 0 .671 1.947l-.839.348a9.39 9.39 0 0 1-.696-2.115zm19.002 2.115-.839-.348a8.54 8.54 0 0 0 .671-1.947l.864.18a9.39 9.39 0 0 1-.696 2.115zm-16.29 2.23a9.39 9.39 0 0 1-1.24-2.122l.839-.348a8.54 8.54 0 0 0 1.037 1.776zm14.34-2.122a9.39 9.39 0 0 1-1.24 2.122l-.636-.564a8.54 8.54 0 0 0 1.037-1.776zM5.67 18.33a9.39 9.39 0 0 1-2.122-1.24l.564-.636a8.54 8.54 0 0 0 1.776 1.037zm12.78-1.24a9.39 9.39 0 0 1-2.122 1.24l-.348-.839a8.54 8.54 0 0 0 1.776-1.037zM8.324 21.19a9.39 9.39 0 0 1-2.331-.802l.348-.839a8.54 8.54 0 0 0 1.947.671zm7.352-.802a9.39 9.39 0 0 1-2.331.802l-.18-.864a8.54 8.54 0 0 0 1.947-.671zm-4.352.996a9.448 9.448 0 0 1-1.648-.372l.42-.78a8.57 8.57 0 0 0 1.3.276zm1.352 0v-.876a8.55 8.55 0 0 0 1.3-.276l.42.78a9.448 9.448 0 0 1-1.72.372z" />
    </svg>
  );
}

const ICONS: Record<ContactChannel, ReactNode> = {
  email: <Mail className="size-5" aria-hidden />,
  whatsapp: <WhatsAppMark />,
  signal: <SignalMark />,
  linkedin: <Linkedin className="size-5" aria-hidden />,
};

/** A link off this site opens in a new tab; the e-mail link opens the mail client. */
function external(href: string) {
  return href.startsWith("mailto:") ? {} : { target: "_blank", rel: "noopener noreferrer" };
}

/** The channels as rows with an icon and an arrow, then the office: the contact page and the home page. */
export function ContactLinks({ className }: { className?: string }) {
  return (
    <div className={className}>
      <ul className="flex flex-col gap-3">
        {CONTACT.links.map((link) => (
          <li key={link.kind}>
            <a
              href={link.href}
              {...external(link.href)}
              className="group flex items-center gap-4 rounded-lg border border-line bg-bg-elev px-5 py-4 font-mono text-sm text-fg-muted transition-colors hover:border-line-strong hover:text-fg"
            >
              {ICONS[link.kind]}
              <span className="flex-1">{link.label}</span>
              <ArrowUpRight
                className="size-4 text-fg-subtle transition-transform group-hover:-translate-y-0.5 group-hover:translate-x-0.5"
                aria-hidden
              />
            </a>
          </li>
        ))}
      </ul>
      <p className="mt-4 border-t border-line pt-4 font-mono text-xs text-fg-subtle">{CONTACT.office}</p>
    </div>
  );
}

/** The channels as a compact row of icons and labels: the footer of every public page. */
export function ContactRow({ className }: { className?: string }) {
  return (
    <ul className={cn("flex flex-wrap gap-x-4 gap-y-2 text-sm text-fg-muted", className)}>
      {CONTACT.links.map((link) => (
        <li key={link.kind}>
          <a
            href={link.href}
            {...external(link.href)}
            className="inline-flex items-center gap-1.5 underline-offset-4 hover:text-fg hover:underline [&_svg]:size-4"
          >
            {ICONS[link.kind]}
            {link.label}
          </a>
        </li>
      ))}
    </ul>
  );
}
