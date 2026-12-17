import Link from "next/link";
import { CONNECT_REPO_HREF, EDIT_CONFIG_HREF, type ConfigHome } from "@/lib/config-home";
import { EmptyState, ExternalLink, Mono, buttonClass, secondaryButtonClass } from "./ui";

/**
 * Where the tenant's config is changed, in a sentence (inline, for a page description): here in drafts for a
 * managed tenant, else its own Git repo (and a draft here for people who may edit). Nothing when unknown.
 */
export function ConfigHomeNote({ home, canEdit }: { home: ConfigHome; canEdit: boolean }) {
  const edit = (
    <Link href={EDIT_CONFIG_HREF} className="underline">
      a draft
    </Link>
  );
  if (home.managed) {
    return canEdit ? (
      <>The config is managed in Tempa: change it in {edit}.</>
    ) : (
      <>The config is managed in Tempa: platform owners change it in drafts.</>
    );
  }
  if (!home.name) return null;
  const repo = home.url ? <ExternalLink href={home.url}>{home.name}</ExternalLink> : <Mono>{home.name}</Mono>;
  return canEdit ? (
    <>
      The config comes from {repo}: change it there by pull request, or in {edit}.
    </>
  ) : (
    <>The config comes from {repo}.</>
  );
}

/**
 * A tenant that never published a config version: what to do next for people who may edit the config (start a
 * draft, add the teams, publish it; or connect a Git repo), and a neutral line for everyone else.
 */
export function NoConfigYet({ canEdit }: { canEdit: boolean }) {
  return (
    <EmptyState title="No configuration published yet">
      {canEdit ? (
        <>
          <p>
            Start a draft, add your teams and repos in its Tree tab, then publish it. Or connect a Git repo
            and Tempa publishes its branch.
          </p>
          <span className="mt-3 flex flex-wrap justify-center gap-2">
            <Link href={EDIT_CONFIG_HREF} className={buttonClass}>
              Start a draft
            </Link>
            <Link href={CONNECT_REPO_HREF} className={secondaryButtonClass}>
              Connect a Git repo
            </Link>
          </span>
        </>
      ) : (
        <p>
          The tenant&apos;s platform owners have not published its config yet. Profiles show here once they
          do.
        </p>
      )}
    </EmptyState>
  );
}
