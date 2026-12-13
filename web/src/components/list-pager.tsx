import { secondaryButtonClass } from "./ui";

/**
 * Previous and Next under a list that tempa-api pages (TEMPA-253), with which part of the server's count the
 * page shows (`text`). Nothing when everything fits on one page.
 */
export function ListPager({
  page,
  text,
  label,
  onOffset,
}: {
  page: { offset: number; limit: number; total: number; next_offset: number | null };
  text: string;
  label: string;
  onOffset: (offset: number) => void;
}) {
  if (!page.total || (page.offset === 0 && page.next_offset === null)) return null;
  return (
    <nav aria-label={label} className="mt-3 flex flex-wrap items-center justify-end gap-3 text-sm">
      <span className="text-fg-muted" aria-live="polite">
        {text}
      </span>
      <button
        type="button"
        className={secondaryButtonClass}
        disabled={page.offset === 0}
        onClick={() => onOffset(Math.max(0, page.offset - page.limit))}
      >
        Previous
      </button>
      <button
        type="button"
        className={secondaryButtonClass}
        disabled={page.next_offset === null}
        onClick={() => page.next_offset !== null && onOffset(page.next_offset)}
      >
        Next
      </button>
    </nav>
  );
}
