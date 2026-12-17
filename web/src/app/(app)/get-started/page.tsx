import type { Metadata } from "next";
import { GetStartedView } from "@/components/get-started-view";
import { PageHeader } from "@/components/ui";
import { harnessGuides, loginTenant } from "@/lib/get-started";
import { getMyTenants, getViewer } from "@/lib/server-api";

export const metadata: Metadata = { title: "Get started" };

/**
 * How to install Tempa in each coding harness, log in and check it works: for everyone signed in, developers
 * first. The login names the tenant the viewer works in when it is not their sign-in's own.
 */
export default async function GetStartedPage() {
  const [me, tenants] = await Promise.all([getViewer(), getMyTenants()]);
  if (!me) return null;
  const tenantName = tenants?.tenants.find((t) => t.id === me.tenant)?.name ?? null;
  return (
    <>
      <PageHeader
        eyebrow="Get started"
        title="Install Tempa in your harness"
        description="Pick the coding agent you use: what you need, the commands to install and log in, and how to check it works."
      />
      <GetStartedView guides={harnessGuides()} tenant={loginTenant(me)} tenantName={tenantName} />
    </>
  );
}
