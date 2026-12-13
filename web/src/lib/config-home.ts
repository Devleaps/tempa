/**
 * Where a tenant's config is edited, for the links tempa-web shows: in Tempa itself (a managed tenant, in
 * drafts), in the tenant's own Git repo (TEMPA-079, TEMPA-089), or, for the home tenant without a source of
 * its own, the installation's config repo (`TEMPA_WEB_CONFIG_REPO_URL`). Pure, so every case is tested.
 */
import type { ApiError } from "./api";
import type { DraftList } from "./api-types";
import type { ConfigRepo } from "./env";
import { commitUrl, fileUrl, nodeUrl } from "./github";

export interface ConfigHome {
  /** The config is edited here, in drafts: no repo to link to. */
  managed: boolean;
  /** The repo as people know it ("Devleaps/tempa-config", "gitlab.example.com/acme/config"); null: none known. */
  name: string | null;
  /** A page of the repo to open in a browser; null when none can be made (an SSH URL on an unknown host). */
  url: string | null;
  /** Links to single files, on GitHub only: the repo and the folder the config is in; null: no file links. */
  files: { repo: ConfigRepo; folder: string } | null;
}

/** Where editing happens: the config drafts. */
export const EDIT_CONFIG_HREF = "/config/drafts";
/** Where a Git repo is connected: Config's Source and publishing page (platform owners). */
export const CONNECT_REPO_HREF = "/config/source";

const UNKNOWN: ConfigHome = { managed: false, name: null, url: null, files: null };
const MANAGED: ConfigHome = { managed: true, name: null, url: null, files: null };
/** Hosts whose SSH remotes have a web page at https://<host>/<path>. */
const WEB_HOSTS = new Set(["github.com", "gitlab.com", "bitbucket.org"]);

function fromRepo(repo: ConfigRepo, folder = ""): ConfigHome {
  const github = /^https:\/\/github\.com\//.test(repo.url);
  return {
    managed: false,
    name: repo.url.replace(/^https?:\/\/(github\.com\/)?/, ""),
    url: repo.url,
    files: github ? { repo, folder } : null,
  };
}

/** A Git URL as a page to browse: https as is, an SSH remote on a known host as https, without `.git`. */
export function browseUrl(url: string): string | null {
  const strip = (s: string) => s.replace(/\.git$/, "").replace(/\/+$/, "");
  if (/^https:\/\//.test(url)) return strip(url);
  const ssh =
    /^ssh:\/\/(?:[^@/]+@)?([^/:]+)(?::\d+)?\/(.+)$/.exec(url) ?? /^(?:[^@/:]+@)?([^/:]+):(.+)$/.exec(url);
  if (!ssh) return null;
  const [, host, path] = ssh;
  if (!host || !path || !WEB_HOSTS.has(host.toLowerCase())) return null;
  return strip(`https://${host.toLowerCase()}/${path.replace(/^\/+/, "")}`);
}

/**
 * The tenant's config home from the drafts list (`GET /v1/config/drafts`, config.read). `listing` null: it did
 * not load, so no links. `fallback`: the installation's repo, only for the home tenant without its own source
 * (`source_from` "environment") and for a tempa-api from before the `source` field; null: none is set.
 */
export function configHome(
  listing: Pick<DraftList, "mode" | "source" | "source_from"> | null,
  fallback: ConfigRepo | null,
): ConfigHome {
  if (!listing) return UNKNOWN;
  if (listing.source === undefined) return fallback ? fromRepo(fallback) : UNKNOWN;
  if (listing.mode === "managed") return MANAGED;
  const source = listing.source;
  if (!source) return UNKNOWN;
  if (listing.source_from === "environment") return fallback ? fromRepo(fallback) : UNKNOWN;
  if (source.kind === "github") {
    return fromRepo({ url: `https://github.com/${source.repo}`, branch: source.branch });
  }
  const url = browseUrl(source.url);
  if (url && /^https:\/\/github\.com\//.test(url))
    return fromRepo({ url, branch: source.branch }, source.path);
  return {
    managed: false,
    name: source.url.replace(/^(https|ssh):\/\//, "").replace(/\.git$/, ""),
    url,
    files: null,
  };
}

function inFolder(folder: string, path: string): string {
  if (/^https:\/\//.test(path) || !folder) return path;
  return `${folder.replace(/\/+$/, "")}/${path.replace(/^\/+/, "")}`;
}

/** A file of the config (an asset's source) in the repo; null when the home has no file links. */
export function configFileUrl(home: ConfigHome, path: string): string | null {
  return home.files ? fileUrl(home.files.repo, inFolder(home.files.folder, path)) : null;
}

/** Where a node is defined in the repo; null when the home has no file links. */
export function configNodeUrl(
  home: ConfigHome,
  node: { id: string; kind?: string; source?: string | null },
): string | null {
  if (!home.files) return null;
  const { repo, folder } = home.files;
  if (!folder) return nodeUrl(repo, node);
  if (node.source) return fileUrl(repo, inFolder(folder, node.source));
  if (node.kind === "tenant") return fileUrl(repo, inFolder(folder, "tenant.yaml"));
  return nodeUrl(repo, { id: node.id });
}

/** A version's commit in the repo: only for a version made from a Git commit and a home with file links. */
export function versionCommitUrl(home: ConfigHome, version: { sha: string; source?: string }): string | null {
  if (!home.files) return null;
  if (version.source && version.source !== "github" && version.source !== "git") return null;
  return commitUrl(home.files.repo, version.sha);
}

/** tempa-api's answer for a tenant that never published a config version (503 on a node's profile). */
export function noLiveConfig(error: ApiError): boolean {
  return error.status === 503 && /no (live config|config version has been published)/i.test(error.detail);
}
