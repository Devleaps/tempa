"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { createApiClient } from "@/lib/api";
import type { ConfigMode, ConfigSourceSettings, SourceTestResult, TenantSettings } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import {
  AUTH_LABELS,
  DEPLOY_KEY_STEPS,
  MODE_EFFECT,
  STORE_OFF,
  TOKEN_STEPS,
  authForUrl,
  authTypesFor,
  connectBody,
  credentialsMissing,
  fromForm,
  sourceError,
  sshKeyName,
  storedCredentials,
  testBody,
  testText,
  toForm,
  tokenName,
  urlScheme,
  type AuthType,
  type GitHubChoice,
  type SourceForm,
  type StoredCredentials,
} from "@/lib/git-source";
import { CONFIG_TEMPLATE_URL } from "@/lib/product";
import { CopyButton } from "./copy-button";
import { Dialog } from "./dialog";
import { ExternalLink, Mono, buttonClass, inputClass, labelClass, secondaryButtonClass } from "./ui";

/** Where to start when there is no config repository yet: copy the public template and connect the copy. */
export function TemplateHint() {
  return (
    <p className="text-xs text-fg-muted">
      No repository yet? Start from the template:{" "}
      <ExternalLink href={CONFIG_TEMPLATE_URL} className="text-xs">
        Devleaps/tempa-config-template
      </ExternalLink>
      . Use it as a template on GitHub (or copy it to your own Git host), set <Mono>id</Mono> in{" "}
      <Mono>tenant.yaml</Mono> to this tenant&apos;s id, and connect your copy here.
    </p>
  );
}

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
export const SECRETS_KEY = ["tenant", "secrets"];
const FORM_ID = "git-source-form";
const AUTH_TYPES: AuthType[] = ["none", "ssh_key", "https_token"];

function HostSteps({ steps }: { steps: { host: string; text: string }[] }) {
  return (
    <ul className="mt-2 flex flex-col gap-1 text-xs text-fg-muted">
      {steps.map((s) => (
        <li key={s.host}>
          <span className="font-medium text-fg">{s.host}:</span> {s.text}
        </li>
      ))}
    </ul>
  );
}

/** The deploy key step: generate one, then add its public key to the repository as a read-only key. */
function DeployKeyStep({
  publicKey,
  fingerprint,
  generating,
  onGenerate,
}: {
  publicKey: string | null;
  fingerprint: string | null;
  generating: boolean;
  onGenerate: () => void;
}) {
  if (!publicKey) {
    return (
      <div className="flex flex-col gap-2">
        <p className="text-xs text-fg-muted">
          Tempa generates an SSH key pair: the private key stays encrypted in Tempa, and you add the public
          key to the repository as a read-only deploy key.
        </p>
        <button
          type="button"
          className={`${buttonClass} self-start`}
          disabled={generating}
          onClick={onGenerate}
        >
          {generating ? "Generating…" : "Generate a deploy key"}
        </button>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-1">
      <p className="text-xs text-fg-muted">
        Add this public key to the repository as a <strong>read-only</strong> deploy key:
      </p>
      <div className="flex items-start gap-1 rounded-md border border-line bg-bg-inset p-2">
        <Mono className="block min-w-0 flex-1 break-all select-all">{publicKey}</Mono>
        <CopyButton text={publicKey} label="the deploy key" />
      </div>
      {fingerprint ? <p className="text-xs text-fg-subtle">Fingerprint {fingerprint}</p> : null}
      <HostSteps steps={DEPLOY_KEY_STEPS} />
      <button
        type="button"
        className={`${secondaryButtonClass} mt-2 self-start`}
        disabled={generating}
        onClick={onGenerate}
      >
        Generate a new key
      </button>
      <p className="text-xs text-fg-subtle">
        A new key replaces this one at once: the repository needs the new one.
      </p>
    </div>
  );
}

/** The token step: a write-only field; the token is stored encrypted on Save and never shown again. */
function TokenStep({
  form,
  stored,
  token,
  onToken,
  onChange,
}: {
  form: SourceForm;
  stored: StoredCredentials;
  token: string;
  onToken: (token: string) => void;
  onChange: (form: SourceForm) => void;
}) {
  return (
    <div className="flex flex-col gap-3">
      <div>
        <label htmlFor="git-source-token" className={labelClass}>
          Access token (write-only: stored encrypted, never shown again)
        </label>
        <input
          id="git-source-token"
          type="password"
          autoComplete="off"
          spellCheck={false}
          className={inputClass}
          value={token}
          placeholder={stored.tokenStored ? "A token is stored; enter a new one to replace it" : ""}
          onChange={(e) => onToken(e.target.value)}
        />
      </div>
      <div>
        <label htmlFor="git-source-username" className={labelClass}>
          User name (optional; default x-access-token)
        </label>
        <input
          id="git-source-username"
          className={inputClass}
          value={form.username}
          autoComplete="off"
          onChange={(e) => onChange({ ...form, username: e.target.value })}
        />
      </div>
      <HostSteps steps={TOKEN_STEPS} />
    </div>
  );
}

export interface SourceFieldsProps {
  form: SourceForm;
  onChange: (form: SourceForm) => void;
  github: GitHubChoice;
  /** What the secret store holds; null while it loads. */
  stored: StoredCredentials | null;
  /** A deploy key generated in this dialog (its public key), before the list is read again. */
  generated: { publicKey: string; fingerprint: string | null } | null;
  generating: boolean;
  onGenerate: () => void;
  token: string;
  onToken: (token: string) => void;
  mode: ConfigMode;
  /** The form's own problem or a failed call. */
  error: unknown;
  /** The last Test the connection (TEMPA-272); null until one ran for this form. */
  tested?: SourceTestResult | null;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
}

/** What Test the connection found: connected with the branch head (and a host key to compare), or why not. */
export function TestOutcome({ result }: { result: SourceTestResult }) {
  const { ok, lines } = testText(result);
  return (
    <div
      role={ok ? "status" : "alert"}
      className={`rounded-md border px-3 py-2 text-sm ${ok ? "border-ok/40" : "border-err/30 bg-err/10"}`}
    >
      {lines.map((line, i) => (
        <p key={i} className={i ? "mt-1 break-all text-xs text-fg-muted" : undefined}>
          {line}
        </p>
      ))}
    </div>
  );
}

/** The Connect dialog's form, stateless so its every state renders in a test. */
export function SourceFields(props: SourceFieldsProps) {
  const { form, onChange, github, stored, mode, error } = props;
  const scheme = urlScheme(form.url);
  const allowed = authTypesFor(scheme);
  const storeOff = stored !== null && !stored.storeEnabled;
  const publicKey = props.generated?.publicKey ?? stored?.sshKey?.public_key ?? null;
  const fingerprint = props.generated ? props.generated.fingerprint : (stored?.sshKey?.fingerprint ?? null);
  return (
    <form id={FORM_ID} onSubmit={props.onSubmit} noValidate className="flex flex-col gap-4">
      <p className="rounded-md border border-line bg-bg-inset px-3 py-2 text-xs text-fg-muted">
        {MODE_EFFECT[mode]}
      </p>
      {error ? (
        <p role="alert" className="rounded-md border border-err/30 bg-err/10 px-3 py-2 text-sm">
          {typeof error === "string" ? error : sourceError(error)}
        </p>
      ) : null}
      {props.tested ? <TestOutcome result={props.tested} /> : null}

      {github.available ? (
        <fieldset className="flex flex-col gap-1">
          <legend className={labelClass}>Type</legend>
          <label className="flex items-center gap-2">
            <input
              type="radio"
              name="git-source-kind"
              checked={form.kind === "git"}
              onChange={() => onChange({ ...form, kind: "git" })}
            />
            Git: any Git URL (GitLab, Bitbucket, Azure DevOps, GitHub, your own server)
          </label>
          <label className="flex items-center gap-2">
            <input
              type="radio"
              name="git-source-kind"
              checked={form.kind === "github"}
              onChange={() => onChange({ ...form, kind: "github" })}
            />
            GitHub:{" "}
            {github.credentials === "github_app"
              ? "read with Tempa's GitHub App"
              : "read with the installation's GitHub token"}
          </label>
        </fieldset>
      ) : null}

      {form.kind === "github" ? (
        <div>
          <label htmlFor="git-source-repo" className={labelClass}>
            Repository (owner/name)
          </label>
          <input
            id="git-source-repo"
            className={inputClass}
            value={form.repo}
            placeholder="acme/tempa-config"
            onChange={(e) => onChange({ ...form, repo: e.target.value })}
          />
          {form.overlayRepo ? (
            <p className="mt-1 text-xs text-fg-subtle">
              The overlay <Mono>{form.overlayRepo}</Mono> is kept.
            </p>
          ) : null}
        </div>
      ) : (
        <div>
          <label htmlFor="git-source-url" className={labelClass}>
            Repository URL (https or SSH)
          </label>
          <input
            id="git-source-url"
            className={inputClass}
            value={form.url}
            spellCheck={false}
            autoComplete="off"
            placeholder="git@gitlab.com:acme/tempa-config.git"
            onChange={(e) =>
              onChange({ ...form, url: e.target.value, auth: authForUrl(e.target.value, form.auth) })
            }
          />
        </div>
      )}

      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label htmlFor="git-source-branch" className={labelClass}>
            Branch
          </label>
          <input
            id="git-source-branch"
            className={inputClass}
            value={form.branch}
            placeholder="main"
            onChange={(e) => onChange({ ...form, branch: e.target.value })}
          />
        </div>
        {form.kind === "git" ? (
          <div>
            <label htmlFor="git-source-path" className={labelClass}>
              Folder with tenant.yaml (optional)
            </label>
            <input
              id="git-source-path"
              className={inputClass}
              value={form.path}
              placeholder="the repository's root"
              onChange={(e) => onChange({ ...form, path: e.target.value })}
            />
          </div>
        ) : null}
        <div>
          <label htmlFor="git-source-interval" className={labelClass}>
            Catch-up every (seconds; 0: webhook and Sync now only)
          </label>
          <input
            id="git-source-interval"
            inputMode="numeric"
            className={inputClass}
            value={form.interval}
            onChange={(e) => onChange({ ...form, interval: e.target.value })}
          />
        </div>
      </div>

      {form.kind === "git" ? (
        <fieldset className="flex flex-col gap-1">
          <legend className={labelClass}>Credentials</legend>
          {AUTH_TYPES.map((type) => (
            <label key={type} className="flex items-center gap-2">
              <input
                type="radio"
                name="git-source-auth"
                checked={form.auth === type}
                disabled={!allowed.includes(type) || (storeOff && type !== "none")}
                onChange={() => onChange({ ...form, auth: type })}
              />
              {AUTH_LABELS[type]}
            </label>
          ))}
          {scheme === "ssh" ? (
            <p className="text-xs text-fg-subtle">An SSH URL is read with a deploy key.</p>
          ) : scheme === "https" ? (
            <p className="text-xs text-fg-subtle">For a deploy key, use the repository&apos;s SSH URL.</p>
          ) : null}
          {storeOff ? (
            <p role="status" className="mt-1 rounded-md border border-warn/40 px-3 py-2 text-xs text-fg">
              {STORE_OFF}
            </p>
          ) : null}
        </fieldset>
      ) : null}

      {form.kind === "git" && form.auth === "ssh_key" && stored?.storeEnabled ? (
        <section aria-label="Deploy key">
          <h3 className="mb-1 text-sm font-medium text-fg">Deploy key</h3>
          <DeployKeyStep
            publicKey={publicKey}
            fingerprint={fingerprint}
            generating={props.generating}
            onGenerate={props.onGenerate}
          />
        </section>
      ) : null}
      {form.kind === "git" && form.auth === "https_token" && stored?.storeEnabled ? (
        <section aria-label="Access token">
          <h3 className="mb-1 text-sm font-medium text-fg">Access token</h3>
          <TokenStep
            form={form}
            stored={stored}
            token={props.token}
            onToken={props.onToken}
            onChange={onChange}
          />
        </section>
      ) : null}
      {form.kind === "git" && form.auth === "none" ? (
        <p className="text-xs text-fg-muted">
          Tempa reads the repository without credentials, so it must be public.
        </p>
      ) : null}
    </form>
  );
}

/**
 * Connect a Git config repository, or change the one connected (TEMPA-210), for platform owners: the type, URL,
 * branch, folder, credentials and catch-up interval. A deploy key is generated here and its public key shown
 * to add to the repository; a token is stored write-only before the source is saved. **Test the connection**
 * (TEMPA-272) reads the branch head with these credentials and saves nothing. Saving is
 * `PATCH /v1/tenant/settings` with `config_source` (and, for a managed tenant, the mode it keeps). Mount it
 * only while open: its form starts from `current` each time.
 */
export function ConnectSourceDialog({
  open,
  onClose,
  current,
  mode,
  github,
  onSaved,
}: {
  open: boolean;
  onClose: () => void;
  current: ConfigSourceSettings | null;
  mode: ConfigMode;
  github: GitHubChoice;
  onSaved: (settings: TenantSettings) => void;
}) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState<SourceForm>(() => toForm(current));
  const [token, setToken] = useState("");
  const [invalid, setInvalid] = useState<string | null>(null);
  const [generated, setGenerated] = useState<SourceFieldsProps["generated"]>(null);
  const [tested, setTested] = useState<SourceTestResult | null>(null);
  const secrets = useQuery({ queryKey: SECRETS_KEY, queryFn: () => api.tenantSecrets(), enabled: open });
  const stored = secrets.data ? storedCredentials(secrets.data, form) : null;

  const generate = useMutation({
    mutationFn: () => api.generateSecret(sshKeyName(form.secret)),
    onSuccess: (result) => {
      setGenerated(
        result.secret.public_key
          ? { publicKey: result.secret.public_key, fingerprint: result.secret.fingerprint ?? null }
          : null,
      );
      void queryClient.invalidateQueries({ queryKey: SECRETS_KEY });
    },
  });
  // The token is read from state here, never passed as the mutation's variables, so the mutation cache does
  // not keep it; the field is emptied whatever the outcome.
  const save = useMutation({
    mutationFn: async (source: ConfigSourceSettings) => {
      const typed = source.kind === "git" && source.auth.type === "https_token" ? token : "";
      setToken("");
      if (typed) await api.setSecret(tokenName(form.secret), typed);
      return api.updateTenantSettings(connectBody(source, mode));
    },
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: SECRETS_KEY });
      onSaved(result);
    },
    onError: () => void queryClient.invalidateQueries({ queryKey: SECRETS_KEY }),
  });

  // Like save: the typed token is read from state, never the mutation's variables.
  const test = useMutation({
    mutationFn: (source: ConfigSourceSettings) => api.testConfigSource(testBody(source, token)),
    onSuccess: setTested,
    onError: () => setTested(null),
  });

  const close = () => {
    setToken("");
    onClose();
  };

  /** The form as a source, or null after saying what is wrong with it. */
  const checked = (): ConfigSourceSettings | null => {
    const result = fromForm(form, github);
    if ("error" in result) {
      setInvalid(result.error);
      return null;
    }
    const missing =
      result.source.kind === "git" && stored
        ? credentialsMissing(result.source.auth.type, {
            storeEnabled: stored.storeEnabled,
            key: Boolean(generated ?? stored.sshKey),
            token: stored.tokenStored || token.length > 0,
          })
        : null;
    if (missing) {
      setInvalid(missing);
      return null;
    }
    setInvalid(null);
    return result.source;
  };

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const source = checked();
    if (source) save.mutate(source);
  };

  const runTest = () => {
    setTested(null);
    const source = checked();
    if (source) test.mutate(source);
  };

  return (
    <Dialog
      open={open}
      onClose={close}
      wide
      title={current ? "Change the config repository" : "Connect a Git repository"}
      description="Tempa reads the config from a branch of the repository: tenant.yaml with the nodes, standards and policies"
      actions={
        <>
          <button type="button" className={secondaryButtonClass} onClick={close}>
            Cancel
          </button>
          <button
            type="button"
            className={secondaryButtonClass}
            disabled={test.isPending || (form.kind === "git" && form.auth !== "none" && !stored)}
            onClick={runTest}
          >
            {test.isPending ? "Testing…" : "Test the connection"}
          </button>
          <button
            type="submit"
            form={FORM_ID}
            className={buttonClass}
            disabled={save.isPending || (form.kind === "git" && form.auth !== "none" && !stored)}
          >
            {save.isPending ? "Saving…" : current ? "Save" : "Connect"}
          </button>
        </>
      }
    >
      {current ? null : (
        <div className="mb-4">
          <TemplateHint />
        </div>
      )}
      <SourceFields
        form={form}
        onChange={(next) => {
          setInvalid(null);
          setTested(null);
          setForm(next);
        }}
        github={github}
        stored={stored}
        generated={generated}
        generating={generate.isPending}
        onGenerate={() => generate.mutate()}
        token={token}
        onToken={(next) => {
          setTested(null);
          setToken(next);
        }}
        mode={mode}
        error={invalid ?? save.error ?? test.error ?? generate.error ?? secrets.error}
        tested={tested}
        onSubmit={submit}
      />
    </Dialog>
  );
}
