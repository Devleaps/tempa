import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { MyDevicesView } from "@/components/my-devices-view";
import { QueryProvider } from "@/components/query-provider";
import { PageHeader } from "@/components/ui";
import { load } from "@/lib/server-api";

export const metadata: Metadata = { title: "My devices" };

/**
 * The devices the viewer logged in with `tempa login` (TEMPA-277): for everyone signed in, only their own, in
 * the current tenant. Each with its CLI, whether its config is in sync, when it was last seen, and Revoke.
 */
export default async function MyDevicesPage() {
  const devices = await load((api) => api.myDevices());
  const latest = "data" in devices ? devices.data.latest_cli_version : null;
  return (
    <>
      <PageHeader
        eyebrow="Me"
        title="My devices"
        description={`The computers where you logged in to Tempa in this organisation, with what they last reported${latest ? ` (the latest Tempa CLI is ${latest})` : ""}. Revoke one you no longer use: its login ends at once.`}
      />
      {"error" in devices ? (
        <ApiErrorState error={devices.error} what="your devices" />
      ) : (
        <QueryProvider>
          <MyDevicesView initial={devices.data} />
        </QueryProvider>
      )}
    </>
  );
}
