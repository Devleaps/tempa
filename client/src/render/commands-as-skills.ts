// Degrade rule `commands-as-skills`: a harness without (or with deprecated) custom commands gets each command
// as a skill. The skill keeps the command's name, so the developer still asks for it by name, and its
// description says so. The result is an ordinary skill asset: the harness renders it like any other skill.
// Pure.
import type { Asset } from "../generated/index.js";
import { removeFrontmatterKey, setFrontmatterKey, splitFrontmatter, yamlString } from "./markdown.js";

/** Claude Code command frontmatter a skill has no use for; dropped, and reported. */
const COMMAND_ONLY_KEYS = ["argument-hint", "allowed-tools", "model", "disable-model-invocation"];

export interface CommandSkill {
  skill: Asset;
  /** Command frontmatter keys the skill does not carry. */
  dropped: string[];
}

function frontmatterValue(lines: string[], key: string): string | undefined {
  const line = lines.find((l) => new RegExp(`^${key}\\s*:`).test(l));
  const value = line?.replace(new RegExp(`^${key}\\s*:\\s*`), "").trim();
  if (!value || /^[>|]/.test(value)) return undefined;
  return value.replace(/^(["'])(.*)\1$/, "$2");
}

export function commandAsSkill(command: Asset): CommandSkill {
  const { frontmatter, body } = splitFrontmatter(command.content);
  let lines = frontmatter ?? [];
  const what =
    frontmatterValue(lines, "description") ?? command.description?.trim().split("\n")[0] ?? command.name;
  const hint = frontmatterValue(lines, "argument-hint");
  const dropped = COMMAND_ONLY_KEYS.filter((k) => lines.some((l) => new RegExp(`^${k}\\s*:`).test(l)));
  for (const key of COMMAND_ONLY_KEYS) lines = removeFrontmatterKey(lines, key);
  const description = `${what.replace(/[.\s]+$/, "")}. Use when the developer asks for the ${command.name} command.`;
  lines = setFrontmatterKey(lines, "description", yamlString(description));
  lines = setFrontmatterKey(lines, "name", command.name);

  const notes: string[] = [];
  if (hint) notes.push(`Arguments: ${hint}.`);
  if (/\$(ARGUMENTS|\d)/.test(body))
    notes.push(
      "`$ARGUMENTS` below stands for what the developer wrote after the command name; `$1`, `$2` for its " +
        "first, second word.",
    );
  const text = notes.length ? `${notes.join(" ")}\n\n${body}` : body;
  return {
    skill: {
      ...command,
      description,
      content: `---\n${lines.join("\n")}\n---\n${text}`,
    },
    dropped,
  };
}

export interface CommandsAsSkills {
  skills: Asset[];
  /** Commands not rendered (a skill already has the name), and dropped frontmatter, with the reason. */
  skipped: { asset: string; reason: string }[];
}

/** Every command as a skill, next to the profile's own skills; a skill wins a name clash. */
export function commandsAsSkills(commands: Asset[], skills: Asset[]): CommandsAsSkills {
  const taken = new Set(skills.map((s) => s.name));
  const out: CommandsAsSkills = { skills: [], skipped: [] };
  for (const command of commands) {
    if (taken.has(command.name)) {
      out.skipped.push({ asset: command.name, reason: "a skill has the same name; command not rendered" });
      continue;
    }
    taken.add(command.name);
    const { skill, dropped } = commandAsSkill(command);
    out.skills.push(skill);
    if (dropped.length)
      out.skipped.push({ asset: command.name, reason: `as a skill without ${dropped.join(", ")}` });
  }
  return out;
}
