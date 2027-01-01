/**
 * The public page "What Tempa collects" (TEMPA-292) as data: every field Tempa's telemetry can hold, how each is
 * kept, and how long. The same for every organisation: no tenant's data, no sign-in. The fields are in
 * `collected.json`, which api/tests/test_collected_page.py keeps in line with ingest's scrub lists, the
 * collector's config, the ClickHouse views and every recorded export. A tenant's own switches are on its Privacy
 * page (`/audit/privacy`), for its platform owners and auditors.
 */
import data from "./collected.json";

/** How a field is kept: as sent, with its value replaced by a code, or only where a profile switch is on. */
export type Kept = "always" | "pseudonymised" | "log_prompts" | "log_tool_details" | "both";

export interface CollectedField {
  key: string;
  what: string;
}

export interface FieldGroup {
  id: string;
  title: string;
  summary: string;
  kept: Kept;
  fields: CollectedField[];
}

export interface PlanRetention {
  id: string;
  name: string;
  /** The most days the plan keeps telemetry; null: as agreed (no cap). */
  max_days: number | null;
}

export const FIELD_GROUPS = data.groups as FieldGroup[];

export const RETENTION = data.retention as {
  events_days: number;
  aggregates_days: number;
  plans: PlanRetention[];
};

export const COLLECTED_HREF = "/privacy/collected";

export const KEPT_LABELS: Record<Kept, string> = {
  always: "Kept",
  pseudonymised: "Replaced by a code",
  log_prompts: "Only with log_prompts",
  log_tool_details: "Only with log_tool_details",
  both: "Only with both",
};

/** Every field the page lists, for the tests and the tenant's Privacy page. */
export function listedKeys(groups: readonly FieldGroup[] = FIELD_GROUPS): string[] {
  return groups.flatMap((group) => group.fields.map((field) => field.key));
}

/** "Free: at most 14 days" per plan; a plan without a cap keeps what was agreed. */
export function planRetention(plan: PlanRetention): string {
  return plan.max_days === null ? `${plan.name}: as agreed` : `${plan.name}: at most ${plan.max_days} days`;
}

/**
 * The last released tempa CLI that still switches Claude Code's prompt and tool-detail export on for the whole
 * machine (#590).
 */
export const MACHINE_WIDE_UNTIL_CLI = "0.1.6";

/** The first released tempa CLI that leaves the decision to each repository and removes the old switches (#631). */
export const PER_REPO_FROM_CLI = "0.1.7";

/** What happens to prompt text and tool details, as the code does it today (#590, #631, #635). */
export const CONTENT_RULE =
  "Prompt text and tool details are off by default. They are dropped on arrival unless the repository's profile switches them on: prompt text with log_prompts, tool details with log_tool_details. Tool details include error messages and the issue's title, link and branch. This holds whatever a laptop sends.";

/** The short form of `CONTENT_CLI_NOTE` for the security and positioning pages, after "unless you switch them on". */
export const CONTENT_CLI_SUMMARY = `Since tempa CLI ${PER_REPO_FROM_CLI} that switch is decided per repository and enforced when telemetry arrives: Tempa no longer turns it on for the developer's whole machine, and removes the settings older versions wrote. Developers on tempa CLI ${MACHINE_WIDE_UNTIL_CLI} or earlier should update.`;

/**
 * What the CLI release with #631 changed, and what still holds for laptops on an older CLI. A test checks it
 * against the version in `client/package.json`.
 */
export const CONTENT_CLI_NOTE = `Since tempa CLI ${PER_REPO_FROM_CLI}, Tempa no longer switches these on in Claude Code for the whole laptop: it removes the switches that ${MACHINE_WIDE_UNTIL_CLI} and earlier wrote into Claude Code's user settings, and the decision is made per repository. Developers on tempa CLI ${MACHINE_WIDE_UNTIL_CLI} or earlier should update. Until they do, Claude Code takes these switches from the repository synced last and applies them to every repository on the laptop, and Tempa drops them on arrival for the repositories whose profile did not switch them on. A repository Tempa does not know counts as the developer's default team, so if that team switched them on, they are kept.`;

export interface Point {
  title: string;
  body: string;
}

/** What is per person, and who can tell whose a row is. */
export const PER_PERSON: Point[] = [
  {
    title: "Dashboards count per team",
    body: "Dashboards and their numbers show teams, not people. There is no minimum team size, so a team of one is one person.",
  },
  {
    title: "The work board names people only where you choose",
    body: "By default the work board shows a team's work without names. A node can show names after you record a DPIA or another decision for it, and the setting names that record.",
  },
  {
    title: "Devices are listed per person",
    body: "Admins see each person's devices: the computer's name, operating system, versions, when each login was made and last seen, and the kind of Claude account. Tempa also keeps an installation ID: a random code the tempa CLI makes once per computer and user account, not derived from the hardware, so several logins on one computer show as one device. Tempa keeps these in its main database, not in telemetry.",
  },
  {
    title: "Developers see their own decisions",
    body: "Each developer sees what Tempa decided on their own tool calls, so they can ask for an exception.",
  },
  {
    title: "The installation holds the key to the codes",
    body: "The code that replaces an e-mail address, a computer's name or a repository's address is made with a key per organisation that this Tempa installation keeps, in the hands of the people who run it. Tempa uses it to show names on a work board that may name people, and to show developers their own decisions.",
  },
];

/** What Tempa receives or keeps outside its telemetry. */
export const OUTSIDE_TELEMETRY: Point[] = [
  {
    title: "Decisions on tool calls",
    body: "To decide on a tool call, the tempa CLI may send Tempa the tool's full input and the working folder. Tempa decides in memory and keeps none of it: only a count of decisions per person per day, under the code, for 400 days.",
  },
  {
    title: "Decision trails, on the Enterprise plan",
    body: "Where an organisation turns it on, the tempa CLI keeps the coding agent's complete history of every session, not only of sessions that create a pull request: the prompts, the agent's answers, its tool calls with their full input and output, its subagents' work, and Tempa's decisions. It also records which commits a session and its pull requests have: their ids, repo, branch and time, never their message, author or contents. It is sent after every turn; until then the redacted text waits on the computer, for 30 days at most. Secrets are removed on the computer and again before Tempa stores it. Only the organisation's auditors and platform owners can read it, every read is logged, and it is deleted after the organisation's retention (for a session with a commit or a pull request 365 days unless it chooses between 183 days and 7 years; for any other session 30 days unless it chooses between 7 and 365). Developers see in their profile where it is on.",
  },
  {
    title: "No export of telemetry",
    body: "Telemetry is never part of an export of your organisation's data. It reaches you as counts through the dashboards and the API.",
  },
];

/** How long rows are kept, as the code does it today (TEMPA-285). */
export const RETENTION_RULES: string[] = [
  `Events (what happened, one row each) are kept ${RETENTION.events_days} days by default, totals over time (such as tokens per day) ${RETENTION.aggregates_days} days. Your organisation can choose a shorter time, and the plan caps both.`,
  "Each row is deleted when the time it was recorded with runs out. A shorter time applies to rows recorded after the change; older rows keep their original time for now.",
  "A person's own rows cannot be deleted on their own yet: they go when their time runs out. Deleting your organisation deletes all of its telemetry.",
];
