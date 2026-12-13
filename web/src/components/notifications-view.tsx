"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { NotificationChange, NotificationSettings } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { NotificationSettingsForm } from "./notification-settings";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
const KEY = ["my-notifications"];

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

/**
 * The viewer's notification settings (TEMPA-279): every change is saved at once through the BFF proxy and the
 * answer replaces the shown state; the server renders the first state.
 */
export function NotificationsView({ initial }: { initial: NotificationSettings }) {
  const queryClient = useQueryClient();
  const { data } = useQuery({ queryKey: KEY, queryFn: () => api.myNotifications(), initialData: initial });
  const [status, setStatus] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: (change: NotificationChange) => api.setMyNotifications(change),
    onSuccess: (saved) => {
      queryClient.setQueryData(KEY, saved);
      setStatus("Saved.");
    },
    onError: () => setStatus(null),
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });

  return (
    <>
      <p role="status" aria-live="polite" className="sr-only">
        {status}
      </p>
      {save.error ? (
        <p role="alert" className="mb-3 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {message(save.error)}
        </p>
      ) : null}
      <NotificationSettingsForm
        settings={data}
        busy={save.isPending}
        onToggle={(kind, on) => save.mutate({ kinds: { [kind]: on } })}
        onReset={(kind) => save.mutate({ kinds: { [kind]: null } })}
        onDay={(day) => save.mutate({ digest_day: day })}
      />
    </>
  );
}
