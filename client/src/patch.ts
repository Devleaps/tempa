// The `apply_patch` format of Codex and Copilot. Pure.

/** The files a patch adds, updates, moves to or deletes. Its content lines start with +, - or a space. */
const PATCH_FILE = /^[ \t]*\*\*\* (?:(?:Add|Update|Delete) File|Move to):(.*)$/gm;

/** The files the patch in `text` names: a patch as such, or a shell command that holds one. */
export function patchPaths(text: string): string[] {
  return [...text.matchAll(PATCH_FILE)].map((match) => (match[1] ?? "").trim()).filter(Boolean);
}
