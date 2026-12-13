"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { JoinRequest, JoinRequestList } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { Dialog } from "./dialog";
import { JoinRequestsTable } from "./domain-tables";
import { Card, dangerButtonClass, secondaryButtonClass } from "./ui";

const api = createApiClient({ baseUrl: BFF_PREFIX });
const KEY = ["join-requests"];

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

/**
 * Pending requests to join through a verified domain (TEMPA-065) that the viewer may decide, on top of the
 * People view. Approving gives the person developer on the request's node; denying is final for that person
 * (invite them instead).
 */
export function JoinRequestsView({ initial }: { initial: JoinRequestList }) {
  const queryClient = useQueryClient();
  const { data, error } = useQuery({
    queryKey: KEY,
    queryFn: () => api.joinRequests(),
    initialData: initial,
  });
  const [status, setStatus] = useState<string | null>(null);
  const [denying, setDenying] = useState<JoinRequest | null>(null);

  const done = (text: string) => {
    setStatus(text);
    void queryClient.invalidateQueries({ queryKey: KEY });
    void queryClient.invalidateQueries({ queryKey: ["members"] });
  };
  const approve = useMutation({
    mutationFn: (r: JoinRequest) => api.approveJoinRequest(r.id),
    onSuccess: (result) =>
      done(`${result.join_request.email} is now developer on ${result.join_request.node}.`),
  });
  const deny = useMutation({
    mutationFn: (r: JoinRequest) => api.denyJoinRequest(r.id),
    onSuccess: (result) => {
      setDenying(null);
      done(`Request of ${result.join_request.email} denied.`);
    },
  });

  if (!data.join_requests.length && !status) return null;
  const failure = approve.error ?? error;
  return (
    <Card
      id="join-requests"
      title="Join requests"
      description="People who signed in with a verified address at one of the tenant's domains and ask to join."
      className="mb-4"
    >
      <p role="status" aria-live="polite" className="sr-only">
        {status}
      </p>
      {status ? (
        <p className="mb-3 rounded-md border border-ok/40 px-3 py-2 text-sm text-fg" aria-hidden>
          {status}
        </p>
      ) : null}
      {failure ? (
        <p role="alert" className="mb-3 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {message(failure)}
        </p>
      ) : null}
      <JoinRequestsTable
        requests={data.join_requests}
        busy={approve.isPending || deny.isPending}
        onApprove={(r) => approve.mutate(r)}
        onDeny={setDenying}
      />
      <Dialog
        open={denying !== null}
        onClose={() => setDenying(null)}
        title="Deny this request?"
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setDenying(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={dangerButtonClass}
              disabled={deny.isPending}
              onClick={() => denying && deny.mutate(denying)}
            >
              Deny
            </button>
          </>
        }
      >
        <p>
          {denying?.email} gets no role and is not asked about again when they sign in. You can still invite
          them later.
        </p>
        {deny.error ? (
          <p role="alert" className="mt-3 text-sm text-err">
            {message(deny.error)}
          </p>
        ) : null}
      </Dialog>
    </Card>
  );
}
