import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { NotificationsView } from "@/components/notifications-view";
import { QueryProvider } from "@/components/query-provider";
import { PageHeader } from "@/components/ui";
import { load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Notifications" };

/**
 * The viewer's own e-mail notifications (TEMPA-279), for everyone signed in: which kinds of mail they get in
 * this organisation (defaults follow their roles) and the weekly digest's day.
 */
export default async function NotificationsPage() {
  const settings = await load((api) => api.myNotifications());
  return (
    <>
      <PageHeader
        eyebrow="Me"
        title="Notifications"
        description="Which e-mails Tempa sends you in this organisation: a draft that awaits your approval, news about your own drafts, join requests, a weekly digest and alerts. Digests and alerts carry counts per team, never names."
      />
      {"error" in settings ? (
        <ApiErrorState error={settings.error} what="your notification settings" />
      ) : (
        <QueryProvider>
          <NotificationsView initial={settings.data} />
        </QueryProvider>
      )}
    </>
  );
}
