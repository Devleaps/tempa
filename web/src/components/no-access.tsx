import { CircleSlash } from "lucide-react";

/** A section the viewer's roles do not include, opened by a deep link. Said plainly, before any API call. */
export function NoAccess({ section, roles }: { section: string; roles: string }) {
  return (
    <div role="status" className="rounded-lg border border-line bg-bg-elev px-5 py-6">
      <div className="flex items-start gap-3">
        <CircleSlash className="mt-0.5 size-5 shrink-0 text-fg-muted" aria-hidden strokeWidth={1.5} />
        <div>
          <p className="font-medium text-fg">Not part of your roles</p>
          <p className="mt-1 text-sm text-fg-muted">
            {section} is for {roles}. Your roles come from your Entra groups (they change at your next
            sign-in) or are granted in Tempa by an admin.
          </p>
        </div>
      </div>
    </div>
  );
}
