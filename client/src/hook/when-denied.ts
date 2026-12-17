// When Tempa says no (TEMPA-259): the next step a policy's deny or ask adds for the developer (ask for an exception,
// and who decides), and its reason as the decision log keeps it for My decisions. Pure. docs/when-tempa-says-no.md.
import { isSecureUrl } from "../urls.js";
import { findSecrets } from "./secrets.js";

/** What an exception may waive (tempa_config.model.WAIVABLE_POLICY): a policy bundle or the default decision. */
const WAIVABLE_POLICY = /^(tempa\/default-decision|[a-z0-9][a-z0-9_-]*)$/;

/** Whether an exception could waive the decision, as `services/exception_requests.waivable` on the server. */
export const waivable = (policyIds: string[]): boolean =>
  policyIds.length > 0 && policyIds.every((id) => WAIVABLE_POLICY.test(id));

export interface Where {
  /** The tenant's web app, from the endpoint's discovery document. */
  webUrl?: string | undefined;
  /** The profile's node: whose admins decide on an exception. */
  node?: string | undefined;
}

/**
 * One line for the developer under a policy's deny or ask: where to ask for an exception (My decisions, on the
 * endpoint's own web app) and who decides; for a rule no exception can waive, who to ask and the explainer.
 */
export function nextStep(policyIds: string[], where: Where): string {
  const who = where.node ? `the Tempa admins of ${where.node}` : "your Tempa admins";
  const web = where.webUrl && isSecureUrl(where.webUrl) ? where.webUrl.replace(/\/+$/, "") : undefined;
  if (waivable(policyIds)) {
    return web
      ? `Blocks legitimate work? Ask for an exception at ${web}/me/decisions (${who} decide).`
      : `Blocks legitimate work? Ask ${who} for an exception.`;
  }
  return web ? `Questions? Ask ${who}, or read ${web}/docs/when-tempa-says-no.` : `Questions? Ask ${who}.`;
}

const MAX_LOGGED_REASON = 200;
const GONE = "…";

/**
 * A policy's reason as the `policy.decision` event carries it: its own words, without what can quote the command
 * (URLs, e-mail addresses, quoted values, paths), at most 200 characters, and nothing at all when it looks like it
 * holds a secret. Undefined when nothing is left.
 */
export function loggedReason(reason: string | null | undefined): string | undefined {
  const text = (reason ?? "").trim();
  if (!text || findSecrets(text).length) return undefined;
  const kept = text
    .replace(/\b[a-z][a-z0-9+.-]*:\/\/\S+/gi, GONE)
    .replace(/[\w.+-]+@[\w-]+(?:\.[\w-]+)+/g, GONE)
    .replace(/"[^"\n]*"|`[^`\n]*`|(?<!\w)'[^'\n]*'(?!\w)/g, GONE)
    .replace(/[^\s…()<>,;]*[/\\][^\s…()<>,;:]*/g, GONE)
    .replace(/\s+/g, " ")
    .trim();
  if (!kept) return undefined;
  return kept.length > MAX_LOGGED_REASON ? `${kept.slice(0, MAX_LOGGED_REASON - 1)}${GONE}` : kept;
}
