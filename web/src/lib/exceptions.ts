/** Exception requests (TEMPA-278): the pure part of My decisions and the approvers' page. */
import type { ExceptionRequestStatus, RoleBinding } from "./api-types";
import { isUnder, type PickerNode } from "./node-picker";
import { scopesFor } from "./permissions";

export const STATUS_LABEL: Record<ExceptionRequestStatus, string> = {
  open: "Waiting for an approver",
  drafted: "Draft made",
  declined: "Declined",
  withdrawn: "Withdrawn",
};

export const STATUS_TONE: Record<ExceptionRequestStatus, "warn" | "ok" | "err" | "neutral"> = {
  open: "warn",
  drafted: "ok",
  declined: "err",
  withdrawn: "neutral",
};

/** What the draft made from a request means for the requester, from its status. */
export function draftLabel(status: string): string {
  if (status === "published") return "published: the exception is live";
  if (status === "discarded") return "discarded";
  return "waiting for approval and publish";
}

/** The characters the server refuses in an exception's command (tempa_config.model.SHELL_METACHARACTERS). */
const METACHARACTERS = new Set(";&|<>$`()\\\n\r'\"{}*?[]!#~");
export const MAX_COMMAND = 200;

/**
 * Why a proposed command would be refused, or null when it is fine (empty is fine: it is optional). The server
 * checks it again; this only says so before the round trip.
 */
export function commandProblem(command: string): string | null {
  const text = command.trim();
  if (!text) return null;
  if (text.length > MAX_COMMAND) return `Keep it under ${MAX_COMMAND} characters.`;
  const body = text.endsWith(":*") ? text.slice(0, -2) : text;
  if (!body.trim()) return "Name a command, for example terraform plan:*";
  const bad = [...new Set([...body].filter((c) => METACHARACTERS.has(c)))];
  if (bad.length) return `One plain command only: remove ${bad.map((c) => JSON.stringify(c)).join(" ")}.`;
  return null;
}

/** The nodes where the viewer may approve config: where a draft from a request may go. */
export function approvableNodes(nodes: readonly PickerNode[], roles: RoleBinding[]): PickerNode[] {
  const scopes = scopesFor(roles, "config.approve").map((path) => path.split(".").at(-1) ?? path);
  return nodes.filter((node) => scopes.some((scope) => isUnder(node, scope)));
}
