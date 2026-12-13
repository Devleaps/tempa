"use client";

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { createApiClient } from "@/lib/api";
import type { ConfigExport, ConfigImport, ConfigMode, ConfigModeSwitch } from "@/lib/api-types";
import { BFF_PREFIX } from "@/lib/bff";
import { MODE_TEXT, otherMode, summaryText } from "@/lib/source-switch";
import { Dialog } from "./dialog";
import { FormAlert } from "./form-alert";
import {
  ExternalLink,
  Mono,
  buttonClass,
  dangerButtonClass,
  inputClass,
  labelClass,
  secondaryButtonClass,
} from "./ui";

/** The browser's API client: the BFF proxy adds the token on the server (lib/bff.ts). */
const api = createApiClient({ baseUrl: BFF_PREFIX });

type Confirm = "export" | "import" | "mode" | null;

function Files({ files }: { files: ConfigExport["files"] }) {
  if (!files.length) return null;
  return (
    <ul className="mt-1 max-h-40 overflow-y-auto font-mono text-xs">
      {files.map((f) => (
        <li key={f.path}>
          {f.status} {f.path}
        </li>
      ))}
    </ul>
  );
}

/**
 * Switching the source of truth (TEMPA-090), for platform owners: the mode, a download of live as a zip, and
 * the export (live as a new branch of the config repo, for a pull request), the import (the config branch's
 * head as the managed config) and the mode switch, each as a dry run first and then behind a confirmation.
 */
export function SourceSwitchView({
  mode: current,
  hasSource,
  onModeChange: setCurrent,
}: {
  mode: ConfigMode;
  hasSource: boolean;
  /** The mode after an import or a switch; the Config source card holds it (TEMPA-210). */
  onModeChange: (mode: ConfigMode) => void;
}) {
  const [confirm, setConfirm] = useState<Confirm>(null);
  const [branch, setBranch] = useState("");
  const [force, setForce] = useState(false);
  const [exported, setExported] = useState<ConfigExport | null>(null);
  const [imported, setImported] = useState<ConfigImport | null>(null);
  const [switched, setSwitched] = useState<ConfigModeSwitch | null>(null);
  const target = otherMode(current);

  const exportRun = useMutation({
    mutationFn: (dryRun: boolean) =>
      api.exportConfigPush({ dry_run: dryRun, ...(branch.trim() ? { branch: branch.trim() } : {}) }),
    onSuccess: (answer) => {
      setExported(answer);
      if (!answer.dry_run) setConfirm(null);
    },
  });
  const importRun = useMutation({
    mutationFn: (dryRun: boolean) => api.importConfig(dryRun),
    onSuccess: (answer) => {
      setImported(answer);
      if (!answer.dry_run) {
        setConfirm(null);
        setCurrent("managed");
      }
    },
  });
  const modeRun = useMutation({
    mutationFn: (dryRun: boolean) => api.setConfigMode({ mode: target, dry_run: dryRun, force }),
    onSuccess: (answer) => {
      setSwitched(answer);
      if (!answer.dry_run) {
        setConfirm(null);
        setCurrent(answer.mode);
      }
    },
  });

  return (
    <section aria-label="Source of truth" className="flex flex-col gap-3">
      <h3 className="text-sm font-medium text-fg">Source of truth</h3>
      <p className="text-sm text-fg-muted">{MODE_TEXT[current]}.</p>
      <div className="flex flex-wrap gap-2">
        <a href="/api/config/export" className={secondaryButtonClass} download>
          Download live as a zip
        </a>
        {hasSource ? (
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => exportRun.mutate(true)}>
              Preview the export
            </button>
            <button type="button" className={secondaryButtonClass} onClick={() => importRun.mutate(true)}>
              Preview the import
            </button>
            <button type="button" className={secondaryButtonClass} onClick={() => modeRun.mutate(true)}>
              Preview switching to {target}
            </button>
          </>
        ) : null}
      </div>
      <FormAlert error={exportRun.error ?? importRun.error ?? modeRun.error} />

      {exported ? (
        <div className="rounded-md border border-line p-3 text-sm">
          {exported.dry_run ? (
            <>
              <p>
                The config repo&apos;s <Mono>{exported.base.branch}</Mono> against live{" "}
                <Mono>{exported.live.ref}</Mono>: {summaryText(exported.summary)}.
              </p>
              <Files files={exported.files} />
              <button
                type="button"
                className={`${buttonClass} mt-2`}
                disabled={!exported.files.length}
                onClick={() => setConfirm("export")}
              >
                Push live to a new branch
              </button>
            </>
          ) : exported.unchanged ? (
            <p>The repo already has the live tree: nothing was pushed.</p>
          ) : (
            <p>
              Pushed <Mono>{exported.branch}</Mono> ({exported.sha?.slice(0, 12)}).{" "}
              {exported.compare_url ? (
                <ExternalLink href={exported.compare_url}>Open the pull request</ExternalLink>
              ) : (
                "Open a pull request from it into the config branch on your Git host."
              )}
            </p>
          )}
        </div>
      ) : null}

      {imported ? (
        <div className="rounded-md border border-line p-3 text-sm">
          {imported.dry_run ? (
            <>
              <p>
                <Mono>{imported.head.branch}</Mono> at <Mono>{imported.head.sha.slice(0, 12)}</Mono> against
                live: {summaryText(imported.summary)};{" "}
                {imported.valid ? "valid" : `${imported.errors} error(s), it cannot be imported`}.
              </p>
              <Files files={imported.files} />
              <button
                type="button"
                className={`${buttonClass} mt-2`}
                disabled={!imported.valid}
                onClick={() => setConfirm("import")}
              >
                Import and switch to managed
              </button>
            </>
          ) : (
            <p>
              Imported as version <Mono>{imported.version?.ref}</Mono>; Tempa is the source of truth now.
            </p>
          )}
        </div>
      ) : null}

      {switched ? (
        <div className="rounded-md border border-line p-3 text-sm">
          {switched.dry_run ? (
            <>
              <p>
                Switching to <Mono>{switched.mode}</Mono>
                {switched.mode === "git"
                  ? switched.head_is_live
                    ? ": the config repo's head is what is live."
                    : `: the next sync publishes the config repo's head over live (${summaryText(switched.summary)}). Export live and merge it first, or switch anyway.`
                  : ": the Git sync stops; drafts publish here."}
              </p>
              {switched.mode === "git" && !switched.head_is_live ? (
                <label className="mt-2 flex items-center gap-2">
                  <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
                  Switch anyway (the head replaces live)
                </label>
              ) : null}
              <button type="button" className={`${buttonClass} mt-2`} onClick={() => setConfirm("mode")}>
                Switch to {switched.mode}
              </button>
            </>
          ) : (
            <p>
              The source of truth is <Mono>{switched.mode}</Mono> now.
            </p>
          )}
        </div>
      ) : null}

      <Dialog
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        title={
          confirm === "export"
            ? "Push live to a new branch?"
            : confirm === "import"
              ? "Import the config repo?"
              : `Switch to ${target}?`
        }
        actions={
          <>
            <button type="button" className={secondaryButtonClass} onClick={() => setConfirm(null)}>
              Cancel
            </button>
            <button
              type="button"
              className={confirm === "export" ? buttonClass : dangerButtonClass}
              disabled={exportRun.isPending || importRun.isPending || modeRun.isPending}
              onClick={() =>
                confirm === "export"
                  ? exportRun.mutate(false)
                  : confirm === "import"
                    ? importRun.mutate(false)
                    : modeRun.mutate(false)
              }
            >
              {confirm === "export" ? "Push" : confirm === "import" ? "Import" : "Switch"}
            </button>
          </>
        }
      >
        {confirm === "export" ? (
          <label className="block">
            <span className={labelClass}>Branch (optional; never the config branch)</span>
            <input
              className={inputClass}
              value={branch}
              placeholder="tempa/export-…"
              onChange={(e) => setBranch(e.target.value)}
            />
          </label>
        ) : confirm === "import" ? (
          <p>The head becomes the live version for every developer, and Tempa becomes the source of truth.</p>
        ) : (
          <p>{MODE_TEXT[target]}.</p>
        )}
        <FormAlert error={exportRun.error ?? importRun.error ?? modeRun.error} />
      </Dialog>
    </section>
  );
}
