import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { DocContent, DocsNav, DocsToc } from "@/components/docs-view";
import { PublicPage } from "@/components/public-shell";
import { docPage, parseDoc, type DocPage, type ParsedDoc } from "@/lib/docs";
import { readDoc } from "@/lib/docs-source";
import { publicAction } from "@/lib/module-slots";

export const dynamic = "force-dynamic";

type Props = { params: Promise<{ slug: string }> };

/** The allowlisted page and its parsed file; null for any other name or a missing file. */
async function load(slug: string): Promise<{ page: DocPage; doc: ParsedDoc } | null> {
  const page = docPage(slug);
  if (!page) return null;
  const source = await readDoc(page);
  return source === null ? null : { page, doc: parseDoc(source) };
}

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const loaded = await load((await params).slug);
  return loaded ? { title: loaded.page.title, description: loaded.doc.description || loaded.page.summary } : {};
}

/** One public doc (TEMPA-104), rendered from its file in `docs/`. */
export default async function DocSlugPage({ params }: Props) {
  const loaded = await load((await params).slug);
  if (!loaded) notFound();
  const action = await publicAction();
  return (
    <PublicPage action={action} current="/docs">
      <div className="mx-auto grid w-full max-w-6xl grid-cols-1 gap-10 px-4 py-10 md:grid-cols-[13rem_minmax(0,1fr)] lg:grid-cols-[13rem_minmax(0,1fr)_11rem]">
        <DocsNav current={loaded.page.slug} />
        <article className="min-w-0">
          <DocContent doc={loaded.doc} />
        </article>
        <DocsToc headings={loaded.doc.headings} />
      </div>
    </PublicPage>
  );
}
