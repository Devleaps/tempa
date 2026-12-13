"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState, type FormEvent, type ReactNode } from "react";
import type { LimitKey, OperatorSettingsPatch, OperatorTenantDetail, TreeNode } from "@/lib/api-types";
import {
  LIMIT_LABELS,
  adminConsentUrl,
  limitsFromFields,
  parseDirectories,
  type ConsentApp,
} from "@/lib/operator";
import { describeWhy, profileSections } from "@/lib/why";
import { Dialog } from "./dialog";
import { TenantActionDialogs, message, operatorApi } from "./operator-actions";
import {
  FleetFacts,
  SupportAudit,
  SupportTree,
  TenantActionButtons,
  TenantFacts,
  type TenantAction,
} from "./operator-tables";
import { Badge, Card, Mono, buttonClass, inputClass, labelClass, secondaryButtonClass } from "./ui";

/**
 * One tenant for operators (TEMPA-057): its facts and lifecycle actions, its operator-only settings, and the
 * read-only support view, which is loaded (and recorded in the tenant's audit log) only when opened.
 */
export function OperatorTenantView({
  initial,
  consent = null,
  children,
}: {
  initial: OperatorTenantDetail;
  /** tempa-web's Entra app, for the admin consent links (TEMPA-061); null when Entra is not configured. */
  consent?: ConsentApp | null;
  /** The modules' cards for this tenant (their `operatorTenant` slot), after the operator settings. */
  children?: ReactNode;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const key = ["operator", "tenant", initial.id];
  const { data, error, isFetching } = useQuery({
    queryKey: key,
    queryFn: () => operatorApi.operatorTenant(initial.id),
    initialData: initial,
  });
  const [status, setStatus] = useState<string | null>(null);
  const [action, setAction] = useState<{ kind: TenantAction; tenant: OperatorTenantDetail } | null>(null);

  const refresh = (text: string) => {
    setStatus(text);
    void queryClient.invalidateQueries({ queryKey: ["operator"] });
  };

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
        title="Tenant"
        description={`Config sync and 429s are this replica's (${data.rate_limits.replica}).${isFetching ? " Updating…" : ""}`}
        actions={<TenantActionButtons tenant={data} onAction={(kind) => setAction({ kind, tenant: data })} />}
        className="mb-4"
      >
        <TenantFacts tenant={data} />
      </Card>

      <OperatorSettingsEditor
        tenant={data}
        onSaved={(t) => {
          queryClient.setQueryData(key, t);
          refresh(
            t.changed && (t.changed.set.length || t.changed.cleared.length)
              ? `Saved: ${[...t.changed.set, ...t.changed.cleared].join(", ")}.`
              : "Nothing changed.",
          );
        }}
      />

      {children}

      <ConsentLinks directories={data.operator_settings.entra_tenant_ids} app={consent} />

      <SupportView tenantId={data.id} />

      <TenantActionDialogs
        action={action}
        onClose={() => setAction(null)}
        onDone={(text, kind) => {
          if (kind === "delete") {
            router.push("/operator");
            return;
          }
          refresh(text);
        }}
      />
    </>
  );
}

function OperatorSettingsEditor({
  tenant,
  onSaved,
}: {
  tenant: OperatorTenantDetail;
  onSaved: (tenant: OperatorTenantDetail) => void;
}) {
  const [directories, setDirectories] = useState(tenant.operator_settings.entra_tenant_ids.join("\n"));
  const [fields, setFields] = useState<Partial<Record<LimitKey, string>>>(() =>
    Object.fromEntries(tenant.limits.map((l) => [l.key, l.override === null ? "" : String(l.override)])),
  );
  const [problem, setProblem] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (patch: OperatorSettingsPatch) => operatorApi.operatorSettings(tenant.id, patch),
    onSuccess: onSaved,
  });

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const parsed = parseDirectories(directories);
    const limits = limitsFromFields(fields);
    if (parsed.invalid.length) {
      setProblem(`Not a directory id: ${parsed.invalid.join(", ")}`);
      return;
    }
    if (limits.invalid.length) {
      setProblem(`Not a whole number of 0 or more: ${limits.invalid.map((k) => LIMIT_LABELS[k]).join(", ")}`);
      return;
    }
    setProblem(null);
    save.mutate({ entra_tenant_ids: parsed.ids.length ? parsed.ids : null, limits: limits.limits });
  };

  return (
    <Card
      title="Operator settings"
      description="What the tenant cannot change itself. Saved changes are recorded in the tenant's and the home tenant's audit log."
      className="mb-4"
    >
      <form onSubmit={submit} className="flex flex-col gap-4" noValidate>
        <div>
          <label htmlFor="operator-directories" className={labelClass}>
            Entra directories (one id per line): sign-ins from them belong to this tenant
          </label>
          <textarea
            id="operator-directories"
            rows={3}
            value={directories}
            onChange={(e) => setDirectories(e.target.value)}
            className={`${inputClass} h-auto py-2 font-mono text-xs`}
          />
          {tenant.home ? (
            <p className="mt-1 text-xs text-fg-muted">
              The installation&apos;s own directory always belongs to the home tenant, listed here or not.
            </p>
          ) : null}
        </div>
        <fieldset>
          <legend className={labelClass}>
            Rate limits per minute per replica: empty keeps the default, 0 turns the limit off
          </legend>
          <div className="grid gap-3 sm:grid-cols-2">
            {tenant.limits.map((limit) => (
              <div key={limit.key}>
                <label htmlFor={`limit-${limit.key}`} className="mb-1 block text-xs text-fg">
                  {LIMIT_LABELS[limit.key]}
                </label>
                <input
                  id={`limit-${limit.key}`}
                  inputMode="numeric"
                  placeholder={`default ${limit.default}`}
                  value={fields[limit.key] ?? ""}
                  onChange={(e) => setFields({ ...fields, [limit.key]: e.target.value })}
                  className={`${inputClass} tempa-num`}
                />
              </div>
            ))}
          </div>
        </fieldset>
        {problem || save.error ? (
          <p role="alert" className="text-sm text-err">
            {problem ?? message(save.error)}
          </p>
        ) : null}
        <div>
          <button type="submit" className={buttonClass} disabled={save.isPending}>
            Save operator settings
          </button>
        </div>
      </form>
    </Card>
  );
}

/**
 * Admin consent links for the tenant's Entra directories (TEMPA-061), read-only: an operator sends the link to a
 * global admin of the customer's directory, who consents to Tempa's app registration for the organisation.
 * The builder makes the link for a directory that is not assigned yet. Nothing here changes any setting.
 */
export function ConsentLinks({ directories, app }: { directories: string[]; app: ConsentApp | null }) {
  const [other, setOther] = useState("");
  const built = app ? adminConsentUrl(other, app) : null;
  return (
    <Card
      title="Admin consent"
      description="Before people of a customer's Entra directory can sign in with Microsoft, a global admin of that directory consents to Tempa once, with this link."
      className="mb-4"
    >
      {!app ? (
        <p className="text-sm text-fg-muted">Microsoft sign-in is not configured for tempa-web.</p>
      ) : (
        <div className="flex flex-col gap-4">
          {!app.multiTenant ? (
            <p className="text-sm text-fg-muted">
              Microsoft sign-in for any organisation is off (<Mono>TEMPA_WEB_ENTRA_MULTI_TENANT</Mono>): only
              the installation&apos;s own directory can sign in until it is on.
            </p>
          ) : null}
          {directories.length ? (
            <ul className="flex flex-col gap-2 text-sm">
              {directories.map((directory) => (
                <ConsentRow key={directory} directory={directory} url={adminConsentUrl(directory, app)} />
              ))}
            </ul>
          ) : (
            <p className="text-sm text-fg-muted">No Entra directories are assigned to this tenant.</p>
          )}
          <div>
            <label htmlFor="consent-directory" className={labelClass}>
              Link for another directory id
            </label>
            <input
              id="consent-directory"
              value={other}
              onChange={(e) => setOther(e.target.value)}
              placeholder="00000000-0000-0000-0000-000000000000"
              className={`${inputClass} font-mono text-xs`}
              autoComplete="off"
            />
            {other.trim() && !built ? (
              <p className="mt-1 text-xs text-err">Not a directory id.</p>
            ) : built ? (
              <ul className="mt-2 text-sm">
                <ConsentRow directory={other.trim().toLowerCase()} url={built} />
              </ul>
            ) : null}
          </div>
        </div>
      )}
    </Card>
  );
}

function ConsentRow({ directory, url }: { directory: string; url: string | null }) {
  return (
    <li className="flex flex-col gap-1">
      <Mono>{directory}</Mono>
      {url ? (
        <input
          readOnly
          value={url}
          aria-label={`Admin consent link for ${directory}`}
          onFocus={(e) => e.currentTarget.select()}
          className={`${inputClass} font-mono text-xs`}
        />
      ) : (
        <span className="text-xs text-err">Not a directory id.</span>
      )}
    </li>
  );
}

function SupportView({ tenantId }: { tenantId: string }) {
  const [open, setOpen] = useState(false);
  const [node, setNode] = useState<TreeNode | null>(null);
  const support = useQuery({
    queryKey: ["operator", "support", tenantId],
    queryFn: () => operatorApi.tenantSupport(tenantId),
    enabled: open,
    staleTime: Infinity, // every load is recorded in the tenant's audit log: only on request
    refetchOnWindowFocus: false,
  });
  const profile = useQuery({
    queryKey: ["operator", "support", tenantId, "effective", node?.id],
    queryFn: () => operatorApi.tenantSupportEffective(tenantId, node!.id),
    enabled: node !== null,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  return (
    <Card
      title="Support view"
      description="Read-only: what the tenant's platform owner would see, without signing in as anyone. Opening it is recorded in the tenant's audit log."
      actions={
        open ? (
          <button type="button" className={secondaryButtonClass} onClick={() => void support.refetch()}>
            Reload
          </button>
        ) : (
          <button type="button" className={buttonClass} onClick={() => setOpen(true)}>
            Open the support view
          </button>
        )
      }
    >
      {!open ? (
        <p className="text-sm text-fg-muted">The tree, config versions, fleet and recent audit entries.</p>
      ) : support.error ? (
        <p role="alert" className="text-sm text-err">
          {message(support.error)}
        </p>
      ) : !support.data ? (
        <p className="text-sm text-fg-muted">Loading…</p>
      ) : (
        <div className="flex flex-col gap-6">
          <section aria-labelledby="support-tree">
            <h3 id="support-tree" className="mb-2 text-sm font-semibold">
              Tree
            </h3>
            <SupportTree nodes={support.data.tree} onProfile={setNode} />
          </section>
          <section aria-labelledby="support-config">
            <h3 id="support-config" className="mb-2 text-sm font-semibold">
              Config versions
            </h3>
            <ul className="flex flex-col gap-1 text-sm">
              {support.data.config_versions.map((v) => (
                <li key={v.sha}>
                  <Mono>{v.sha.slice(0, 12)}</Mono>{" "}
                  <Badge tone={v.status === "live" ? "ok" : v.status === "invalid" ? "err" : "neutral"}>
                    {v.status}
                  </Badge>
                  {v.errors.length ? (
                    <span className="ml-2 text-xs text-err">{v.errors.length} errors</span>
                  ) : null}
                </li>
              ))}
              {!support.data.config_versions.length ? <li className="text-fg-muted">None yet</li> : null}
            </ul>
          </section>
          <section aria-labelledby="support-fleet">
            <h3 id="support-fleet" className="mb-2 text-sm font-semibold">
              Fleet
            </h3>
            <FleetFacts fleet={support.data.fleet} />
          </section>
          <section aria-labelledby="support-audit">
            <h3 id="support-audit" className="mb-2 text-sm font-semibold">
              Recent audit entries
            </h3>
            <SupportAudit entries={support.data.audit} />
          </section>
        </div>
      )}

      <Dialog
        open={node !== null}
        onClose={() => setNode(null)}
        title={node ? `Effective profile of ${node.name}` : ""}
        description={node ? <Mono>{node.path}</Mono> : undefined}
      >
        {profile.error ? (
          <p role="alert" className="text-sm text-err">
            {message(profile.error)}
          </p>
        ) : !profile.data ? (
          <p className="text-fg-muted">Loading…</p>
        ) : (
          <div className="flex max-h-[60vh] flex-col gap-4 overflow-y-auto">
            <p className="text-xs text-fg-muted">
              Config version <Mono>{profile.data.version}</Mono>
            </p>
            {profileSections(profile.data.profile, profile.data.sources).map((section) => (
              <section key={section.key}>
                <h3 className="text-sm font-semibold">{section.title}</h3>
                {section.rules ? (
                  <p className="text-xs text-fg-muted">
                    allow {section.rules.allow.length} · ask {section.rules.ask.length} · deny{" "}
                    {section.rules.deny.length}
                  </p>
                ) : section.items.length ? (
                  <ul className="mt-1 flex flex-col gap-1">
                    {section.items.map((item) => (
                      <li key={item.key} className="text-xs">
                        <Mono className="text-fg">{item.name}</Mono>{" "}
                        <span className="text-fg-muted">{describeWhy(item.why)}</span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-xs text-fg-muted">None</p>
                )}
              </section>
            ))}
          </div>
        )}
      </Dialog>
    </Card>
  );
}
