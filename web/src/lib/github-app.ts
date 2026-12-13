/** The GitHub App (TEMPA-080): pure helpers for its setup callback and the Config page. */

export interface SetupParams {
  installation_id: number;
  state: string;
  /** The OAuth code GitHub sends when the app requests user authorization during installation (TEMPA-228):
   * tempa-api checks with it that the installation is the person's own. */
  code?: string;
}

/** The installation id, state and OAuth code GitHub sends back after an install, or null when the id or state
 * is missing or malformed. A malformed code is left out (tempa-api then refuses the binding). */
export function setupParams(query: URLSearchParams): SetupParams | null {
  const id = query.get("installation_id") ?? "";
  const state = query.get("state") ?? "";
  const code = query.get("code") ?? "";
  if (!/^\d{1,15}$/.test(id) || Number(id) <= 0) return null;
  if (state.length < 10 || state.length > 1000 || !/^[A-Za-z0-9_.-]+$/.test(state)) return null;
  const params: SetupParams = { installation_id: Number(id), state };
  if (/^[A-Za-z0-9_.-]{1,200}$/.test(code)) params.code = code;
  return params;
}

/** The outcome the setup callback put in the Config page's URL, as a sentence; null when there is none. */
export function setupMessage(query: URLSearchParams): { ok: boolean; text: string } | null {
  const outcome = query.get("github_app");
  if (outcome === "bound")
    return {
      ok: true,
      text: 'The GitHub App is installed for this tenant. Set the config source\'s credentials to "github_app" to read the repo with it.',
    };
  if (outcome === "invalid")
    return { ok: false, text: "GitHub sent no installation back. Start the install again." };
  if (outcome === "refused")
    return { ok: false, text: `The installation was not bound: ${query.get("reason") ?? "refused"}` };
  return null;
}
