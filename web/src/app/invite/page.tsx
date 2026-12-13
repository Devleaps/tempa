import type { Metadata } from "next";
import { cookies } from "next/headers";
import Link from "next/link";
import { TempaLockup } from "@/components/brand";
import { BrandHeader, PoweredBy } from "@/components/branding";
import { buttonClass, secondaryButtonClass } from "@/components/ui";
import { createApiClient } from "@/lib/api";
import type { InvitePreview, MyTenant } from "@/lib/api-types";
import { getSession } from "@/lib/auth";
import { brandAttributes } from "@/lib/branding";
import { publicBranding } from "@/lib/branding-server";
import { apiUrl } from "@/lib/env";
import { formatDateTime } from "@/lib/format";
import {
  INVITE_COOKIE,
  INVITE_ERRORS,
  inviteDecision,
  inviteError,
  inviteFromCookie,
  type InviteError,
} from "@/lib/invite";
import { load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Invite" };
export const dynamic = "force-dynamic";

/** The invite the cookie holds, as tempa-api describes it (TEMPA-222), or why there is none. */
async function previewOf(
  token: string | null,
): Promise<{ invitation: InvitePreview } | { error: InviteError } | null> {
  if (!token) return null;
  try {
    return await createApiClient({ baseUrl: apiUrl() }).invitePreview(token);
  } catch (err) {
    return { error: inviteError(err).error };
  }
}

/** The tenant an accept joined, from the person's own tenants (server data): never text from the query. */
async function joinedTenant(id: string | undefined): Promise<MyTenant | null> {
  if (!id) return null;
  const mine = await load((api) => api.myTenants());
  return "data" in mine ? (mine.data.tenants.find((t) => t.id === id) ?? null) : null;
}

/**
 * Accept an invite (TEMPA-064, TEMPA-222): reached through /invite/<token> and the normal sign-in, see
 * lib/invite.ts. Shows who invites the person to what before Accept; an invite sent to another address needs
 * a confirmation (developer) or the invited address (higher roles). Accepting never switches the session's
 * organisation: the person chooses to.
 */
export default async function InvitePage({
  searchParams,
}: {
  searchParams: Promise<{ accepted?: string; error?: string }>;
}) {
  const { accepted, error } = await searchParams;
  const [session, jar] = await Promise.all([getSession(), cookies()]);
  const token = inviteFromCookie(jar.get(INVITE_COOKIE)?.value);
  const [preview, joined] = await Promise.all([accepted ? null : previewOf(token), joinedTenant(accepted)]);
  const failure = error ?? (preview && "error" in preview ? preview.error : null);
  const message = failure ? (INVITE_ERRORS[failure as InviteError] ?? INVITE_ERRORS.failed) : null;
  const invitation = preview && "invitation" in preview ? preview.invitation : null;
  const decision = invitation ? inviteDecision(invitation, session?.email) : null;
  // The invite names its tenant: its branding (#676), as on the sign-in page.
  const branding = await publicBranding(invitation?.tenant ?? joined?.id);

  return (
    <main
      className="tempa-glow flex min-h-screen items-center justify-center px-4 py-12"
      {...brandAttributes(branding)}
    >
      <div className="w-full max-w-md rounded-lg border border-line bg-bg-elev p-8">
        {branding ? <BrandHeader branding={branding} /> : <TempaLockup className="h-6 text-fg" />}
        <h1 className="mt-6 font-display text-2xl leading-none font-extrabold tracking-[-0.02em]">
          Your invite
        </h1>

        {accepted ? (
          <div role="status" className="mt-4">
            <p className="text-sm text-fg">
              {joined ? (
                <>
                  You joined <strong>{joined.name}</strong>.
                </>
              ) : (
                "The invite was accepted."
              )}
            </p>
            <p className="mt-2 text-sm text-fg-muted">
              Run <code className="font-mono text-[12.5px]">tempa login</code> on your machine to get the
              team&apos;s setup in your coding harness.
            </p>
            {joined && session?.tenant !== joined.id ? (
              <form action="/api/tenant" method="post" className="mt-6">
                <input type="hidden" name="tenant" value={joined.id} />
                <button type="submit" className={`${buttonClass} w-full`}>
                  Switch to {joined.name}
                </button>
              </form>
            ) : null}
            <Link href="/" className={`${secondaryButtonClass} mt-3 w-full`}>
              Continue to Tempa
            </Link>
          </div>
        ) : null}

        {!accepted && message ? (
          <p
            role="alert"
            className="mt-4 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm text-fg"
          >
            {message}
          </p>
        ) : null}

        {!accepted && invitation ? (
          <div className="mt-4">
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
              <dt className="text-fg-muted">Organisation</dt>
              <dd className="font-medium text-fg">{invitation.organisation}</dd>
              <dt className="text-fg-muted">Invited by</dt>
              <dd className="break-all text-fg">{invitation.inviter}</dd>
              <dt className="text-fg-muted">Role</dt>
              <dd className="text-fg">
                {invitation.role_label} on {invitation.node}
              </dd>
              <dt className="text-fg-muted">Sent to</dt>
              <dd className="break-all text-fg">{invitation.email}</dd>
              <dt className="text-fg-muted">Valid until</dt>
              <dd className="text-fg">{formatDateTime(invitation.expires_at)}</dd>
            </dl>
            {decision === "refused" ? (
              <p role="alert" className="mt-4 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
                Only <strong>{invitation.email}</strong> can accept this invite: it gives more than the
                developer role. You are signed in as <strong>{session?.email}</strong>. Ask{" "}
                {invitation.inviter} to invite that address instead, or sign in with {invitation.email}.
              </p>
            ) : (
              <form action="/api/invite/accept" method="post" className="mt-4">
                {decision === "confirm" ? (
                  <>
                    <p
                      role="alert"
                      className="rounded-md border border-warn/40 bg-warn/10 px-3 py-2 text-sm text-fg"
                    >
                      This invite was sent to <strong>{invitation.email}</strong>, and you are signed in as{" "}
                      <strong>{session?.email}</strong>. Only continue if you expected to join{" "}
                      {invitation.organisation}: its settings will reach your coding agent.
                    </p>
                    <input type="hidden" name="confirm_mismatch" value="1" />
                  </>
                ) : null}
                <button type="submit" className={`${buttonClass} mt-6 w-full`}>
                  {decision === "confirm"
                    ? `Accept as ${session?.email ?? "this account"}`
                    : "Accept the invite"}
                </button>
              </form>
            )}
          </div>
        ) : null}

        {!accepted && !invitation && !message ? (
          <p className="mt-4 text-sm text-fg-muted">
            There is no invite to accept here. Open the link from your invite again.
          </p>
        ) : null}

        {!accepted ? (
          <Link href="/" className={`${secondaryButtonClass} mt-3 w-full`}>
            Go to Tempa
          </Link>
        ) : null}
        {branding ? <PoweredBy className="mt-6 border-t border-line pt-4" /> : null}
      </div>
    </main>
  );
}
