"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { MyDevice, MyDeviceList } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { loginsToEnd } from "@/lib/devices";
import { Dialog } from "./dialog";
import { MyDevicesTable } from "./my-device-tables";
import { Mono, dangerButtonClass, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
const KEY = ["my-devices"];

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

/**
 * The viewer's own devices (TEMPA-277) with Revoke, which asks first: the device's Tempa login ends at once.
 * Reads and writes through TanStack Query and the BFF proxy; the server renders the first state.
 */
export function MyDevicesView({ initial }: { initial: MyDeviceList }) {
  const queryClient = useQueryClient();
  const { data, error } = useQuery({ queryKey: KEY, queryFn: () => api.myDevices(), initialData: initial });
  const [revoking, setRevoking] = useState<MyDevice | null>(null);
  const [status, setStatus] = useState<string | null>(null);

  const revoke = useMutation({
    mutationFn: (device: MyDevice) => api.revokeMyDevice(device.id, loginsToEnd(device)),
    onSuccess: (_, device) => {
      setRevoking(null);
      setStatus(`${device.name ?? "The device"} is revoked: it logs in again with tempa login.`);
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });

  return (
    <>
      <p role="status" aria-live="polite" className="sr-only">
        {status}
      </p>
      {status ? (
        <p className="mb-3 rounded-md border border-ok/40 px-3 py-2 text-sm text-fg" aria-hidden>
          {status}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="mb-3 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {message(error)}
        </p>
      ) : null}

      <MyDevicesTable
        devices={data.devices}
        busy={revoke.isPending ? (revoke.variables?.id ?? null) : null}
        onRevoke={(device) => {
          revoke.reset();
          setRevoking(device);
        }}
      />

      <Dialog
        open={revoking !== null}
        onClose={() => setRevoking(null)}
        title={revoking ? `Revoke ${revoking.name ?? "this device"}?` : ""}
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setRevoking(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={dangerButtonClass}
              disabled={revoke.isPending}
              onClick={() => revoking && revoke.mutate(revoking)}
            >
              Revoke
            </button>
          </>
        }
      >
        <p>
          Tempa stops working on this device at once: all its logins and tokens end, in this organisation. To
          use Tempa there again, run <Mono>tempa login</Mono> on it.
        </p>
        {revoking?.grouped_by_name ? (
          <p className="mt-3">
            This ends {loginsToEnd(revoking).length} logins that are listed together because the computer has
            the same name. If you use two computers with this name, log in again on the one you keep.
          </p>
        ) : null}
        {revoke.error ? (
          <p role="alert" className="mt-3 text-sm text-err">
            {message(revoke.error)}
          </p>
        ) : null}
      </Dialog>
    </>
  );
}
