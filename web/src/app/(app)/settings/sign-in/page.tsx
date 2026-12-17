import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { DomainsView } from "@/components/domains-view";
import { LoginPolicyView } from "@/components/login-policy-view";
import { NoAccess } from "@/components/no-access";
import { QueryProvider } from "@/components/query-provider";
import { SubNav } from "@/components/sub-nav";
import { SignInSettingsTable } from "@/components/tenant-settings-table";
import { Card, PageHeader } from "@/components/ui";
import { settingsTabs } from "@/lib/config-pages";
import { moduleLinks } from "@/lib/module-slots";
import { domainOwner, tenantOwner } from "@/lib/nav";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Sign-in and domains" };

/**
 * Who may sign in to the tenant: the login policy (TEMPA-067) and the bootstrap admins and Entra directories
 * for platform owners of the whole tenant, and the verified e-mail domains for whoever manages them there.
 */
export default async function SignInPage() {
  const me = await getViewer();
  if (!me) return null;
  const owner = tenantOwner(me.roles);
  const domainsToo = domainOwner(me.roles);
  if (!owner && !domainsToo) {
    return <NoAccess section="Sign-in and domains" roles="platform owners of the whole organisation" />;
  }
  const [settings, domains, nodes] = await Promise.all([
    owner ? load((api) => api.tenantSettings()) : null,
    domainsToo ? load((api) => api.domains()) : null,
    domainsToo ? load((api) => api.nodes()) : null,
  ]);
  const nodeOptions = nodes && "data" in nodes ? nodes.data.nodes : [];
  return (
    <>
      <PageHeader
        eyebrow="Settings"
        title="Sign-in and domains"
        description="Which logins may sign in to your organisation, how long a sign-in lasts, and the e-mail domains people can join with."
      />
      <SubNav
        label="Settings"
        links={settingsTabs(moduleLinks("settingsLinks", me))}
        current="/settings/sign-in"
      />
      {settings && "error" in settings ? (
        <ApiErrorState error={settings.error} what="the tenant settings" />
      ) : null}
      {settings && "data" in settings && settings.data.platform.login_policy ? (
        <Card
          id="login-policy"
          title="Login policy"
          description="Which logins may sign in to this tenant, how long a sign-in lasts, and whether the login must prove a second factor"
          className="mb-4"
        >
          <QueryProvider>
            <LoginPolicyView
              initial={settings.data.platform.login_policy}
              custom={settings.data.sources.login_policy === "tenant"}
            />
          </QueryProvider>
        </Card>
      ) : null}
      {domains ? (
        <Card
          id="domains"
          title="Domains"
          description="Your company's e-mail domains, verified by a DNS record: people who sign in with a verified address there can join this tenant"
          className="mb-4"
        >
          {"error" in domains ? (
            <ApiErrorState error={domains.error} what="the domains" />
          ) : (
            <QueryProvider>
              <DomainsView initial={domains.data} nodes={nodeOptions} />
            </QueryProvider>
          )}
        </Card>
      ) : null}
      {settings && "data" in settings ? (
        <Card
          id="admins"
          title="Admins and directories"
          description="Read-only; where each value comes from: the tenant, the environment (home tenant) or the default"
        >
          <SignInSettingsTable settings={settings.data} />
        </Card>
      ) : null}
    </>
  );
}
