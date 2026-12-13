import { CircleCheck, Download, ExternalLink as ExternalIcon, List, SquareKanban } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { TelemetryError } from "@/components/telemetry-error";
import { NodePicker } from "@/components/node-picker";
import { StepBar } from "@/components/step-bar";
import { AutoRefresh } from "@/components/auto-refresh";
import { CardLoading, Deferred } from "@/components/deferred";
import {
  Badge,
  Card,
  EmptyState,
  Mono,
  PageHeader,
  TableFrame,
  buttonClass,
  cn,
  inputClass,
  secondaryButtonClass,
  td,
  th,
} from "@/components/ui";
import type { ApiError } from "@/lib/api";
import type {
  WorkDelivered,
  WorkDeliveredRow,
  WorkItem,
  WorkItemCard,
  WorkItems,
  WorkNow,
  WorkNowRow,
} from "@/lib/api-types";
import { dayRange, formatDate, formatDateTime, relativeTime } from "@/lib/format";
import { deliveredCost, harnessLabel, harnessesLabel } from "@/lib/harness";
import { GET_STARTED_HREF } from "@/lib/nav";
import { hasPermission, nodesWith, scopesFor } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import { nodeIdOf } from "@/lib/why";
import type { More, WorkView } from "@/lib/work";
import {
  DELIVERED_GROUP,
  LIST_GROUP,
  PAGE_SIZE,
  boardColumns,
  cardPeople,
  cardStep,
  deliveredPage,
  formatDuration,
  hasMore,
  itemLabel,
  itemLogHref,
  itemsPaging,
  kanbanColumns,
  peopleLabel,
  personLabel,
  presets,
  showMore,
  stepLabel,
  workHref,
  workMore,
  workPolicy,
  workView,
} from "@/lib/work";

export const metadata: Metadata = { title: "Work board" };
export const dynamic = "force-dynamic";

const REFRESH_SECONDS = 60;
const label = "mb-1 block text-xs font-medium text-fg-muted";

/** What `load` gives a section: its data or the API's error. */
type Loaded<T> = { data: T } | { error: ApiError };

function WorkError({ error, what }: { error: ApiError; what: string }) {
  return <TelemetryError error={error} reads="the work board" what={what} />;
}

/** The item's title opens its log (TEMPA-049); the icon opens it in the tracker. */
function ItemLink({ item }: { item: WorkItem }) {
  return (
    <span className="inline-flex max-w-full items-start gap-1">
      <Link href={itemLogHref(item.key)} className="break-words font-medium text-fg hover:underline">
        {itemLabel(item)}
      </Link>
      {item.url ? (
        <a
          href={item.url}
          target="_blank"
          rel="noreferrer noopener"
          className="mt-0.5 shrink-0 text-fg-muted hover:text-fg"
          title="Open in the tracker"
        >
          <ExternalIcon className="size-3.5" aria-hidden strokeWidth={1.75} />
          <span className="sr-only">Open in the tracker (opens in a new tab)</span>
        </a>
      ) : null}
    </span>
  );
}

function WorkCard({ row, now }: { row: WorkNowRow; now: Date }) {
  const item = row.item;
  return (
    <li className="rounded-md border border-line bg-bg p-3">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          {item ? (
            <p className="text-sm">
              <ItemLink item={item} />
            </p>
          ) : (
            <p className="text-sm text-fg-muted">No issue named yet</p>
          )}
          <p className="mt-1 text-xs text-fg-muted">
            <span className={cn(row.person ? "text-fg" : "")}>{personLabel(row)}</span>
            {row.person && row.team ? <> · {row.team}</> : null}
          </p>
        </div>
        <span
          className="mt-1 size-2 shrink-0 rounded-full bg-ok"
          role="img"
          aria-label={`Active ${relativeTime(row.last_seen_at, now)}`}
          title={`Active ${relativeTime(row.last_seen_at, now)}`}
        />
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        <Badge title="Coding harness">{harnessLabel(row.harness)}</Badge>
        {row.step?.sub_step ? <Badge tone="strong">{stepLabel(row.step.sub_step)}</Badge> : null}
        {row.step_since ? (
          <span className="text-xs text-fg-muted">
            since{" "}
            <time dateTime={row.step_since} title={formatDateTime(row.step_since)}>
              {relativeTime(row.step_since, now)}
            </time>
          </span>
        ) : null}
      </div>
      {row.branch ? (
        <p className="mt-2 truncate text-xs text-fg-subtle" title={row.branch}>
          <Mono>{row.branch}</Mono>
        </p>
      ) : null}
    </li>
  );
}

/** The sessions working now, by step; shown above the list only while someone works (#675). */
function Board({ data }: { data: WorkNow }) {
  const now = new Date(data.at);
  const columns = boardColumns(data.rows);
  return (
    <div
      className="relative -mx-4 overflow-x-auto px-4 pb-1"
      role="region"
      aria-label="Work by step"
      tabIndex={0}
    >
      <div className="grid auto-cols-[minmax(15rem,1fr)] grid-flow-col gap-3">
        {columns.map((column) => (
          <section key={column.step} aria-labelledby={`col-${column.step}`} className="min-w-0">
            <h3
              id={`col-${column.step}`}
              className="mb-2 flex items-center justify-between text-xs font-medium text-fg-muted"
            >
              <span>{column.label}</span>
              <span className="tempa-num">{column.rows.length}</span>
            </h3>
            <ul className="flex flex-col gap-2">
              {column.rows.map((row) => (
                <WorkCard key={row.session} row={row} now={now} />
              ))}
            </ul>
          </section>
        ))}
      </div>
    </div>
  );
}

/** "Working now" leads the list view only while someone works; it says so when it cannot be read. */
function WorkingNow({ now }: { now: Loaded<WorkNow> }) {
  const working =
    "error" in now ? now.error.status !== 503 && !now.error.telemetryElsewhere : now.data.rows.length > 0;
  if (!working) return null;
  return (
    <Card
      id="work-now"
      title="Working now"
      description={`Refreshes every ${REFRESH_SECONDS} seconds · grouped by step of the development process`}
    >
      {"error" in now ? <WorkError error={now.error} what="who is working now" /> : <Board data={now.data} />}
    </Card>
  );
}

function KanbanCard({ card, now }: { card: WorkItemCard; now: Date }) {
  const item = card.item;
  return (
    <li className="rounded-md border border-line bg-bg p-3">
      <p className="text-sm">
        <ItemLink item={item} />
      </p>
      <p className="mt-1 text-xs text-fg-muted">
        <span className={cn(card.people.length ? "text-fg" : "")}>{cardPeople(card)}</span>
        {card.you ? <> · you</> : null}
        {card.people.length && card.team ? <> · {card.team}</> : null}
      </p>
      {/* In narrow columns the status sits with the step, not next to a long title. */}
      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        {card.delivered_at ? (
          <CircleCheck className="size-4 shrink-0 text-ok" aria-label="Delivered" strokeWidth={1.75} />
        ) : card.live ? (
          <span
            className="size-2 shrink-0 rounded-full bg-ok"
            role="img"
            aria-label="Someone is working on it now"
            title="Someone is working on it now"
          />
        ) : null}
        {card.step?.sub_step ? (
          <Badge tone="strong">{stepLabel(card.step.sub_step)}</Badge>
        ) : card.column === null ? (
          <Badge>Not started</Badge>
        ) : null}
        {card.delivered_at ? (
          <span className="text-xs text-fg-muted">
            delivered{" "}
            <time dateTime={card.delivered_at} title={formatDateTime(card.delivered_at)}>
              {relativeTime(card.delivered_at, now)}
            </time>
          </span>
        ) : card.step_since ? (
          <span className="text-xs text-fg-muted">
            since{" "}
            <time dateTime={card.step_since} title={formatDateTime(card.step_since)}>
              {relativeTime(card.step_since, now)}
            </time>
          </span>
        ) : null}
      </div>
    </li>
  );
}

/** "Show 20 more" under a lane or the list: a link that opens it further, kept in the URL (#675). */
function ShowMore({
  shown,
  total,
  href,
  what,
}: {
  shown: number;
  total: number;
  href: string;
  what: string;
}) {
  if (!hasMore(shown, total)) return null;
  return (
    <Link
      href={href}
      scroll={false}
      className="mt-2 block rounded-md border border-line px-3 py-1.5 text-center text-xs font-medium text-fg-muted hover:text-fg"
    >
      Show {Math.min(PAGE_SIZE, total - shown)} more<span className="sr-only"> in {what}</span>
    </Link>
  );
}

/** The count in a lane's header: "20 of 134" while not every card is shown. */
function LaneCount({ shown, total }: { shown: number; total: number }) {
  return <span className="tempa-num">{shown < total ? `${shown} of ${total}` : total}</span>;
}

function Kanban({ data, moreHref }: { data: WorkItems; moreHref: (group: string) => string }) {
  const now = new Date(data.at);
  const columns = kanbanColumns(data.rows, data.totals);
  return (
    <>
      {!data.rows.length ? (
        <p className="mb-3 text-sm text-fg-muted">
          No work items in this period. An item shows once a session names it: in a prompt, the branch, or
          with <Mono>tempa work start</Mono>.
        </p>
      ) : null}
      <div
        className="relative -mx-4 overflow-x-auto px-4 pb-1"
        role="region"
        aria-label="Work items by step"
        tabIndex={0}
      >
        {/* The five steps side by side from a laptop width up; on a phone (or a longer custom model) it scrolls. */}
        <div
          className={cn(
            "grid auto-cols-[minmax(15rem,1fr)] grid-flow-col gap-3",
            columns.length === 5 && "lg:grid-flow-row lg:grid-cols-5 lg:gap-2",
          )}
        >
          {columns.map((column) => (
            <section
              key={column.step}
              aria-labelledby={`kanban-${column.step}`}
              className="min-w-0 rounded-md bg-bg-inset p-2"
            >
              <h3
                id={`kanban-${column.step}`}
                className="mb-2 flex items-center justify-between px-1 text-xs font-medium text-fg-muted"
              >
                <span>{column.label}</span>
                <LaneCount shown={column.cards.length} total={column.total} />
              </h3>
              {column.cards.length ? (
                <>
                  <ul className="flex flex-col gap-2">
                    {column.cards.map((card) => (
                      <KanbanCard key={card.item.key} card={card} now={now} />
                    ))}
                  </ul>
                  <ShowMore
                    shown={column.cards.length}
                    total={column.total}
                    href={moreHref(column.step)}
                    what={column.label}
                  />
                </>
              ) : (
                <p className="rounded-md border border-dashed border-line px-3 py-4 text-center text-xs text-fg-subtle">
                  Nothing here
                </p>
              )}
            </section>
          ))}
        </div>
      </div>
    </>
  );
}

/** The list view (#675): the period's work items as rows, live first, then the most recent, 20 at a time. */
function WorkList({ data, moreHref, own }: { data: WorkItems; moreHref: string; own: boolean }) {
  const now = new Date(data.at);
  const total = data.totals[LIST_GROUP] ?? data.rows.length;
  if (!data.rows.length) {
    return (
      <EmptyState title="No work items in this period">
        An item shows once a session names it: in a prompt, the branch, or with <Mono>tempa work start</Mono>.
        {own ? (
          <>
            {" "}
            No sessions at all?{" "}
            <Link href={GET_STARTED_HREF} className="text-fg underline-offset-2 hover:underline">
              Get started
            </Link>{" "}
            installs Tempa in your harness.
          </>
        ) : null}
      </EmptyState>
    );
  }
  return (
    <>
      <TableFrame label="Work items">
        <thead>
          <tr>
            <th className={th}>Item</th>
            <th className={th}>Step</th>
            <th className={th}>People</th>
            <th className={th}>Last activity</th>
            <th className={th}>Live</th>
            <th className={`${th} text-right`}>Cost</th>
          </tr>
        </thead>
        <tbody>
          {data.rows.map((card) => (
            <tr key={card.item.key}>
              <td className={`${td} max-w-72 break-words`}>
                <ItemLink item={card.item} />
              </td>
              <td className={td}>
                <span className="flex flex-wrap items-center gap-1.5">
                  {cardStep(card)}
                  {card.step?.sub_step && !card.delivered_at ? (
                    <Badge tone="strong">{stepLabel(card.step.sub_step)}</Badge>
                  ) : null}
                </span>
              </td>
              <td className={td}>
                {cardPeople(card)}
                {card.you ? <> · you</> : null}
              </td>
              <td className={`${td} whitespace-nowrap`}>
                {card.last_at ? (
                  <time dateTime={card.last_at} title={formatDateTime(card.last_at)}>
                    {relativeTime(card.last_at, now)}
                  </time>
                ) : (
                  "—"
                )}
              </td>
              <td className={td}>
                {card.live ? (
                  <span className="inline-flex items-center gap-1.5 text-xs text-fg-muted">
                    <span className="size-2 shrink-0 rounded-full bg-ok" aria-hidden />
                    Working now
                  </span>
                ) : (
                  "—"
                )}
              </td>
              <td className={`${td} tempa-num whitespace-nowrap text-right`}>
                <DeliveredCost row={card} />
              </td>
            </tr>
          ))}
        </tbody>
      </TableFrame>
      <p className="mt-2 text-xs text-fg-muted">
        <LaneCount shown={data.rows.length} total={total} /> work items
      </p>
      <ShowMore shown={data.rows.length} total={total} href={moreHref} what="the list" />
    </>
  );
}

/** List (the sessions working now) or kanban (the work items of the period): a link, so the view is in the URL. */
function ViewSwitch({ view, href }: { view: WorkView; href: (view: WorkView) => string }) {
  const options = [
    { id: "list" as const, label: "List", Icon: List },
    { id: "kanban" as const, label: "Kanban", Icon: SquareKanban },
  ];
  return (
    <div
      className="flex rounded-full border border-line bg-bg-inset p-1"
      role="group"
      aria-label="Board view"
    >
      {options.map(({ id, label, Icon }) => (
        <Link
          key={id}
          href={href(id)}
          aria-current={view === id ? "true" : undefined}
          className={cn(
            "flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-semibold",
            view === id ? "bg-accent text-on-accent" : "text-fg-muted hover:text-fg",
          )}
        >
          <Icon className="size-3.5" aria-hidden strokeWidth={1.75} />
          {label}
        </Link>
      ))}
    </div>
  );
}

function DeliveredCost({ row }: { row: Pick<WorkDeliveredRow, "cost_usd" | "harnesses"> }) {
  const cost = deliveredCost(row);
  if (cost.reported) return <>{cost.text}</>;
  return (
    <span className="text-fg-muted" title="Its harnesses report no cost: not free, just not known">
      {cost.text}
    </span>
  );
}

/** The delivered work of the period, the most recent first, 20 at a time (#675); the CSV has every row. */
function Delivered({ data, more, moreHref }: { data: WorkDelivered; more: More; moreHref: string }) {
  if (!data.rows.length) {
    return (
      <EmptyState title="Nothing delivered in this period">
        An item counts as delivered when it reaches the deliver step: a merged PR in the session, or a skill
        reporting it.
      </EmptyState>
    );
  }
  const page = deliveredPage(data.rows, more);
  return (
    <>
      <TableFrame label="Delivered work">
        <thead>
          <tr>
            <th className={th}>Item</th>
            <th className={th}>Team</th>
            <th className={th}>People</th>
            <th className={th}>Delivered</th>
            <th className={`${th} text-right`}>Time to deliver</th>
            <th className={th}>Per step</th>
            <th className={`${th} text-right`}>Sessions</th>
            <th className={th}>Harnesses</th>
            <th className={`${th} text-right`}>Cost</th>
          </tr>
        </thead>
        <tbody>
          {page.rows.map((r) => (
            <tr key={r.item.key}>
              <td className={`${td} max-w-72 break-words`}>
                <ItemLink item={r.item} />
              </td>
              <td className={td}>
                <Mono>{r.team ?? "—"}</Mono>
              </td>
              <td className={td}>{peopleLabel(r)}</td>
              <td className={`${td} whitespace-nowrap`}>
                <time dateTime={r.delivered_at ?? undefined}>{formatDateTime(r.delivered_at)}</time>
              </td>
              <td className={`${td} tempa-num whitespace-nowrap text-right`}>
                {formatDuration(r.seconds_to_deliver)}
              </td>
              <td className={td}>
                <StepBar steps={r.steps} />
              </td>
              <td className={`${td} tempa-num text-right`}>{r.sessions}</td>
              <td className={td}>
                {r.harnesses.length ? (
                  <span className="flex flex-wrap gap-1" aria-label={harnessesLabel(r.harnesses)}>
                    {r.harnesses.map((h) => (
                      <Badge key={h}>{harnessLabel(h)}</Badge>
                    ))}
                  </span>
                ) : (
                  "—"
                )}
              </td>
              <td className={`${td} tempa-num whitespace-nowrap text-right`}>
                <DeliveredCost row={r} />
              </td>
            </tr>
          ))}
        </tbody>
      </TableFrame>
      <p className="mt-2 text-xs text-fg-muted">
        <LaneCount shown={page.rows.length} total={page.total} /> delivered
      </p>
      <ShowMore shown={page.rows.length} total={page.total} href={moreHref} what="the delivered work" />
    </>
  );
}

export default async function WorkPage({
  searchParams,
}: {
  searchParams: Promise<{
    node?: string;
    from?: string;
    to?: string;
    view?: string;
    policy?: string;
    more?: string;
  }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  const sp = await searchParams;
  // From the dashboard (TEMPA-274): only the work where this Tempa policy decided in the period.
  const policy = workPolicy(sp.policy);
  const canSeeTeams = hasPermission(me.roles, "work.read");
  const scopes = scopesFor(me.roles, "work.read");
  const defaultNode = scopes.length === 1 ? nodeIdOf(scopes[0]!) : me.tenant;
  const node = canSeeTeams ? sp.node || defaultNode : undefined;
  const today = presets(new Date());
  const week = today.find((p) => p.id === "7d")!;
  const from = sp.from || week.from;
  const to = sp.to || week.to;
  const view = workView(sp.view);
  const range = dayRange(from, to);
  const filter = { ...(node ? { node } : {}), ...(policy ? { policy } : {}) };
  const query = new URLSearchParams({ ...filter, from, to }).toString();
  // The lanes (or the list) opened further with "Show 20 more" (#675): in the URL, so the refresh keeps them.
  const more = workMore(sp.more);
  const href = (params: {
    from?: string;
    to?: string;
    view?: WorkView;
    policy?: string | null;
    more?: More;
  }) => workHref({ node, from, to, view, policy, ...params });
  const moreHref = (group: string) => href({ more: showMore(more, group) });

  // Every call starts at once; the page waits only for the nodes (Postgres, for the node picker). The board or
  // list, Working now and the delivered work each stream into their own card (#674): a slow or failing one
  // holds up nothing else.
  const now = view === "list" ? load((api) => api.workNow(node ? { node } : {})) : null;
  const items = load((api) => api.workItems({ ...filter, ...range, ...itemsPaging(view, more) }));
  const delivered = load((api) => api.workDelivered({ ...filter, ...range }));
  const nodes = canSeeTeams ? await load((api) => api.nodes()) : null;
  const options = nodes && "data" in nodes ? nodesWith(nodes.data.nodes, me.roles, "work.read") : [];

  return (
    <>
      <AutoRefresh seconds={REFRESH_SECONDS} />
      <PageHeader
        eyebrow="Insights"
        title={canSeeTeams ? "What is going on" : "Your work"}
        description={
          canSeeTeams
            ? "Who works on which issue or story right now, in which step of our process, and what was delivered. People are shown by name only where the team agreed to it; elsewhere you see the team."
            : "Your sessions right now and what you delivered. Team leads see the work of their teams."
        }
      />

      <Card title="Scope and period" className="mb-4">
        <form action="/insights/work" className="grid gap-3 sm:grid-cols-[2fr_1fr_1fr_auto]">
          {view === "kanban" ? <input type="hidden" name="view" value="kanban" /> : null}
          {policy ? <input type="hidden" name="policy" value={policy} /> : null}
          {canSeeTeams ? (
            <div>
              <label htmlFor="w-node" className={label}>
                Node
              </label>
              <NodePicker
                id="w-node"
                name="node"
                nodes={options}
                defaultValue={node}
                emptyOption={scopes.length !== 1 ? { label: "All of my scope", value: me.tenant } : undefined}
              />
            </div>
          ) : (
            <div />
          )}
          <div>
            <label htmlFor="w-from" className={label}>
              From
            </label>
            <input id="w-from" name="from" type="date" defaultValue={from} className={inputClass} />
          </div>
          <div>
            <label htmlFor="w-to" className={label}>
              To (inclusive)
            </label>
            <input id="w-to" name="to" type="date" defaultValue={to} className={inputClass} />
          </div>
          <div className="flex items-end">
            <button type="submit" className={buttonClass}>
              Show
            </button>
          </div>
        </form>
        <div className="mt-3 flex flex-wrap gap-2" aria-label="Periods">
          {today.map((p) => {
            const active = p.from === from && p.to === to;
            return (
              <Link
                key={p.id}
                href={href({ from: p.from, to: p.to })}
                aria-current={active ? "true" : undefined}
                className={cn(
                  "rounded-full border px-3 py-1 text-xs",
                  active
                    ? "border-accent bg-accent text-on-accent"
                    : "border-line-strong text-fg-muted hover:text-fg",
                )}
              >
                {p.label}
              </Link>
            );
          })}
        </div>
        {policy ? (
          <p className="mt-3 text-xs text-fg-muted">
            Only the work where the Tempa policy <Mono>{policy}</Mono> decided a tool call in this period
            {view === "list" ? " (Working now shows everyone)" : ""}.{" "}
            <Link href={href({ policy: null })} className="text-fg underline-offset-2 hover:underline">
              Show all work
            </Link>
          </p>
        ) : null}
      </Card>

      <div className="flex flex-col gap-4">
        {view === "kanban" ? (
          <Card
            id="work-kanban"
            title="Board"
            description={`${formatDate(from)} to ${formatDate(to)} · every work item in progress or delivered, by step · refreshes every ${REFRESH_SECONDS} seconds`}
            actions={<ViewSwitch view={view} href={(v) => href({ view: v })} />}
          >
            <Deferred promise={items} fallback={<CardLoading what="the board" />}>
              {(items) =>
                "error" in items ? (
                  <WorkError error={items.error} what="the work items" />
                ) : (
                  <Kanban data={items.data} moreHref={moreHref} />
                )
              }
            </Deferred>
          </Card>
        ) : (
          <>
            {now ? (
              // No placeholder: the card shows only while someone works (or when it cannot be read).
              <Deferred promise={now} fallback={null}>
                {(now) => <WorkingNow now={now} />}
              </Deferred>
            ) : null}
            <Card
              id="work-items"
              title="Work items"
              description={`${formatDate(from)} to ${formatDate(to)} · every work item in progress or delivered, live first, then the most recent · refreshes every ${REFRESH_SECONDS} seconds`}
              actions={<ViewSwitch view={view} href={(v) => href({ view: v })} />}
            >
              <Deferred promise={items} fallback={<CardLoading what="the work items" />}>
                {(items) =>
                  "error" in items ? (
                    <WorkError error={items.error} what="the work items" />
                  ) : (
                    <WorkList data={items.data} moreHref={moreHref(LIST_GROUP)} own={!canSeeTeams} />
                  )
                }
              </Deferred>
            </Card>
          </>
        )}
        <Card
          id="work-delivered"
          title="Delivered"
          description={`${formatDate(from)} to ${formatDate(to)} · cost is that of the whole sessions`}
          actions={
            <Deferred promise={delivered} fallback={null}>
              {(delivered) =>
                "data" in delivered && delivered.data.rows.length ? (
                  <a href={`/insights/work/delivered.csv?${query}`} className={secondaryButtonClass} download>
                    <Download className="size-4" aria-hidden strokeWidth={1.75} />
                    CSV
                  </a>
                ) : null
              }
            </Deferred>
          }
        >
          <Deferred promise={delivered} fallback={<CardLoading what="the delivered work" />}>
            {(delivered) =>
              "error" in delivered ? (
                <WorkError error={delivered.error} what="the delivered work" />
              ) : (
                <Delivered data={delivered.data} more={more} moreHref={moreHref(DELIVERED_GROUP)} />
              )
            }
          </Deferred>
        </Card>
      </div>
    </>
  );
}
