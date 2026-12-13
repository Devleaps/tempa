// Recognise the issue or user story someone works on, in a prompt or a branch name. Pure: only the reference
// (url, key, tracker) is ever returned, never the text it was found in.
import type { Profile } from "../generated/index.js";

export interface WorkRef {
  /** Short id: KEY-123, org/repo#45, or the URL itself when a tracker has no key. */
  key: string;
  url?: string;
  tracker: string;
}

/** One `work_references` entry from the profile, compiled. */
export interface Matcher {
  tracker: string;
  pattern: RegExp;
  /** https template with {key}. */
  url?: string;
}

interface Builtin {
  tracker: string;
  pattern: RegExp;
  ref: (m: RegExpExecArray) => WorkRef;
}

/**
 * `org/repo#45`, lower case: GitHub and GitLab paths are case-insensitive, and the same issue must have one key
 * whether it came from a URL in a prompt or from the branch (the normalised remote is lower case).
 */
function repoKey(path: string, n: string): string {
  return `${path.toLowerCase()}#${n}`;
}

// Issue and story URLs of the trackers we know without configuration.
const BUILTIN_URLS: Builtin[] = [
  {
    tracker: "github",
    pattern: /https:\/\/github\.com\/([\w.-]+\/[\w.-]+)\/(?:issues|pull)\/(\d+)/,
    ref: (m) => ({ key: repoKey(m[1] as string, m[2] as string), url: m[0], tracker: "github" }),
  },
  {
    tracker: "gitlab",
    pattern: /https:\/\/gitlab\.com\/([\w./-]+?)\/-\/(?:issues|merge_requests|work_items)\/(\d+)/,
    ref: (m) => ({ key: repoKey(m[1] as string, m[2] as string), url: m[0], tracker: "gitlab" }),
  },
  {
    tracker: "jira",
    pattern: /https:\/\/[\w-]+\.atlassian\.net\/browse\/([A-Z][A-Z0-9]+-\d+)/,
    ref: (m) => ({ key: m[1] as string, url: m[0], tracker: "jira" }),
  },
  {
    tracker: "linear",
    pattern: /https:\/\/linear\.app\/[\w-]+\/issue\/([A-Z][A-Z0-9]+-\d+)(?:\/[\w-]*)?/,
    ref: (m) => ({ key: m[1] as string, url: m[0], tracker: "linear" }),
  },
  {
    tracker: "azure-devops",
    pattern: /https:\/\/dev\.azure\.com\/[\w-]+\/[\w%-]+\/_workitems\/edit\/(\d+)/,
    ref: (m) => ({ key: `AB#${m[1]}`, url: m[0], tracker: "azure-devops" }),
  },
];

/** A Jira-style key in a branch name: feat/TEMPA-033-work-items, TEMPA-033-work-items. */
const BRANCH_KEY = /(?:^|[/_-])([A-Z][A-Z0-9]+-\d+)(?=$|[/_-])/;
/** A GitHub-style issue number at the start of a branch name: 174-recruitment, feat/174-recruitment. */
const BRANCH_NUMBER = /^(?:[\w.-]+\/)?(\d+)(?=[-_])/;

/** The `work_references` setting of a profile; malformed entries are skipped (the validator refuses them). */
export function matchersOf(profile: Profile | undefined): Matcher[] {
  const value = profile?.settings?.work_references?.value;
  if (!Array.isArray(value)) return [];
  const out: Matcher[] = [];
  for (const raw of value as unknown[]) {
    if (!raw || typeof raw !== "object") continue;
    const { tracker, pattern, url } = raw as Record<string, unknown>;
    if (typeof tracker !== "string" || typeof pattern !== "string") continue;
    try {
      out.push({ tracker, pattern: new RegExp(pattern), ...(typeof url === "string" ? { url } : {}) });
    } catch {
      // not valid here: skip it
    }
  }
  return out;
}

function fromMatcher(matcher: Matcher, m: RegExpExecArray): WorkRef {
  const key = m[1] ?? m[0];
  const url = matcher.url
    ? matcher.url.replaceAll("{key}", encodeURIComponent(key))
    : m[0].startsWith("https://")
      ? m[0]
      : undefined;
  return { key, tracker: matcher.tracker, ...(url ? { url } : {}) };
}

/** The first reference in `text` (a prompt): built-in tracker URLs and the configured patterns. */
export function findInText(text: string, matchers: Matcher[]): WorkRef | undefined {
  let best: { at: number; ref: WorkRef } | undefined;
  const consider = (at: number, ref: WorkRef) => {
    if (!best || at < best.at) best = { at, ref };
  };
  for (const builtin of BUILTIN_URLS) {
    const m = builtin.pattern.exec(text);
    if (m) consider(m.index, builtin.ref(m));
  }
  for (const matcher of matchers) {
    const m = matcher.pattern.exec(text);
    if (m) consider(m.index, fromMatcher(matcher, m));
  }
  return best?.ref;
}

/** The repo's own issue URL for a number, when the remote is on GitHub or GitLab. */
function repoIssue(repo: string | null, n: string): WorkRef | undefined {
  const m = repo ? /^(github\.com|gitlab\.com)\/(.+)$/.exec(repo) : null;
  if (!m) return undefined;
  const [host, path] = [m[1] as string, m[2] as string];
  const url = host === "github.com" ? `https://${repo}/issues/${n}` : `https://${repo}/-/issues/${n}`;
  return { key: repoKey(path, n), url, tracker: host === "github.com" ? "github" : "gitlab" };
}

/**
 * The reference in a branch name. Configured patterns first (they know the URL), then a Jira-style key, then
 * an issue number of the repo itself. `repo` is the normalised remote, for example github.com/Devleaps/tempa.
 */
export function findInBranch(branch: string, repo: string | null, matchers: Matcher[]): WorkRef | undefined {
  for (const matcher of matchers) {
    const m = matcher.pattern.exec(branch);
    if (m) return fromMatcher(matcher, m);
  }
  const key = BRANCH_KEY.exec(branch);
  if (key) return { key: key[1] as string, tracker: "key" };
  const n = BRANCH_NUMBER.exec(branch);
  return n ? repoIssue(repo, n[1] as string) : undefined;
}

/** What `tempa work start <ref>` and the MCP tool accept: a URL, a key, or #123 for the current repo. */
export function parseRef(input: string, repo: string | null, matchers: Matcher[]): WorkRef | undefined {
  const text = input.trim();
  const found = findInText(text, matchers);
  if (found) return found;
  const number = /^#?(\d+)$/.exec(text);
  if (number) return repoIssue(repo, number[1] as string) ?? { key: `#${number[1]}`, tracker: "key" };
  if (/^https:\/\/\S+$/.test(text)) return { key: text, url: text, tracker: "link" };
  if (/^[A-Z][A-Z0-9]+-\d+$/.test(text)) return { key: text, tracker: "key" };
  return undefined;
}
