"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, createApiClient } from "@/lib/api";
import type { GitHubAppState } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { Mono, buttonClass, secondaryButtonClass } from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });
const KEY = ["config", "github-app"];

function message(err: unknown): string {
  if (err instanceof ApiError) return err.unauthorized ? "Your session ended. Reload the page." : err.detail;
  return "Something went wrong. Try again.";
}

/**
 * The GitHub App (TEMPA-080), for platform owners, shown only once the installation's operators configured it:
 * install it on the config repo (GitHub sends the browser back to /api/config/github-app/setup, which binds the
 * installation), see which account it is installed on, or forget it.
 */
export function GitHubAppView({
  initial,
  notice,
}: {
  initial: GitHubAppState;
  notice: { ok: boolean; text: string } | null;
}) {
  const queryClient = useQueryClient();
  const { data } = useQuery({ queryKey: KEY, queryFn: () => api.githubApp(), initialData: initial });
  const install = useMutation({
    mutationFn: () => api.startGithubAppInstall(),
    onSuccess: (result) => window.location.assign(result.url),
  });
  const unbind = useMutation({
    mutationFn: () => api.unbindGithubApp(),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: KEY }),
  });
  if (!data.enabled) return null;
  const failure = install.error ?? unbind.error;

  return (
    <section aria-label="GitHub App" className="flex flex-col gap-2">
      <h3 className="text-sm font-medium text-fg">GitHub App</h3>
      {notice ? (
        <p role={notice.ok ? "status" : "alert"} className={`text-sm ${notice.ok ? "text-ok" : "text-err"}`}>
          {notice.text}
        </p>
      ) : null}
      {data.binding ? (
        <>
          <p className="text-sm text-fg-muted">
            Installed on <Mono>{data.binding.account}</Mono> (installation {data.binding.installation_id}). A{" "}
            <Mono>github</Mono> source with <Mono>credentials: {data.credentials}</Mono> is read with its
            short-lived tokens; pushes sync at once and pull requests to the config branch get a{" "}
            <Mono>tempa/config</Mono> status.
          </p>
          <button
            type="button"
            className={`${secondaryButtonClass} self-start`}
            disabled={unbind.isPending}
            onClick={() => unbind.mutate()}
          >
            Forget this installation
          </button>
        </>
      ) : (
        <>
          <p className="text-sm text-fg-muted">
            Install Tempa&apos;s GitHub App on the config repo instead of storing a token: Tempa reads it with
            short-lived installation tokens, syncs on every push and checks every pull request.
          </p>
          <button
            type="button"
            className={`${buttonClass} self-start`}
            disabled={install.isPending}
            onClick={() => install.mutate()}
          >
            Install the GitHub App
          </button>
        </>
      )}
      {unbind.data?.uninstall ? (
        <p role="status" className="text-sm text-fg">
          {unbind.data.uninstall}
        </p>
      ) : null}
      {failure ? (
        <p role="alert" className="text-sm text-err">
          {message(failure)}
        </p>
      ) : null}
    </section>
  );
}
