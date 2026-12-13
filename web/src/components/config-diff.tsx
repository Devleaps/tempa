import type { DraftFileDiff, DraftSemantic } from "@/lib/api-types";
import { diffLines, semanticLines, type DiffLineKind } from "@/lib/drafts";
import { Badge, Mono, cn } from "./ui";

/**
 * How a config change reads, shared by a draft's diff and the compare of two versions (TEMPA-271): what it
 * means for the nodes, settings and assets, then per file a unified diff. No state: renders on the server
 * and in client components alike.
 */

const LINE_CLASS: Record<DiffLineKind, string> = {
  meta: "text-fg-subtle",
  hunk: "text-fg-muted",
  add: "bg-ok/10 text-ok",
  del: "bg-err/10 text-err",
  context: "text-fg",
};

/** What the change means; `semantic` null: it could not be worked out, `unknown` says why. */
export function SemanticSummary({ semantic, unknown }: { semantic: DraftSemantic | null; unknown: string }) {
  if (!semantic) return <p className="text-sm text-err">{unknown}</p>;
  const meaning = semanticLines(semantic);
  if (!meaning.length) {
    return <p className="text-sm text-fg-muted">No change to the tree, the settings or the assets.</p>;
  }
  return (
    <ul className="list-disc pl-5 text-sm">
      {meaning.map((line) => (
        <li key={line}>{line}</li>
      ))}
    </ul>
  );
}

/** Per file added, removed or changed, with its text diff (open when there are only a few). */
export function FileDiffs({ files }: { files: DraftFileDiff[] }) {
  return (
    <>
      {files.map((f) => (
        <details key={f.path} open={files.length <= 5}>
          <summary className="cursor-pointer text-sm">
            <Mono>{f.path}</Mono> <Badge tone={f.status === "removed" ? "err" : "ok"}>{f.status}</Badge>
            {f.truncated ? <span className="ml-1 text-xs text-fg-subtle">(cut)</span> : null}
          </summary>
          {f.binary ? (
            <p className="mt-1 text-xs text-fg-muted">A binary file: no text diff.</p>
          ) : f.diff ? (
            <pre className="mt-1 overflow-x-auto rounded-md border border-line bg-bg-inset p-2 font-mono text-xs">
              {diffLines(f.diff).map((line, i) => (
                <span key={i} className={cn("block", LINE_CLASS[line.kind])}>
                  {line.text || " "}
                </span>
              ))}
            </pre>
          ) : (
            <p className="mt-1 text-xs text-fg-muted">Too large to show, or only the mode changed.</p>
          )}
        </details>
      ))}
    </>
  );
}
