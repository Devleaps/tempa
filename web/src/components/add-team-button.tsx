"use client";

import { Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { ApiError, createApiClient } from "@/lib/api";
import { addNodeHref, pickOpenDraft } from "@/lib/add-node";
import { BFF_PREFIX } from "@/lib/bff";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

/**
 * "Add a team" under a node of the Tree page, for people who may edit the config: it opens the open draft (the
 * most recently changed one), or starts one, on its Tree tab with the add panel for this parent.
 */
export function AddTeamButton({ parent, name }: { parent: string; name: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const go = async () => {
    setBusy(true);
    setProblem(null);
    try {
      const open = pickOpenDraft((await api.drafts("open")).drafts);
      const draft = open ?? (await api.createDraft({ title: `Add a team under ${name}` }));
      router.push(addNodeHref(draft.id, parent));
    } catch (err) {
      setProblem(err instanceof ApiError ? err.detail : "Something went wrong. Try again.");
      setBusy(false);
    }
  };

  return (
    <span className="inline-flex items-center gap-2">
      <button
        type="button"
        onClick={() => void go()}
        disabled={busy}
        aria-label={`Add a team under ${name}`}
        className="inline-flex items-center gap-1 text-xs text-fg-muted hover:text-fg hover:underline disabled:opacity-45"
      >
        <Plus className="size-3.5" aria-hidden />
        Add a team
      </button>
      {problem ? (
        <span role="alert" className="text-xs text-err">
          {problem}
        </span>
      ) : null}
    </span>
  );
}
