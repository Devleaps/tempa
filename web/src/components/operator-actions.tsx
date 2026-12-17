"use client";

import { useMutation } from "@tanstack/react-query";
import { Check, Copy } from "lucide-react";
import { useState, type FormEvent } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import type {
  BilledTo,
  ClientRole,
  CreatedTenant,
  NewClient,
  NewOperatorTenant,
  OperatorTenant,
} from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { deleteConfirmed, parseDirectories, tenantIdProblem } from "@/lib/operator";
import { isEmail, parseColleagues, roleLabel } from "@/lib/people";

/** As tempa-api allows at create (TEMPA-253). */
const MAX_COLLEAGUES = 20;
import { Dialog } from "./dialog";
import type { TenantAction } from "./operator-tables";
import { buttonClass, dangerButtonClass, inputClass, labelClass, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
export const operatorApi = createApiClient({ baseUrl: BFF_PREFIX });

export function message(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    if (err.forbidden) return "Only the installation's operators may do this.";
    return err.detail;
  }
  return "Something went wrong. Try again.";
}

function ErrorLine({ error }: { error: unknown }) {
  return error ? (
    <p role="alert" className="mt-3 text-sm text-err">
      {message(error)}
    </p>
  ) : null;
}

/**
 * Suspend (with the operators' reason), reactivate and delete (typed confirmation) one tenant, each behind
 * a dialog. `onDone` gets a sentence for the status line and refreshes the views.
 */
export function TenantActionDialogs({
  action,
  onClose,
  onDone,
}: {
  action: { kind: TenantAction; tenant: OperatorTenant } | null;
  onClose: () => void;
  onDone: (text: string, kind: TenantAction, tenant: OperatorTenant) => void;
}) {
  const [reason, setReason] = useState("");
  const [typed, setTyped] = useState("");
  const tenant = action?.tenant;

  const close = () => {
    setReason("");
    setTyped("");
    suspend.reset();
    reactivate.reset();
    remove.reset();
    onClose();
  };
  const suspend = useMutation({
    mutationFn: (v: { id: string; reason: string }) => operatorApi.suspendTenant(v.id, v.reason || undefined),
    onSuccess: (t) => {
      close();
      onDone(`${t.name} is suspended: every request of it is refused until you reactivate it.`, "suspend", t);
    },
  });
  const reactivate = useMutation({
    mutationFn: (id: string) => operatorApi.reactivateTenant(id),
    onSuccess: (t) => {
      close();
      onDone(`${t.name} is active again.`, "reactivate", t);
    },
  });
  const remove = useMutation({
    mutationFn: (v: { id: string; confirm: string }) => operatorApi.deleteTenant(v.id, v.confirm),
    onSuccess: (result) => {
      const deleted = tenant;
      close();
      if (deleted) {
        onDone(
          `${result.tenant} is deleted. Telemetry: ${
            result.telemetry === "deleted" ? "deleted in ClickHouse" : "pending, see below"
          }.${
            result.audit_log === "pending"
              ? " Its audit log is erased by the daily purge job; until then it is listed as deleting."
              : ""
          }`,
          "delete",
          deleted,
        );
      }
    },
  });

  const submitSuspend = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (tenant) suspend.mutate({ id: tenant.id, reason: reason.trim() });
  };
  const submitDelete = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (tenant && deleteConfirmed(typed, tenant.id)) remove.mutate({ id: tenant.id, confirm: typed.trim() });
  };

  return (
    <>
      <Dialog
        open={action?.kind === "suspend"}
        onClose={close}
        title={tenant ? `Suspend ${tenant.name}?` : ""}
        description="Nothing is lost. Its people and devices get 403 and its telemetry is refused until you reactivate it; developers keep working on their cached profiles."
      >
        <form onSubmit={submitSuspend}>
          <label htmlFor="suspend-reason" className={labelClass}>
            Reason (for operators only, never shown to the tenant)
          </label>
          <input
            id="suspend-reason"
            maxLength={500}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            className={inputClass}
          />
          <ErrorLine error={suspend.error} />
          <div className="mt-4 flex flex-wrap justify-end gap-2">
            <button type="button" className={secondaryButtonClass} onClick={close}>
              Cancel
            </button>
            <button type="submit" className={dangerButtonClass} disabled={suspend.isPending}>
              Suspend
            </button>
          </div>
        </form>
      </Dialog>

      <Dialog
        open={action?.kind === "reactivate"}
        onClose={close}
        title={tenant ? `Reactivate ${tenant.name}?` : ""}
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={close}>
              Cancel
            </button>
            <button
              type="button"
              className={buttonClass}
              disabled={reactivate.isPending}
              onClick={() => tenant && reactivate.mutate(tenant.id)}
            >
              Reactivate
            </button>
          </>
        }
      >
        <p>
          Its people, devices and telemetry are accepted again at once (other replicas within 30 seconds).
        </p>
        <ErrorLine error={reactivate.error} />
      </Dialog>

      <Dialog
        open={action?.kind === "delete"}
        onClose={close}
        title={tenant ? `Delete ${tenant.name} for good?` : ""}
        description="All of its data, its audit log, the accounts only it used and its telemetry. This cannot be undone: export it first."
      >
        <form onSubmit={submitDelete}>
          <label htmlFor="delete-confirm" className={labelClass}>
            Type the tenant id <span className="font-mono text-fg">{tenant?.id}</span> to confirm
          </label>
          <input
            id="delete-confirm"
            autoComplete="off"
            spellCheck={false}
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            className={`${inputClass} font-mono`}
          />
          <ErrorLine error={remove.error} />
          <div className="mt-4 flex flex-wrap justify-end gap-2">
            <button type="button" className={secondaryButtonClass} onClick={close}>
              Cancel
            </button>
            <button
              type="submit"
              className={dangerButtonClass}
              disabled={!tenant || !deleteConfirmed(typed, tenant.id) || remove.isPending}
            >
              Delete everything
            </button>
          </div>
        </form>
      </Dialog>
    </>
  );
}

/** What a create dialog hands on: the new tenant's name and its first platform owner's invite. */
export type Created = Pick<CreatedTenant, "name" | "platform_owner_invite">;

/** The plan and payer fields of a create dialog (TEMPA-253): the plans to offer and whether to ask who pays. */
export interface PlanChoice {
  plans: readonly { id: string; name: string }[];
  defaultPlan: string;
  /** Ask who pays (only once billing is configured). */
  payer: boolean;
  /**
   * The operators' dialog: the partners a new tenant can be a client of. Who pays is then asked only once a
   * partner is chosen (a tenant without one pays for itself).
   */
  partners?: readonly { id: string; name: string }[];
}

/** The body a create dialog sends: a partner's client (with colleagues) or an operator's tenant (with a partner). */
export type CreateBody = NewClient & NewOperatorTenant;

/**
 * Create a tenant: id, name, Entra directories, an optional first platform owner (who gets an invite). The
 * operator console creates tenants; a partner's clients page passes its own `create` (TEMPA-168), where the
 * directories become requests the operators approve, and `planChoice` for the plan and payer (TEMPA-253).
 * `colleagues`: a partner names its own people who get a role in the new client (TEMPA-253).
 */
export function CreateTenantDialog<T extends Created = CreatedTenant>({
  open,
  onClose,
  onCreated,
  create: createTenant,
  title = "Create a tenant",
  description = "It starts active with its tenant node and no config. Logins come from the Entra directories you give it.",
  directoriesLabel = "Entra directory ids (one per line, optional)",
  planChoice,
  colleagues: colleagueRoles,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: (tenant: T) => void;
  create?: (body: CreateBody) => Promise<T>;
  title?: string;
  description?: string;
  directoriesLabel?: string;
  planChoice?: PlanChoice;
  /** The roles the partner's own people can get at create; absent: no colleagues field. */
  colleagues?: readonly ClientRole[];
}) {
  const [id, setId] = useState("");
  const [name, setName] = useState("");
  const [directories, setDirectories] = useState("");
  const [owner, setOwner] = useState("");
  const [plan, setPlan] = useState("");
  const [partner, setPartner] = useState("");
  const [payer, setPayer] = useState<BilledTo>("client");
  const [people, setPeople] = useState("");
  const [peopleRole, setPeopleRole] = useState<ClientRole>("developer");
  const [problems, setProblems] = useState<Record<string, string>>({});
  const create = useMutation({
    mutationFn: (body: CreateBody) =>
      createTenant ? createTenant(body) : (operatorApi.createTenant(body) as Promise<unknown> as Promise<T>),
    onSuccess: (tenant) => {
      setId("");
      setName("");
      setDirectories("");
      setOwner("");
      setPlan("");
      setPartner("");
      setPayer("client");
      setPeople("");
      setPeopleRole("developer");
      onCreated(tenant);
    },
  });
  // The operators' dialog asks who pays only for a partner's client.
  const asksPayer = Boolean(planChoice?.payer && (!planChoice.partners || partner));

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const found: Record<string, string> = {};
    const idProblem = tenantIdProblem(id.trim());
    if (idProblem) found.id = idProblem;
    if (!name.trim()) found.name = "Give the tenant a name.";
    const parsed = parseDirectories(directories);
    if (parsed.invalid.length) found.directories = `Not a directory id: ${parsed.invalid.join(", ")}`;
    if (owner.trim() && !isEmail(owner)) found.owner = "Enter an e-mail address.";
    const named = parseColleagues(people, peopleRole);
    if (named.invalid.length) found.people = `Not an e-mail address: ${named.invalid.join(", ")}`;
    else if (named.colleagues.length > MAX_COLLEAGUES) found.people = `At most ${MAX_COLLEAGUES} people.`;
    setProblems(found);
    if (Object.keys(found).length) return;
    create.mutate({
      id: id.trim(),
      name: name.trim(),
      entra_tenant_ids: parsed.ids,
      ...(owner.trim() ? { platform_owner: owner.trim() } : {}),
      ...(planChoice && plan ? { plan } : {}),
      ...(planChoice?.partners && partner ? { partner_id: partner } : {}),
      ...(asksPayer ? { billed_to: payer } : {}),
      ...(colleagueRoles && named.colleagues.length ? { colleagues: named.colleagues } : {}),
    });
  };
  const defaultPlan = planChoice?.plans.find((p) => p.id === planChoice.defaultPlan)?.name;
  const payerLabels = planChoice?.partners
    ? {
        client: "The tenant itself, with its own subscription",
        partner: "Its partner, at the partner's wholesale price",
      }
    : {
        client: "The client, with its own subscription",
        partner: "You, at your wholesale price (in your seats)",
      };

  const field = (key: string) =>
    problems[key]
      ? { "aria-invalid": true, "aria-describedby": `create-${key}-error` }
      : { "aria-invalid": false };

  return (
    <Dialog
      open={open}
      onClose={() => {
        create.reset();
        setProblems({});
        onClose();
      }}
      title={title}
      description={description}
    >
      <form onSubmit={submit} noValidate className="flex flex-col gap-3">
        {(
          [
            ["id", "Tenant id", id, setId, "acme"],
            ["name", "Name", name, setName, "Acme"],
          ] as const
        ).map(([key, label, value, set, placeholder]) => (
          <div key={key}>
            <label htmlFor={`create-${key}`} className={labelClass}>
              {label}
            </label>
            <input
              id={`create-${key}`}
              value={value}
              placeholder={placeholder}
              autoComplete="off"
              onChange={(e) => set(e.target.value)}
              className={`${inputClass} ${key === "id" ? "font-mono" : ""}`}
              {...field(key)}
            />
            {problems[key] ? (
              <p id={`create-${key}-error`} className="mt-1 text-xs text-err">
                {problems[key]}
              </p>
            ) : null}
          </div>
        ))}
        <div>
          <label htmlFor="create-directories" className={labelClass}>
            {directoriesLabel}
          </label>
          <textarea
            id="create-directories"
            rows={2}
            value={directories}
            onChange={(e) => setDirectories(e.target.value)}
            className={`${inputClass} h-auto py-2 font-mono text-xs`}
            {...field("directories")}
          />
          {problems.directories ? (
            <p id="create-directories-error" className="mt-1 text-xs text-err">
              {problems.directories}
            </p>
          ) : null}
        </div>
        <div>
          <label htmlFor="create-owner" className={labelClass}>
            First platform owner (e-mail, optional; gets an invite)
          </label>
          <input
            id="create-owner"
            type="email"
            autoComplete="off"
            value={owner}
            onChange={(e) => setOwner(e.target.value)}
            className={inputClass}
            {...field("owner")}
          />
          {problems.owner ? (
            <p id="create-owner-error" className="mt-1 text-xs text-err">
              {problems.owner}
            </p>
          ) : null}
        </div>
        {planChoice ? (
          <div>
            <label htmlFor="create-plan" className={labelClass}>
              Plan
            </label>
            <select
              id="create-plan"
              value={plan}
              onChange={(e) => setPlan(e.target.value)}
              className={inputClass}
            >
              <option value="">Default ({defaultPlan ?? planChoice.defaultPlan})</option>
              {planChoice.plans.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </div>
        ) : null}
        {planChoice?.partners ? (
          <div>
            <label htmlFor="create-partner" className={labelClass}>
              Partner (optional; it manages the tenant as its client)
            </label>
            <select
              id="create-partner"
              value={partner}
              onChange={(e) => {
                setPartner(e.target.value);
                if (!e.target.value) setPayer("client");
              }}
              className={inputClass}
            >
              <option value="">No partner</option>
              {planChoice.partners.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name} ({p.id})
                </option>
              ))}
            </select>
          </div>
        ) : null}
        {asksPayer ? (
          <div>
            <label htmlFor="create-payer" className={labelClass}>
              Who pays
            </label>
            <select
              id="create-payer"
              value={payer}
              onChange={(e) => setPayer(e.target.value as BilledTo)}
              className={inputClass}
            >
              <option value="client">{payerLabels.client}</option>
              <option value="partner">{payerLabels.partner}</option>
            </select>
          </div>
        ) : null}
        {colleagueRoles ? (
          <div className="grid gap-3 sm:grid-cols-[1fr_auto]">
            <div>
              <label htmlFor="create-people" className={labelClass}>
                Your people to work in it (e-mails, optional; they signed in to Tempa once)
              </label>
              <textarea
                id="create-people"
                rows={2}
                value={people}
                onChange={(e) => setPeople(e.target.value)}
                className={`${inputClass} h-auto py-2 text-xs`}
                {...field("people")}
              />
              {problems.people ? (
                <p id="create-people-error" className="mt-1 text-xs text-err">
                  {problems.people}
                </p>
              ) : null}
            </div>
            <div>
              <label htmlFor="create-people-role" className={labelClass}>
                Their role
              </label>
              <select
                id="create-people-role"
                value={peopleRole}
                onChange={(e) => setPeopleRole(e.target.value as ClientRole)}
                className={inputClass}
              >
                {colleagueRoles.map((r) => (
                  <option key={r} value={r}>
                    {roleLabel(r)}
                  </option>
                ))}
              </select>
            </div>
          </div>
        ) : null}
        <ErrorLine error={create.error} />
        <div className="flex flex-wrap justify-end gap-2">
          <button type="button" className={secondaryButtonClass} onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className={buttonClass} disabled={create.isPending}>
            Create
          </button>
        </div>
      </form>
    </Dialog>
  );
}

/** The new tenant's single-use invite link, when no mail was sent: shown once, to copy and send. */
export function InviteLinkDialog({ tenant, onClose }: { tenant: Created | null; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  const invite = tenant?.platform_owner_invite;
  const url = invite?.accept_url;
  return (
    <Dialog
      open={Boolean(url)}
      onClose={() => {
        setCopied(false);
        onClose();
      }}
      title={`${tenant?.name ?? ""} is created`}
      description={invite ? `No mail was sent. Send this link to ${invite.email} yourself.` : undefined}
      actions={
        <button
          type="button"
          className={buttonClass}
          onClick={() => url && void navigator.clipboard?.writeText(url).then(() => setCopied(true))}
        >
          {copied ? <Check className="size-4" aria-hidden /> : <Copy className="size-4" aria-hidden />}
          {copied ? "Copied" : "Copy link"}
        </button>
      }
    >
      {url ? (
        <>
          <label htmlFor="tenant-invite-link" className={labelClass}>
            Platform owner invite link
          </label>
          <input
            id="tenant-invite-link"
            readOnly
            value={url}
            onFocus={(e) => e.currentTarget.select()}
            className={`${inputClass} font-mono text-xs`}
          />
          <p className="mt-2 text-xs text-fg-muted">
            It is shown only now and works once. They sign in through one of the tenant&apos;s directories and
            open it to become its platform owner.
          </p>
        </>
      ) : null}
    </Dialog>
  );
}
