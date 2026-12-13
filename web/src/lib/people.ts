/** The People view (TEMPA-064): pure helpers, shared by its components and tests. */
import type { Member, MemberSource, Role } from "./api-types";
import { ROLE_LABELS } from "./permissions";

export const SOURCE_LABELS: Record<MemberSource, string> = {
  config: "Config repo",
  manual: "Tempa",
  demo: "Demo",
  partner: "Partner",
};

export const SOURCE_HELP: Record<MemberSource, string> = {
  config:
    "From an Entra group mapped in the config repo. It follows the group: change the mapping in the config repo or the group's members in Entra.",
  manual: "Granted in Tempa, directly or by an accepted invite. Stays until someone revokes it here.",
  demo: "A fictional demo user on the dev installation.",
  partner:
    "Given by the partner that manages this tenant, to one of its own people. Revoke it here like any other role; the partner sees that you did.",
};

/** The sources whose roles can be revoked in Tempa: granted here, or given by the tenant's partner. */
export const REVOCABLE_SOURCES: readonly MemberSource[] = ["manual", "partner"];

export function roleLabel(role: string): string {
  return ROLE_LABELS[role as Role] ?? role;
}

export function isEmail(value: string): boolean {
  const v = value.trim();
  return v.length <= 254 && /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v);
}

/**
 * People to give a role at once (TEMPA-253): e-mail addresses from free text (one per line, or separated by
 * commas or spaces), lower-cased and once each, all with `role`; what is not an address apart.
 */
export function parseColleagues<R extends string>(
  text: string,
  role: R,
): { colleagues: { email: string; role: R }[]; invalid: string[] } {
  const parts = text
    .split(/[\s,;]+/)
    .map((p) => p.trim().toLowerCase())
    .filter(Boolean);
  const emails = [...new Set(parts.filter((p) => isEmail(p)))];
  const invalid = [...new Set(parts.filter((p) => !isEmail(p)))];
  return { colleagues: emails.map((email) => ({ email, role })), invalid };
}

/** May the viewer revoke this role here: managed in Tempa (or by the partner), up to the viewer's own. */
export function isRevocable(
  role: { role: Role; source: MemberSource },
  assignable: readonly Role[],
): boolean {
  return REVOCABLE_SOURCES.includes(role.source) && assignable.includes(role.role);
}

/** The person's roles the viewer may revoke here: the ones managed in Tempa, up to the viewer's own. */
export function revocableRoles(member: Member, assignable: readonly Role[]): Role[] {
  return member.roles.filter((r) => isRevocable(r, assignable)).map((r) => r.role);
}

/** "Ann (ann@x.nl)" or just the e-mail. */
export function personLabel(member: Pick<Member, "name" | "email">): string {
  return member.name && member.name !== member.email ? `${member.name} (${member.email})` : member.email;
}
