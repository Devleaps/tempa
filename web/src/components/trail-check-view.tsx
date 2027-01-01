"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { createApiClient } from "@/lib/api";
import { BFF_PREFIX } from "@/lib/bff";
import { shortSha } from "@/lib/trail-commits";
import {
  type CheckedCommit,
  type DeclarationBody,
  type DeclarationKind,
  KINDS,
  type TrailCheckDetail,
  declarable,
  declarationFromForm,
} from "@/lib/trail-checks";
import { FormAlert } from "./form-alert";
import { CheckHistory, CheckedCommitTable, Declarations, ResultBadge } from "./trail-checks";
import { Card, Mono, buttonClass, inputClass, labelClass } from "./ui";

const api = createApiClient({ baseUrl: BFF_PREFIX });

/** How often an open pull request is read again: uploads and pushes show without a reload. */
const REFRESH_MS = 30_000;

function DeclareForm({
  commits,
  busy,
  error,
  onSubmit,
}: {
  commits: CheckedCommit[];
  busy: boolean;
  error: unknown;
  onSubmit: (body: DeclarationBody) => void;
}) {
  const [chosen, setChosen] = useState<readonly string[]>([]);
  const [kind, setKind] = useState<DeclarationKind | null>(null);
  const [reason, setReason] = useState("");
  const [invalid, setInvalid] = useState<string | null>(null);
  const toggle = (sha: string) =>
    setChosen(chosen.includes(sha) ? chosen.filter((c) => c !== sha) : [...chosen, sha]);
  return (
    <form
      className="flex flex-col gap-4"
      noValidate
      aria-label="Declare commits"
      onSubmit={(e) => {
        e.preventDefault();
        // A commit that got its trail meanwhile no longer needs one.
        const open = chosen.filter((sha) => commits.some((c) => c.sha === sha));
        const body = declarationFromForm({ kind, reason, commits: open });
        if ("error" in body) return setInvalid(body.error);
        setInvalid(null);
        onSubmit(body);
      }}
    >
      <FormAlert error={invalid ? new Error(invalid) : error} />
      <fieldset className="flex flex-col gap-1">
        <legend className={labelClass}>Commits</legend>
        {commits.map(({ sha }) => (
          <label key={sha} className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={chosen.includes(sha)} onChange={() => toggle(sha)} />
            <Mono>{shortSha(sha)}</Mono>
          </label>
        ))}
      </fieldset>
      <fieldset className="flex flex-col gap-1">
        <legend className={labelClass}>How they were made</legend>
        {(Object.keys(KINDS) as DeclarationKind[]).map((value) => (
          <label key={value} className="flex items-center gap-2 text-sm">
            <input
              type="radio"
              name="declaration-kind"
              value={value}
              checked={kind === value}
              onChange={() => setKind(value)}
            />
            {KINDS[value].label}
          </label>
        ))}
      </fieldset>
      <div className="flex flex-col gap-1">
        <label htmlFor="declaration-reason" className={labelClass}>
          Reason
        </label>
        <textarea
          id="declaration-reason"
          className={`${inputClass} min-h-20`}
          maxLength={1000}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          aria-describedby="declaration-help"
        />
        <p id="declaration-help" className="text-xs text-fg-muted">
          {kind ? `${KINDS[kind].help} ` : ""}Kept with your name and the time. It cannot be changed or
          removed, and it does not cover commits pushed later.
        </p>
      </div>
      <div>
        <button type="submit" className={buttonClass} disabled={busy}>
          {busy ? "Declaring…" : "Declare"}
        </button>
      </div>
    </form>
  );
}

/** One pull request's check: what every commit rests on, and the form to account for what has no trail. */
export function TrailCheckView({ initial }: { initial: TrailCheckDetail }) {
  const queryClient = useQueryClient();
  const key = ["trail-check", initial.id];
  const { data } = useQuery({
    queryKey: key,
    queryFn: () => api.trailCheck(initial.id),
    initialData: initial,
    refetchInterval: initial.status === "open" ? REFRESH_MS : false,
  });
  const declare = useMutation({
    mutationFn: (body: DeclarationBody) => api.declareCommits(initial.id, body),
    onSuccess: (result) => queryClient.setQueryData(key, result),
    // A push may have replaced the commits: show what is there now.
    onError: () => queryClient.invalidateQueries({ queryKey: key }),
  });
  const open = data.status === "open" ? declarable(data.commits) : [];
  return (
    <div className="flex flex-col gap-4">
      <Card title="Check" description={data.status === "open" ? "As of now" : "When it was closed"}>
        <p role="status" className="flex flex-wrap items-baseline gap-2 text-sm">
          <ResultBadge result={data.result} />
          {data.result?.description ?? "The commits have not been read yet."}
        </p>
      </Card>
      {open.length ? (
        <Card
          title="Account for commits"
          description="A trail that is on its way needs nothing. For a commit without one, say how it was made"
        >
          <DeclareForm
            key={data.declarations.length}
            commits={open}
            busy={declare.isPending}
            error={declare.error}
            onSubmit={(body) => declare.mutate(body)}
          />
        </Card>
      ) : null}
      <Card
        title="Commits"
        description={`${data.commits.length}${data.truncated ? " of more than that: too many to check" : ""}`}
      >
        <CheckedCommitTable commits={data.commits} />
      </Card>
      <Card title="Declarations" description="Who accounted for a commit without a trail, and why">
        <Declarations declarations={data.declarations} />
      </Card>
      <Card title="What the check said" description="Every change, the newest first">
        <CheckHistory history={data.history} />
      </Card>
    </div>
  );
}
