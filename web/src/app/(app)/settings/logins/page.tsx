import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { LoginsView } from "@/components/logins-view";
import { QueryProvider } from "@/components/query-provider";
import { PageHeader } from "@/components/ui";
import { load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Your logins" };
export const dynamic = "force-dynamic";

const ERRORS: Record<string, string> = {
  cross_site: "That request did not come from this page. Try again.",
  unknown_provider: "That login is not offered on this installation.",
  not_configured: "Adding a login is not configured for this installation.",
  failed: "The login could not be added. Try again.",
};

/**
 * The signed-in person's logins (TEMPA-212): a sign-in never adds a login on its own, so another login
 * (Microsoft, Google, GitHub) is added here, from this session, and confirmed on tempa-api's page.
 */
export default async function LoginsPage({
  searchParams,
}: {
  searchParams: Promise<{ added?: string; link?: string; error?: string }>;
}) {
  const { added, link, error } = await searchParams;
  const logins = await load((api) => api.myLogins());
  const notice = added
    ? "The login was added: you can sign in with it from now on."
    : link === "cancelled"
      ? "Nothing was added."
      : null;
  return (
    <>
      <PageHeader
        eyebrow="Settings"
        title="Your logins"
        description="The ways you sign in to Tempa. A new login is only added from here, while you are signed in."
      />
      {notice ? (
        <p role="status" className="mb-3 rounded-md border border-ok/40 px-3 py-2 text-sm text-fg">
          {notice}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="mb-3 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm text-fg">
          {ERRORS[error] ?? ERRORS.failed}
        </p>
      ) : null}
      {"error" in logins ? (
        <ApiErrorState error={logins.error} what="your logins" />
      ) : (
        <QueryProvider>
          <LoginsView initial={logins.data} />
        </QueryProvider>
      )}
    </>
  );
}
