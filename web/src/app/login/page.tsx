import type { Metadata } from "next";
import { TempaLockup } from "@/components/brand";
import { BrandHeader, PoweredBy } from "@/components/branding";
import { Badge, buttonClass, inputClass, labelClass, secondaryButtonClass } from "@/components/ui";
import { createApiClient } from "@/lib/api";
import type { LoginProviders } from "@/lib/api-types";
import { brandAssetUrl, brandAttributes } from "@/lib/branding";
import { publicBranding } from "@/lib/branding-server";
import { apiUrl, devToken } from "@/lib/env";
import { oidcConfig, stepUpContext } from "@/lib/oidc";
import { isTenantId, sanitizeNext } from "@/lib/session";
import { apiPublicUrl } from "@/lib/tempa-login";

export const dynamic = "force-dynamic";

type LoginSearch = {
  next?: string;
  error?: string;
  signed_out?: string;
  tenant?: string;
  consented?: string;
  step_up?: string;
};

/** "Sign in", and a branded client's favicon once the tenant is known (#676). */
export async function generateMetadata({
  searchParams,
}: {
  searchParams: Promise<LoginSearch>;
}): Promise<Metadata> {
  const { tenant } = await searchParams;
  const branding = isTenantId(tenant) ? await publicBranding(tenant) : null;
  if (!branding) return { title: "Sign in" };
  const icon = brandAssetUrl(branding.tenant, "favicon", branding.version);
  return {
    title: `Sign in · ${branding.display_name}`,
    ...(branding.has_favicon ? { icons: { icon } } : {}),
  };
}

const ERRORS: Record<string, string> = {
  session_expired: "Your session ended. Sign in again to continue.",
  invalid_state: "The sign-in could not be matched to this browser. Please try again.",
  entra_refused: "Microsoft Entra ID did not complete the sign-in.",
  exchange_failed: "The sign-in with Microsoft Entra ID could not be completed. Please try again.",
  id_token_invalid: "Microsoft Entra ID's answer to the sign-in could not be verified. Please try again.",
  api_unreachable: "Signed in, but tempa-api could not be reached. Try again in a moment.",
  api_rejected: "tempa-api did not accept the sign-in token. Check the app registrations (docs/auth.md).",
  api_login_failed: "Signed in, but tempa-api could not record the sign-in. Try again in a moment.",
  not_configured: "This sign-in is not configured for this installation (see docs/web.md).",
  // Google and GitHub (TEMPA-062): reasons tempa-api gives for a sign-in without a session.
  provider_cancelled: "The sign-in was cancelled at the login provider.",
  provider_failed: "The sign-in could not be completed. Please try again.",
  no_organisation:
    "You are not part of a Tempa organisation yet. Ask your organisation's Tempa admin for an invite, then open the invite link.",
  not_a_member: "You are not a member of that Tempa organisation. Ask one of its admins for an invite.",
  suspended: "This Tempa organisation is suspended. Ask your Tempa administrator.",
  conflict:
    "This login cannot be used in that organisation: it already has a member for it on another account.",
  // The organisation's login policy (TEMPA-067).
  provider_not_allowed:
    "Your organisation does not allow this login for Tempa. Sign in with one of the other options.",
  mfa_required:
    "Your organisation requires multi-factor authentication for Tempa. Sign in with Microsoft, Google or your single sign-on using a second factor; GitHub and e-mail links cannot prove one.",
  // Not admitted yet (TEMPA-216).
  join_pending:
    "Request sent. An admin of the organisation approves new members from your e-mail domain; sign in again once they have.",
  join_denied: "Your request to join was declined. Ask one of the organisation's admins for an invite.",
  link_required:
    "This e-mail address belongs to an existing Tempa account. Sign in with the login you used before, then add this one under Your logins.",
  invite_pending: "Open the link in your invite and accept it to join the organisation.",
  // Microsoft for any organisation (TEMPA-061): the answer to an admin consent link.
  consent_refused:
    "Microsoft did not record the consent for your organisation. Ask a global admin to try again.",
};

/** The logins tempa-api offers besides Microsoft; none when it cannot be asked. */
async function loginProviders(): Promise<LoginProviders["providers"]> {
  try {
    return (await createApiClient({ baseUrl: apiUrl() }).loginProviders()).providers;
  } catch {
    return [];
  }
}

export default async function LoginPage({ searchParams }: { searchParams: Promise<LoginSearch> }) {
  const { next, error, signed_out, tenant, consented, step_up } = await searchParams;
  const target = sanitizeNext(next);
  // An operator's destructive action asked for a step-up (TEMPA-173): Microsoft asks for the second factor again.
  const stepUp = stepUpContext(step_up);
  const entra = oidcConfig() !== null;
  const dev = devToken() !== null;
  const providers = apiPublicUrl() ? await loginProviders() : [];
  const message = error ? (ERRORS[error] ?? "The sign-in did not complete.") : null;
  // Once the tenant is known (?tenant=, as an invite or `tempa login --tenant` sends it), its branding (#676).
  const branding = isTenantId(tenant) ? await publicBranding(tenant) : null;

  return (
    <main
      className="tempa-glow flex min-h-screen items-center justify-center px-4 py-12"
      {...brandAttributes(branding)}
    >
      <div className="w-full max-w-sm rounded-lg border border-line bg-bg-elev p-8">
        {branding ? <BrandHeader branding={branding} /> : <TempaLockup className="h-6 text-fg" />}
        <h1 className="mt-6 font-display text-2xl leading-none font-extrabold tracking-[-0.02em]">Sign in</h1>
        <p className="mt-1 text-sm text-fg-muted">
          See the tree, every developer&apos;s effective profile with the why, the audit log and the
          dashboard.
        </p>

        {message ? (
          <p
            role="alert"
            className="mt-5 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm text-fg"
          >
            {message}
          </p>
        ) : null}
        {signed_out && !message ? (
          <p role="status" className="mt-5 rounded-md border border-line px-3 py-2 text-sm text-fg-muted">
            You are signed out.
          </p>
        ) : null}
        {isTenantId(tenant) ? (
          <p role="status" className="mt-5 rounded-md border border-line px-3 py-2 text-sm text-fg-muted">
            Signing in to tenant <span className="font-mono">{tenant}</span>. Only its members get in.
          </p>
        ) : null}
        {consented && !message ? (
          <p role="status" className="mt-5 rounded-md border border-line px-3 py-2 text-sm text-fg-muted">
            Your organisation consented to Tempa. Its people can now sign in with Microsoft.
          </p>
        ) : null}

        {stepUp ? (
          <p role="status" className="mt-5 rounded-md border border-line px-3 py-2 text-sm text-fg-muted">
            Confirm it is you: Microsoft asks for your second factor again before an operator can delete or
            export a tenant.
          </p>
        ) : null}

        {entra || providers.length === 0 ? (
          <form action="/api/auth/login" method="post" className="mt-6">
            <input type="hidden" name="next" value={target} />
            {isTenantId(tenant) ? <input type="hidden" name="tenant" value={tenant} /> : null}
            {stepUp ? <input type="hidden" name="step_up" value={stepUp} /> : null}
            <button
              type="submit"
              className={`${buttonClass} w-full`}
              disabled={!entra}
              aria-disabled={!entra}
            >
              Sign in with Microsoft
            </button>
            {!entra ? (
              <p className="mt-2 text-xs text-fg-subtle">
                Entra ID is not configured here (see docs/web.md).
              </p>
            ) : null}
          </form>
        ) : null}

        {providers.map((provider, index) => (
          <form
            key={provider.id}
            action="/api/auth/provider"
            method="post"
            className={
              provider.id === "email" && (entra || index > 0)
                ? "mt-5 border-t border-line pt-5"
                : index === 0 && !entra
                  ? "mt-6"
                  : "mt-3"
            }
          >
            <input type="hidden" name="provider" value={provider.id} />
            <input type="hidden" name="next" value={target} />
            {isTenantId(tenant) ? <input type="hidden" name="tenant" value={tenant} /> : null}
            {provider.id === "email" ? (
              <>
                {/* TEMPA-063: tempa-api mails a one-time link and code, and shows the code field. */}
                <label htmlFor="login-email" className={labelClass}>
                  E-mail address
                </label>
                <input
                  id="login-email"
                  type="email"
                  name="email"
                  required
                  autoComplete="email"
                  placeholder="you@company.com"
                  className={inputClass}
                />
                <button type="submit" className={`${secondaryButtonClass} mt-2 w-full`}>
                  E-mail me a sign-in link
                </button>
              </>
            ) : (
              <button type="submit" className={`${secondaryButtonClass} w-full`}>
                Sign in with {provider.name}
              </button>
            )}
          </form>
        ))}

        {dev ? (
          <form action="/api/auth/dev" method="post" className="mt-5 border-t border-line pt-5">
            <input type="hidden" name="next" value={target} />
            <p className="mb-3 flex items-center gap-2 text-xs text-fg-muted">
              <Badge tone="warn">dev</Badge> local development, TEMPA_WEB_DEV_TOKEN
            </p>
            <button type="submit" className={`${secondaryButtonClass} w-full`}>
              Sign in with the dev token
            </button>
          </form>
        ) : null}
        {branding ? <PoweredBy className="mt-6 border-t border-line pt-4" /> : null}
      </div>
    </main>
  );
}
