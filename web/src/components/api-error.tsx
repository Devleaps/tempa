import { CircleSlash, CloudOff, SearchX, TriangleAlert } from "lucide-react";
import type { ApiError } from "@/lib/api";
import { errorCopy } from "@/lib/error-copy";

const ICONS = { forbidden: CircleSlash, notFound: SearchX, unavailable: CloudOff, other: TriangleAlert };

/** What a failed API call means to the viewer. A 403 says plainly that this is outside their part of the tree. */
export function ApiErrorState({ error, what }: { error: ApiError; what?: string }) {
  const copy = errorCopy(error, what);
  const Icon = ICONS[copy.kind];
  return (
    <div
      role={copy.kind === "other" ? "alert" : "status"}
      className="rounded-lg border border-line bg-bg-elev px-5 py-6"
    >
      <div className="flex items-start gap-3">
        <Icon className="mt-0.5 size-5 shrink-0 text-fg-muted" aria-hidden strokeWidth={1.5} />
        <div className="min-w-0">
          <p className="font-medium text-fg">{copy.title}</p>
          <p className="mt-1 text-sm text-fg-muted">{copy.body}</p>
          {copy.detail ? <p className="mt-2 font-mono text-xs text-fg-subtle">{copy.detail}</p> : null}
        </div>
      </div>
    </div>
  );
}
