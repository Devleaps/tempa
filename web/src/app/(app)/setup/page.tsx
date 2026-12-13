import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { NoAccess } from "@/components/no-access";
import { OnboardingChecklist } from "@/components/onboarding-checklist";
import { QueryProvider } from "@/components/query-provider";
import { PageHeader } from "@/components/ui";
import { seesOnboarding } from "@/lib/onboarding";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Set up" };

/**
 * The first-run checklist (TEMPA-106) on a page of its own: the Set up item, first in the menu while the
 * checklist is open (gap audit 5.4). For the tenant's platform owners, as on the Overview.
 */
export default async function SetUpPage() {
  const me = await getViewer();
  if (!me) return null;
  if (!seesOnboarding(me.roles)) {
    return <NoAccess section="Set up" roles="platform owners of the whole organisation" />;
  }
  const onboarding = await load((api) => api.onboarding());
  return (
    <>
      <PageHeader
        eyebrow="Set up"
        title="Set up Tempa"
        description="The steps to a working tenant, each done when Tempa sees it done."
      />
      {"error" in onboarding ? (
        <ApiErrorState error={onboarding.error} what="the first-run checklist" />
      ) : (
        <QueryProvider>
          <OnboardingChecklist initial={onboarding.data} />
        </QueryProvider>
      )}
    </>
  );
}
