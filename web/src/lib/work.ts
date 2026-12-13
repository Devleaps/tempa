/** View model of the work board (TEMPA-037). Pure, so the board and the CSV are easy to test. */
import type { WorkDeliveredRow, WorkItem, WorkItemCard, WorkLogEvent, WorkNowRow } from "./api-types";
import { isoDay } from "./format";

/** The default SDLC order (tempa_config DEFAULT_STEPS); steps of a custom model follow in name order. */
export const STEP_ORDER = ["refine", "design", "develop", "review", "deliver"] as const;

export const NO_STEP = "none";

export interface BoardColumn {
  step: string;
  label: string;
  rows: WorkNowRow[];
}

const LABELS: Record<string, string> = {
  [NO_STEP]: "No step yet",
  "pr-open": "PR open",
  ci: "CI",
  "changes-requested": "Changes requested",
};

/** A step or sub-step id as a label: develop → Develop, pr-open → PR open. */
export function stepLabel(step: string): string {
  if (step in LABELS) return LABELS[step]!;
  return step.charAt(0).toUpperCase() + step.slice(1).replace(/-/g, " ");
}

/** One column per step that has work, in SDLC order; work without a step first. */
export function boardColumns(rows: WorkNowRow[]): BoardColumn[] {
  const byStep = new Map<string, WorkNowRow[]>();
  for (const row of rows) {
    const step = row.step?.step ?? NO_STEP;
    byStep.set(step, [...(byStep.get(step) ?? []), row]);
  }
  const known: string[] = [NO_STEP, ...STEP_ORDER];
  const extra = [...byStep.keys()].filter((s) => !known.includes(s)).sort();
  return [...known, ...extra]
    .filter((step) => byStep.has(step))
    .map((step) => ({ step, label: stepLabel(step), rows: byStep.get(step) ?? [] }));
}

/** Who a card is about: a name only when the API gave one (the node allows it, or it is you). */
export function personLabel(row: Pick<WorkNowRow, "person" | "team">): string {
  if (row.person) return row.person.you ? `${row.person.name} (you)` : row.person.name;
  return row.team ? `Someone in ${row.team}` : "Someone";
}

export function itemLabel(item: WorkItem): string {
  return item.title ? `${item.key} · ${item.title}` : item.key;
}

/** "45m", "3h 20m", "2d 4h"; under a minute is "<1m". */
export function formatDuration(seconds: number): string {
  if (seconds < 60) return "<1m";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (days) return hours ? `${days}d ${hours}h` : `${days}d`;
  if (hours) return minutes ? `${hours}h ${minutes}m` : `${hours}h`;
  return `${minutes}m`;
}

export function formatCost(usd: number): string {
  return new Intl.NumberFormat("en-GB", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 2,
  }).format(usd);
}

export interface Preset {
  id: string;
  label: string;
  from: string;
  to: string;
}

/** Date presets for the delivered list (from and to inclusive, as the date inputs use them). */
export function presets(today: Date): Preset[] {
  const day = (offset: number) => {
    const d = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate()));
    d.setUTCDate(d.getUTCDate() + offset);
    return isoDay(d);
  };
  const sinceMonday = (today.getUTCDay() + 6) % 7;
  return [
    { id: "today", label: "Today", from: day(0), to: day(0) },
    { id: "week", label: "This week", from: day(-sinceMonday), to: day(0) },
    { id: "7d", label: "Last 7 days", from: day(-6), to: day(0) },
    { id: "30d", label: "Last 30 days", from: day(-29), to: day(0) },
  ];
}

/** Each step's share of the time to deliver, for the bar in the delivered list. */
export function stepShares(
  steps: WorkDeliveredRow["steps"],
): { step: string; seconds: number; share: number }[] {
  const total = steps.reduce((sum, s) => sum + s.seconds, 0);
  return steps.map((s) => ({ ...s, share: total ? s.seconds / total : 0 }));
}

export function peopleLabel(row: Pick<WorkDeliveredRow, "people" | "others">): string {
  const names = row.people.join(", ");
  if (!row.others) return names || "—";
  const others = `${row.others} ${row.others === 1 ? "other" : "others"}`;
  return names ? `${names} + ${others}` : others;
}

function csvCell(value: string | number | null | undefined): string {
  const text = value === null || value === undefined ? "" : String(value);
  return /[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/** The delivered list as CSV (UTF-8, comma separated, one header row). */
export function deliveredCsv(rows: WorkDeliveredRow[]): string {
  const header = [
    "key",
    "title",
    "url",
    "tracker",
    "team",
    "people",
    "others",
    "first_seen",
    "delivered",
    "hours_to_deliver",
    ...STEP_ORDER.map((s) => `${s}_hours`),
    "sessions",
    "tokens",
    "cost_usd",
    "harnesses",
  ];
  const hours = (seconds: number) => Math.round((seconds / 3600) * 10) / 10;
  const lines = rows.map((r) => {
    const per = new Map(r.steps.map((s) => [s.step, s.seconds]));
    return [
      r.item.key,
      r.item.title,
      r.item.url,
      r.item.tracker,
      r.team,
      r.people.join("; "),
      r.others,
      r.first_at,
      r.delivered_at,
      hours(r.seconds_to_deliver),
      ...STEP_ORDER.map((s) => hours(per.get(s) ?? 0)),
      r.sessions,
      r.tokens,
      r.cost_usd,
      r.harnesses.join("; "),
    ]
      .map(csvCell)
      .join(",");
  });
  return [header.join(","), ...lines].join("\n") + "\n";
}

// --- the kanban view (TEMPA-047) ----------------------------------------------------------------------------

export type WorkView = "list" | "kanban";

/** The board's view from the URL: list (sessions working now) unless `?view=kanban`. */
export function workView(value: string | undefined): WorkView {
  return value === "kanban" ? "kanban" : "list";
}

/** The policy filter from the URL (TEMPA-274): a policy id the API accepts (1 to 200 characters), else none. */
export function workPolicy(value: string | undefined): string | undefined {
  const policy = value?.trim();
  return policy && policy.length <= 200 ? policy : undefined;
}

/** The board's URL; `policy: null` drops the policy filter; `more` keeps the lanes opened further (#675). */
export function workHref(q: {
  node?: string;
  from: string;
  to: string;
  view?: WorkView;
  policy?: string | null;
  more?: More;
}): string {
  const more = q.more ? moreParam(q.more) : "";
  const search = new URLSearchParams({
    ...(q.node ? { node: q.node } : {}),
    from: q.from,
    to: q.to,
    ...(q.view === "kanban" ? { view: "kanban" } : {}),
    ...(q.policy ? { policy: q.policy } : {}),
    ...(more ? { more } : {}),
  });
  return `/insights/work?${search}`;
}

// --- paging the lanes and the list (#675) --------------------------------------------------------------------

/** Cards a lane (and rows the list) shows at first, and how many "Show more" adds. */
export const PAGE_SIZE = 20;
/** The most a lane asks for (the API's limit per column). */
export const MAX_SHOWN = 1000;
/** The list view pages every item as one group, under this key. */
export const LIST_GROUP = "all";
/** The delivered list pages under this key; in the web, on the rows the API sent (the CSV exports them all). */
export const DELIVERED_GROUP = "delivered";

/** How many cards each opened lane shows, by step (or LIST_GROUP); a lane not in it shows PAGE_SIZE. */
export type More = Record<string, number>;

/**
 * The opened lanes from the URL (`?more=develop:40,review:60`), so a refresh or a shared link keeps them.
 * Anything unreadable is left out; counts are rounded up to a whole page and capped.
 */
export function workMore(value: string | undefined): More {
  const more: More = {};
  for (const part of (value ?? "").split(",")) {
    const match = /^([a-z0-9][a-z0-9_-]{0,63}):(\d{1,6})$/.exec(part.trim());
    if (!match) continue;
    const shown = Math.min(MAX_SHOWN, Math.ceil(Number(match[2]) / PAGE_SIZE) * PAGE_SIZE);
    if (shown > PAGE_SIZE) more[match[1]!] = shown;
  }
  return more;
}

/** `more` as it goes in the URL: lanes in name order, those at their first page left out. */
export function moreParam(more: More): string {
  return Object.entries(more)
    .filter(([, shown]) => shown > PAGE_SIZE)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([group, shown]) => `${group}:${shown}`)
    .join(",");
}

/** How many cards a lane shows. */
export function shownIn(more: More, group: string): number {
  return more[group] ?? PAGE_SIZE;
}

/** The lanes after "Show 20 more" on `group`: that lane only grows. */
export function showMore(more: More, group: string): More {
  return { ...more, [group]: Math.min(MAX_SHOWN, shownIn(more, group) + PAGE_SIZE) };
}

/** Whether a lane of `total` cards that shows `shown` has a "Show more". */
export function hasMore(shown: number, total: number): boolean {
  return shown < total && shown < MAX_SHOWN;
}

/** The paging of `/v1/work/items` for a view: 20 per lane (or of the list), more where the URL opened it. */
export function itemsPaging(
  view: WorkView,
  more: More,
): { limit: number; group?: "all"; column_limit?: string[] } {
  if (view === "list") return { group: LIST_GROUP, limit: shownIn(more, LIST_GROUP) };
  const opened = Object.entries(more).filter(([group]) => group !== LIST_GROUP && group !== DELIVERED_GROUP);
  return {
    limit: PAGE_SIZE,
    ...(opened.length ? { column_limit: opened.map(([group, shown]) => `${group}:${shown}`) } : {}),
  };
}

/**
 * The page of the delivered list to show: the most recently delivered first (the API's order, kept where it
 * cannot tell), 20 or as many as the URL opened, with the total.
 */
export function deliveredPage(
  rows: WorkDeliveredRow[],
  more: More,
): { rows: WorkDeliveredRow[]; total: number } {
  const sorted = [...rows].sort((a, b) => newest(a.delivered_at, b.delivered_at));
  return { rows: sorted.slice(0, shownIn(more, DELIVERED_GROUP)), total: rows.length };
}

export interface KanbanColumn {
  step: string;
  label: string;
  cards: WorkItemCard[];
  /** Cards in the lane in all, also those not loaded (the API's totals); the loaded cards without them. */
  total: number;
}

function newest(a: string | null, b: string | null): number {
  return (b ? Date.parse(b) : 0) - (a ? Date.parse(a) : 0);
}

/**
 * Every step of the process is a column, also when empty, in SDLC order; steps of a custom model follow.
 * Items before any step (named, nothing done yet) open the refine column. Live items lead, then the most
 * recent; in the deliver column the most recently delivered. `totals` (the API's, per lane) gives each lane's
 * total when the cards are a page of it.
 */
export function kanbanColumns(cards: WorkItemCard[], totals: Record<string, number> = {}): KanbanColumn[] {
  const byStep = new Map<string, WorkItemCard[]>();
  for (const card of cards) {
    const step = card.column ?? "refine";
    byStep.set(step, [...(byStep.get(step) ?? []), card]);
  }
  const known: string[] = [...STEP_ORDER];
  const extra = [...new Set([...byStep.keys(), ...Object.keys(totals)])]
    .filter((s) => !known.includes(s) && s !== LIST_GROUP)
    .sort();
  return [...known, ...extra].map((step) => ({
    step,
    label: stepLabel(step),
    total: Math.max(totals[step] ?? 0, byStep.get(step)?.length ?? 0),
    cards: [...(byStep.get(step) ?? [])].sort((a, b) =>
      step === "deliver"
        ? newest(a.delivered_at, b.delivered_at)
        : Number(a.column !== null) - Number(b.column !== null) ||
          Number(b.live) - Number(a.live) ||
          newest(a.last_at, b.last_at),
    ),
  }));
}

/** A card's step in the list view: its lane, "Not started" before any step, "Delivered" once delivered. */
export function cardStep(card: Pick<WorkItemCard, "column">): string {
  if (card.column === null) return "Not started";
  return card.column === "deliver" ? "Delivered" : stepLabel(card.column);
}

/** Who is on a card: the names the node allows, the others counted, else the team. */
export function cardPeople(card: Pick<WorkItemCard, "people" | "others" | "team">): string {
  if (card.people.length || !card.team) return peopleLabel(card);
  const n = card.others;
  return n > 1 ? `${n} people in ${card.team}` : `Someone in ${card.team}`;
}

// --- the work item log (TEMPA-049) ----------------------------------------------------------------------------

/** The log page of a work item; its key goes in the query (it has / and #). */
export function itemLogHref(key: string, node?: string): string {
  return `/insights/work/item?${new URLSearchParams({ key, ...(node ? { node } : {}) })}`;
}

export type LogRow =
  | { type: "step"; at: string | null; step: string; subStep: string | null; person: string }
  | { type: "event"; event: WorkLogEvent };

/** The log as rows: every step change opens a section; `notableOnly` keeps step changes and notable events. */
export function logRows(events: WorkLogEvent[], notableOnly: boolean): LogRow[] {
  const rows: LogRow[] = [];
  for (const event of events) {
    if (event.kind === "step" && event.step) {
      rows.push({
        type: "step",
        at: event.at,
        step: event.step,
        subStep: event.sub_step ?? null,
        person: eventPerson(event),
      });
    } else if (!notableOnly || event.notable) {
      rows.push({ type: "event", event });
    }
  }
  return rows;
}

/** Who did it: a name where allowed, else the team. */
export function eventPerson(event: Pick<WorkLogEvent, "person" | "team">): string {
  if (event.person) return event.person.you ? `${event.person.name} (you)` : event.person.name;
  return event.team ? `Someone in ${event.team}` : "Someone";
}

export type LogTone = "neutral" | "ok" | "warn" | "err" | "strong";

/** What an event says: a label, an optional badge and detail. Pure, so every kind is tested. */
export function describeEvent(event: WorkLogEvent): {
  label: string;
  badge?: string;
  tone?: LogTone;
  detail?: string;
} {
  switch (event.kind) {
    case "decision": {
      const decision = event.decision ?? "—";
      const tone: LogTone =
        decision === "deny" || decision === "reject" ? "err" : decision === "ask" ? "warn" : "neutral";
      const who = event.origin === "claude-code" ? "Claude Code permission" : "Tempa policy";
      const detail = event.policies?.length ? event.policies.join(", ") : (event.source ?? undefined);
      return {
        label: `${event.tool ?? "Tool"} · ${who}`,
        badge: decision,
        tone,
        ...(detail ? { detail } : {}),
      };
    }
    case "tool":
      return {
        label: event.tool ?? "Tool",
        ...(event.success === false ? { badge: "failed", tone: "err" as const } : {}),
        ...(event.duration_ms ? { detail: formatMs(event.duration_ms) } : {}),
      };
    case "prompt":
      return { label: "Prompt" };
    case "model":
      return {
        label: `Model call${event.model ? ` · ${event.model}` : ""}`,
        ...(event.cost_usd ? { detail: formatCost(event.cost_usd) } : {}),
      };
    case "error":
      return { label: "Model error", badge: event.status_code ?? "error", tone: "err" };
    case "item":
      return { label: "Work item", detail: event.key ?? undefined };
    case "session":
      if (event.what === "offline_cached")
        return {
          label: "Control plane unreachable: offline rules of the cached profile",
          tone: "warn",
          badge: "offline",
        };
      return {
        label:
          event.what === "end"
            ? "Session ended"
            : event.what === "start"
              ? "Session started"
              : `Session ${event.what}`,
      };
    default:
      return { label: event.event };
  }
}

function formatMs(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}
