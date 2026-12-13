// Which SDLC step a tool call gives away, from the profile's step model (TEMPA-034). Pure.
import { isAbsolute, relative } from "node:path";

import type { Profile } from "../generated/index.js";

export interface StepRef {
  step: string;
  sub_step?: string;
}

/** `develop.test` → { step: develop, sub_step: test }. */
export function parseStep(value: string): StepRef {
  const [step, sub] = value.split(".", 2) as [string, string | undefined];
  return sub ? { step, sub_step: sub } : { step };
}

export function stepLabel(ref: StepRef): string {
  return ref.sub_step ? `${ref.step}.${ref.sub_step}` : ref.step;
}

/** Every step a work item can be in: `step.sub_step`, or the step itself when it has no sub-steps. */
export function stepNames(profile: Profile | undefined): string[] {
  return (profile?.steps?.steps ?? []).flatMap((s) =>
    s.sub_steps.length ? s.sub_steps.map((sub) => `${s.id}.${sub.id}`) : [s.id],
  );
}

/** Whether `ref` is a step (and sub-step) of the profile's model. */
export function knownStep(profile: Profile | undefined, ref: StepRef): boolean {
  const step = profile?.steps?.steps.find((s) => s.id === ref.step);
  return !!step && (!ref.sub_step || step.sub_steps.some((sub) => sub.id === ref.sub_step));
}

function compile(pattern: string | null | undefined, whole = false): RegExp | undefined {
  if (!pattern) return undefined;
  try {
    return new RegExp(whole ? `^(?:${pattern})$` : pattern);
  } catch {
    return undefined;
  }
}

/** The command or file a tool call is about, relative to the repo for files. */
function subject(toolInput: unknown, root: string | undefined): { command?: string; path?: string } {
  if (!toolInput || typeof toolInput !== "object") return {};
  const input = toolInput as Record<string, unknown>;
  const command = typeof input.command === "string" ? input.command : undefined;
  const raw = [input.file_path, input.notebook_path, input.path].find((v) => typeof v === "string") as
    string | undefined;
  const path = raw && root && isAbsolute(raw) ? relative(root, raw) : raw;
  return { ...(command ? { command } : {}), ...(path ? { path } : {}) };
}

/** The step the first matching rule names, or undefined. */
export function inferStep(
  profile: Profile | undefined,
  toolName: string,
  toolInput: unknown,
  root?: string,
): StepRef | undefined {
  const { command, path } = subject(toolInput, root);
  for (const rule of profile?.steps?.rules ?? []) {
    if (!compile(rule.tool, true)?.test(toolName)) continue;
    if (rule.command && !(command !== undefined && compile(rule.command)?.test(command))) continue;
    if (rule.path && !(path !== undefined && compile(rule.path)?.test(path))) continue;
    return parseStep(rule.step);
  }
  return undefined;
}
