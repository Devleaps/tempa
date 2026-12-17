"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { AccountLogin, AccountLogins } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { formatDateTime } from "@/lib/format";
import { providerLabel } from "./connection-tables";
import { Dialog } from "./dialog";
import { TableFrame, dangerButtonClass, secondaryButtonClass, td, th } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
const KEY = ["account-logins"];
const smallDanger = `${dangerButtonClass} h-8 px-3 text-xs`;

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

/**
 * The person's logins (TEMPA-212) with Remove (asks first; never the last one) and Add a login, which posts
 * to /api/account/logins/add: tempa-api runs the provider's sign-in and asks to confirm before adding it.
 */
export function LoginsView({ initial }: { initial: AccountLogins }) {
  const queryClient = useQueryClient();
  const { data, error } = useQuery({ queryKey: KEY, queryFn: () => api.myLogins(), initialData: initial });
  const [removing, setRemoving] = useState<AccountLogin | null>(null);
  const remove = useMutation({
    mutationFn: (login: AccountLogin) => api.removeLogin(login.id),
    onSuccess: () => setRemoving(null),
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
  const only = data.logins.length <= 1;

  return (
    <>
      {error ? (
        <p role="alert" className="mb-3 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {message(error)}
        </p>
      ) : null}
      <TableFrame label="Your logins">
        <thead>
          <tr>
            <th className={th}>Login</th>
            <th className={th}>Address</th>
            <th className={th}>Last used</th>
            <th className={th}>
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {data.logins.map((l) => (
            <tr key={l.id}>
              <td className={td}>{providerLabel(l.provider)}</td>
              <td className={`${td} break-all`}>{l.email ?? "unknown"}</td>
              <td className={td}>{l.last_login_at ? formatDateTime(l.last_login_at) : "never"}</td>
              <td className={`${td} text-right`}>
                <button
                  type="button"
                  className={smallDanger}
                  disabled={only || remove.isPending}
                  title={only ? "Your only login cannot be removed" : undefined}
                  onClick={() => {
                    remove.reset();
                    setRemoving(l);
                  }}
                  aria-label={`Remove the ${providerLabel(l.provider)} login`}
                >
                  Remove
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </TableFrame>

      {data.addable.length ? (
        <section className="mt-6">
          <h2 className="text-sm font-semibold text-fg">Add a login</h2>
          <p className="mt-1 text-sm text-fg-muted">
            Sign in with the other login; Tempa asks you to confirm before it is added to this account.
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            {data.addable.map((p) => (
              <form key={p.id} action="/api/account/logins/add" method="post">
                <input type="hidden" name="provider" value={p.id} />
                <button type="submit" className={secondaryButtonClass}>
                  Add {p.name}
                </button>
              </form>
            ))}
          </div>
        </section>
      ) : null}

      <Dialog
        open={removing !== null}
        onClose={() => setRemoving(null)}
        title={removing ? `Remove the ${providerLabel(removing.provider)} login?` : ""}
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setRemoving(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={dangerButtonClass}
              disabled={remove.isPending}
              onClick={() => removing && remove.mutate(removing)}
            >
              Remove
            </button>
          </>
        }
      >
        <p>You can no longer sign in to Tempa with it. Add it again here when you need it.</p>
        {remove.error ? (
          <p role="alert" className="mt-3 text-sm text-err">
            {message(remove.error)}
          </p>
        ) : null}
      </Dialog>
    </>
  );
}
