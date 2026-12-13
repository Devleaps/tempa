import type { Metadata } from "next";
import { ApiErrorState } from "@/components/api-error";
import { NotOperator, OperatorNav } from "@/components/operator-nav";
import { OperatorSearchResults } from "@/components/operator-search";
import { EmptyState, PageHeader } from "@/components/ui";
import { getViewer, load } from "@/lib/server-api";

export const metadata: Metadata = { title: "Search · Operator console" };

/** One search across tenants, people and devices (TEMPA-282): operators only, every search audited. */
export default async function OperatorSearchPage({
  searchParams,
}: {
  searchParams: Promise<{ q?: string | string[] }>;
}) {
  const me = await getViewer();
  if (!me) return null;
  const header = (
    <PageHeader
      eyebrow="Operator console"
      title="Search"
      description="Tenants by id or name, people by e-mail address and devices by name or id, across every tenant. Each result links to its tenant's page. Every search is recorded in the operators' audit log."
    />
  );
  if (!me.operator) {
    return (
      <>
        {header}
        <NotOperator reason={me.operator_refused} />
      </>
    );
  }
  const raw = (await searchParams).q;
  const query = (Array.isArray(raw) ? raw[0] : raw)?.trim() ?? "";
  const result = query.length >= 2 ? await load((api) => api.operatorSearch(query)) : null;
  return (
    <>
      {header}
      <OperatorNav installation={me} current={null} query={query} />
      {result === null ? (
        <EmptyState title="Search for at least 2 characters" />
      ) : "error" in result ? (
        <ApiErrorState error={result.error} what="the search" />
      ) : (
        <OperatorSearchResults found={result.data} />
      )}
    </>
  );
}
