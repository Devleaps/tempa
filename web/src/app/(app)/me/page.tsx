import { Search } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { ApiErrorState } from "@/components/api-error";
import { NoConfigYet } from "@/components/config-home";
import { CoverageMatrix } from "@/components/coverage";
import { LiveExplainPanel } from "@/components/live-explain";
import { RecentDecisions } from "@/components/my-profile";
import { ProfileSections } from "@/components/profile-sections";
import { QueryProvider } from "@/components/query-provider";
import { Badge, Card, Mono, PageHeader, inputClass, secondaryButtonClass } from "@/components/ui";
import { ModeBadge } from "@/components/why";
import { configHome, noLiveConfig } from "@/lib/config-home";
import { canOnTenant } from "@/lib/drafts";
import { configRepo } from "@/lib/env";
import { latestDecisions, matchedByNote, repoChoices } from "@/lib/my-profile";
import { MY_PROFILE_HREF } from "@/lib/nav";
import { hasPermission } from "@/lib/permissions";
import { getViewer, load } from "@/lib/server-api";
import { MODES, MODE_INFO, modeCounts, pathChain, profileSections, shortSha } from "@/lib/why";

export const metadata: Metadata = { title: "My profile" };

type Params = { searchParams: Promise<{ repo?: string }> };

/**
 * My profile (TEMPA-258): what the viewer's own coding agent gets in a repo, as their CLI gets it, with the
 * level that set every item; Explain against it; and their latest decisions with why. For everyone signed in,
 * developers included; only their own (`GET /v1/me/profile`, `POST /v1/me/explain`).
 */
export default async function MyProfilePage({ searchParams }: Params) {
  const me = await getViewer();
  if (!me) return null;
  const repo = ((await searchParams).repo ?? "").trim();
  const [mine, decisions, listing] = await Promise.all([
    load((api) => api.myProfile(repo || undefined)),
    load((api) => api.myDecisions()),
    // Where the config lives, for the file links (managed: none).
    hasPermission(me.roles, "config.read") ? load((api) => api.drafts()) : null,
  ]);

  return (
    <>
      <PageHeader
        eyebrow="Me"
        title="My profile"
        description="What your coding agent gets from Tempa in a repo, and why: every item names the level of your organisation that set it."
      />
      {"error" in mine && noLiveConfig(mine.error) ? (
        <NoConfigYet canEdit={canOnTenant(me.roles, "config.edit")} />
      ) : "error" in mine ? (
        <ApiErrorState error={mine.error} what="your profile" />
      ) : (
        (() => {
          const p = mine.data;
          const home = configHome(listing && "data" in listing ? listing.data : null, configRepo());
          const sections = profileSections(p.profile, p.sources, {
            chains: p.chains,
            ruleSources: p.rule_sources,
          });
          const counts = modeCounts(sections);
          const path = pathChain(p.profile.node.path).map((step) => step.id);
          return (
            <>
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
                <Card
                  title="Repo"
                  description="The git remote of a repo you work in, as in git remote get-url origin"
                  className="lg:col-span-2"
                >
                  <form className="flex gap-2" action={MY_PROFILE_HREF}>
                    <label htmlFor="my-repo" className="sr-only">
                      Repo
                    </label>
                    <input
                      id="my-repo"
                      name="repo"
                      list="my-repos"
                      defaultValue={p.repo ?? repo}
                      spellCheck={false}
                      placeholder="github.com/your-org/your-repo"
                      className={`${inputClass} font-mono`}
                    />
                    <datalist id="my-repos">
                      {repoChoices(p.repos, p.repo).map((r) => (
                        <option key={r} value={r} />
                      ))}
                    </datalist>
                    <button type="submit" className={secondaryButtonClass} aria-label="Show my profile there">
                      <Search className="size-4" aria-hidden strokeWidth={1.5} />
                    </button>
                  </form>
                  <p className="mt-3 text-sm text-fg-muted">{matchedByNote(p.matched_by, p.repo, p.node)}</p>
                  {p.repo ? (
                    <Link
                      href={MY_PROFILE_HREF}
                      className="mt-2 inline-block text-xs text-fg-muted hover:underline"
                    >
                      Show my profile outside a repo
                    </Link>
                  ) : null}
                </Card>
                <Card title="Team">
                  <p className="text-sm">
                    <Mono>{p.profile.node.path}</Mono>
                  </p>
                  <p className="mt-2">
                    <Badge title="Config version the profile was resolved from">
                      config {shortSha(p.version)}
                    </Badge>
                  </p>
                </Card>
              </div>

              <div className="mt-4">
                <QueryProvider>
                  <LiveExplainPanel
                    node={p.node}
                    path={path}
                    people={[]}
                    mine={{ repo: p.repo }}
                    description="What Tempa decides for a command or a tool call of yours in this repo, and how it comes about"
                  />
                </QueryProvider>
              </div>

              <section aria-labelledby="effective-title" className="mt-8">
                <h2 id="effective-title" className="font-display text-xl font-semibold">
                  What your agent gets
                </h2>
                <p className="mt-0.5 mb-4 text-sm text-fg-muted">
                  For every item the level that set it, its mode and the config version. Open an item to see
                  every level that added, removed, overrode or locked it.
                </p>
                <dl className="mb-4 flex flex-wrap gap-x-5 gap-y-2 rounded-lg border border-line bg-bg-elev px-4 py-3 text-sm">
                  {MODES.map((m) => (
                    <div key={m} className="flex items-center gap-2">
                      <dt>
                        <ModeBadge mode={m} />
                      </dt>
                      <dd className="text-fg-muted">
                        <span className="tempa-num font-medium text-fg">{counts[m]}</span> ·{" "}
                        {MODE_INFO[m].description}
                      </dd>
                    </div>
                  ))}
                </dl>
                {p.coverage ? (
                  <div className="mb-4">
                    <CoverageMatrix coverage={p.coverage} />
                  </div>
                ) : null}
                <ProfileSections
                  sections={sections}
                  nodePath={p.profile.node.path}
                  linkableNodes={[]}
                  home={home}
                  telemetry={p.profile.telemetry}
                  coverage={p.coverage}
                />
              </section>
            </>
          );
        })()
      )}

      <section aria-labelledby="decisions-title" className="mt-8">
        <h2 id="decisions-title" className="mb-4 font-display text-xl font-semibold">
          My latest decisions
        </h2>
        {"error" in decisions ? (
          <ApiErrorState error={decisions.error} what="your decisions" />
        ) : (
          <RecentDecisions decisions={latestDecisions(decisions.data.decisions)} />
        )}
      </section>
    </>
  );
}
