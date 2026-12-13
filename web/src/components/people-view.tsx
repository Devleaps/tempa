"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Copy } from "lucide-react";
import { useState, type FormEvent } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type { Invitation, Member, MemberSource, NodeMembers, Role } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { SOURCE_HELP, SOURCE_LABELS, isEmail, isRevocable, personLabel, roleLabel } from "@/lib/people";
import { Dialog } from "./dialog";
import { InvitationsTable, MembersTable } from "./people-tables";
import { Card, buttonClass, dangerButtonClass, inputClass, labelClass, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

type Confirm =
  | { kind: "role"; member: Member; role: Role; source: MemberSource }
  | { kind: "invite"; invitation: Invitation };

/**
 * People on one node (TEMPA-064): members with each role and where it comes from, adding someone (invite by
 * e-mail, or grant to someone who already signed in), pending invites, and revoking roles granted in Tempa.
 * Reads and writes through TanStack Query and the BFF proxy; the server renders the first state.
 */
export function PeopleView({
  node,
  nodeName,
  initial,
}: {
  node: string;
  nodeName: string;
  initial: NodeMembers;
}) {
  const queryClient = useQueryClient();
  const key = ["members", node];
  const { data, error, isFetching } = useQuery({
    queryKey: key,
    queryFn: () => api.members(node),
    initialData: initial,
  });
  const [status, setStatus] = useState<string | null>(null);
  const [details, setDetails] = useState<Member | null>(null);
  const [confirm, setConfirm] = useState<Confirm | null>(null);
  const [shared, setShared] = useState<{ email: string; url: string } | null>(null);
  const assignable = data.assignable_roles;

  const done = (text: string) => {
    setStatus(text);
    void queryClient.invalidateQueries({ queryKey: key });
  };

  const invite = useMutation({
    mutationFn: (v: { email: string; role: Role }) => api.invite(node, v),
    onSuccess: (result) => {
      const { email, role } = result.invitation;
      if (result.accept_url) setShared({ email, url: result.accept_url });
      done(
        result.delivered
          ? `Invite mailed to ${email} as ${roleLabel(role)}.`
          : `Invite for ${email} as ${roleLabel(role)} created: share the link.`,
      );
    },
  });
  const grant = useMutation({
    mutationFn: (v: { email: string; role: Role }) => api.grantRole(node, v),
    onSuccess: (result, v) =>
      done(
        result.changed
          ? `${result.member.email} is now ${roleLabel(v.role)} on ${nodeName}.`
          : `${result.member.email} already had ${roleLabel(v.role)} here.`,
      ),
  });
  const revokeRole = useMutation({
    mutationFn: (v: { member: Member; role: Role; source: MemberSource }) =>
      api.revokeRole(node, v.member.user_id, v.role, v.source === "partner" ? "partner" : "manual"),
    onSuccess: (result, v) => {
      setConfirm(null);
      setDetails(result.member.roles.length ? result.member : null);
      done(`${roleLabel(v.role)} revoked from ${v.member.email}.`);
    },
  });
  const revokeInvite = useMutation({
    mutationFn: (invitation: Invitation) => api.revokeInvite(invitation.id),
    onSuccess: (_, invitation) => {
      setConfirm(null);
      done(`Invite for ${invitation.email} withdrawn; its link no longer works.`);
    },
  });

  return (
    <>
      <p role="status" aria-live="polite" className="sr-only">
        {status}
      </p>
      {status ? (
        <p className="mb-4 rounded-md border border-ok/40 px-3 py-2 text-sm text-fg" aria-hidden>
          {status}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="mb-4 rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {message(error)}
        </p>
      ) : null}

      <Card
        title="Members"
        description={`Roles on ${nodeName} itself; roles on a parent node apply here too.${isFetching ? " Updating…" : ""}`}
        className="mb-4"
      >
        <MembersTable members={data.members} assignable={assignable} onDetails={setDetails} />
      </Card>

      {assignable.length ? (
        <AddPerson
          assignable={assignable}
          busy={invite.isPending || grant.isPending}
          error={invite.error ?? grant.error}
          onInvite={(v) => {
            grant.reset();
            invite.mutate(v);
          }}
          onGrant={(v) => {
            invite.reset();
            grant.mutate(v);
          }}
        />
      ) : null}

      <Card title="Pending invites" description="Each link works once and for 7 days.">
        <InvitationsTable
          invitations={data.invitations}
          assignable={assignable}
          onRevoke={(invitation) => setConfirm({ kind: "invite", invitation })}
        />
      </Card>

      <Dialog
        open={details !== null && confirm === null}
        onClose={() => setDetails(null)}
        title={details ? personLabel(details) : ""}
        description={`Roles on ${nodeName}`}
      >
        {details ? (
          <ul className="flex flex-col gap-3">
            {details.roles.map((r) => (
              <li key={`${r.role}:${r.source}`} className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="font-medium text-fg">
                    {roleLabel(r.role)}{" "}
                    <span className="text-xs text-fg-muted">· {SOURCE_LABELS[r.source]}</span>
                  </p>
                  <p className="text-xs text-fg-muted">{SOURCE_HELP[r.source]}</p>
                </div>
                {isRevocable(r, assignable) ? (
                  <button
                    type="button"
                    className={`${dangerButtonClass} h-8 px-3 text-xs`}
                    onClick={() =>
                      setConfirm({ kind: "role", member: details, role: r.role, source: r.source })
                    }
                  >
                    Revoke
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        ) : null}
      </Dialog>

      <Dialog
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        title={confirm?.kind === "invite" ? "Withdraw this invite?" : "Revoke this role?"}
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setConfirm(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={dangerButtonClass}
              disabled={revokeRole.isPending || revokeInvite.isPending}
              onClick={() => {
                if (confirm?.kind === "role")
                  revokeRole.mutate({ member: confirm.member, role: confirm.role, source: confirm.source });
                if (confirm?.kind === "invite") revokeInvite.mutate(confirm.invitation);
              }}
            >
              {confirm?.kind === "invite" ? "Withdraw" : "Revoke"}
            </button>
          </>
        }
      >
        {confirm?.kind === "role" ? (
          <p>
            {`${confirm.member.email} loses ${roleLabel(confirm.role)} on ${nodeName} (${
              confirm.source === "partner"
                ? "given by your partner; the partner sees that you revoked it"
                : "granted in Tempa"
            }). A role they have from the config repo stays.`}
          </p>
        ) : confirm?.kind === "invite" ? (
          <p>The invite link for {confirm.invitation.email} stops working.</p>
        ) : null}
        {revokeRole.error || revokeInvite.error ? (
          <p role="alert" className="mt-3 text-sm text-err">
            {message(revokeRole.error ?? revokeInvite.error)}
          </p>
        ) : null}
      </Dialog>

      <ShareLink shared={shared} onClose={() => setShared(null)} />
    </>
  );
}

function AddPerson({
  assignable,
  busy,
  error,
  onInvite,
  onGrant,
}: {
  assignable: Role[];
  busy: boolean;
  error: unknown;
  onInvite: (v: { email: string; role: Role }) => void;
  onGrant: (v: { email: string; role: Role }) => void;
}) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>(assignable.includes("developer") ? "developer" : assignable[0]!);
  const [invalid, setInvalid] = useState(false);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const intent = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value");
    if (!isEmail(email)) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    (intent === "grant" ? onGrant : onInvite)({ email: email.trim(), role });
  };

  return (
    <Card
      title="Add someone"
      description="Invite an e-mail address, or grant the role right away to someone who has signed in to Tempa before."
      className="mb-4"
    >
      <form onSubmit={submit} className="grid gap-3 sm:grid-cols-[2fr_1fr_auto]" noValidate>
        <div>
          <label htmlFor="person-email" className={labelClass}>
            E-mail
          </label>
          <input
            id="person-email"
            type="email"
            autoComplete="off"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            aria-invalid={invalid}
            aria-describedby={invalid ? "person-email-error" : undefined}
            className={inputClass}
          />
          {invalid ? (
            <p id="person-email-error" className="mt-1 text-xs text-err">
              Enter an e-mail address.
            </p>
          ) : null}
        </div>
        <div>
          <label htmlFor="person-role" className={labelClass}>
            Role
          </label>
          <select
            id="person-role"
            value={role}
            onChange={(e) => setRole(e.target.value as Role)}
            className={inputClass}
          >
            {assignable.map((r) => (
              <option key={r} value={r}>
                {roleLabel(r)}
              </option>
            ))}
          </select>
        </div>
        <div className="flex flex-wrap items-end gap-2">
          <button type="submit" name="intent" value="invite" className={buttonClass} disabled={busy}>
            Invite
          </button>
          <button type="submit" name="intent" value="grant" className={secondaryButtonClass} disabled={busy}>
            Grant now
          </button>
        </div>
      </form>
      {error ? (
        <p role="alert" className="mt-3 text-sm text-err">
          {message(error)}
        </p>
      ) : null}
    </Card>
  );
}

function ShareLink({
  shared,
  onClose,
}: {
  shared: { email: string; url: string } | null;
  onClose: () => void;
}) {
  const [copied, setCopied] = useState(false);
  return (
    <Dialog
      open={shared !== null}
      onClose={() => {
        setCopied(false);
        onClose();
      }}
      title="Share the invite link"
      description={shared ? `No mail was sent. Send this link to ${shared.email} yourself.` : undefined}
      actions={
        <button
          type="button"
          className={buttonClass}
          onClick={() => {
            if (!shared) return;
            void navigator.clipboard?.writeText(shared.url).then(() => setCopied(true));
          }}
        >
          {copied ? <Check className="size-4" aria-hidden /> : <Copy className="size-4" aria-hidden />}
          {copied ? "Copied" : "Copy link"}
        </button>
      }
    >
      {shared ? (
        <>
          <label htmlFor="invite-link" className={labelClass}>
            Accept link
          </label>
          <input
            id="invite-link"
            readOnly
            value={shared.url}
            onFocus={(e) => e.currentTarget.select()}
            className={`${inputClass} font-mono text-xs`}
          />
          <p className="mt-2 text-xs text-fg-muted">
            It is shown only now, works once and expires in 7 days. Whoever opens it and signs in gets the
            role, so send it only to that person.
          </p>
        </>
      ) : null}
    </Dialog>
  );
}
