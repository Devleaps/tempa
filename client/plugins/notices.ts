// THIRD_PARTY_NOTICES.md for the bundled CLI (TEMPA-110): every npm package esbuild put into dist/tempa.js (and so
// into each plugin's bin/tempa.mjs), with its version, licence and full licence text. client/build.mjs writes it
// next to dist/tempa.js from the bundle's metafile; the plugin build ships it at the plugin root.
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { packageDirs } from "../sea/build.js";

/** The notices file, next to dist/tempa.js and at the root of every plugin and plugin repository. */
export const NOTICES = "THIRD_PARTY_NOTICES.md";

export interface NoticePackage {
  name: string;
  version: string;
  /** The SPDX expression from package.json. */
  license: string;
  licenseText: string;
  /** The package's NOTICE file, which Apache-2.0 requires to be passed on with it. */
  noticeText?: string;
}

const LICENSE_FILE = /^(licen[cs]e|copying)([-.][\w.-]+)?$/i;
const NOTICE_FILE = /^notice(\.(md|txt))?$/i;

/** The licence file among a package directory's entries: LICENSE before LICENSE.md before LICENSE-MIT. */
export function licenseFile(entries: string[]): string | undefined {
  return shortest(entries.filter((e) => LICENSE_FILE.test(e)));
}

function shortest(names: string[]): string | undefined {
  return names.sort((a, b) => a.length - b.length || (a < b ? -1 : 1))[0];
}

/** The notices: a table of every package, then each licence in full. One entry per name and version. */
export function renderNotices(packages: NoticePackage[]): string {
  const unique = new Map(packages.map((p) => [`${p.name}@${p.version}`, p]));
  const sorted = [...unique.values()].sort(
    (a, b) => a.name.localeCompare(b.name) || a.version.localeCompare(b.version),
  );
  const lines = [
    "# Third-party notices",
    "",
    "The tempa CLI (`bin/tempa.mjs` in a plugin, `dist/tempa.js` in the npm package) contains the open source",
    "software listed below. Each component is licensed under its own licence, reproduced here in full, and is",
    "not covered by Tempa's EUPL-1.2 (`LICENSE`).",
    "",
    "| Package | Version | Licence |",
    "| ------- | ------- | ------- |",
    ...sorted.map((p) => `| ${p.name} | ${p.version} | ${p.license} |`),
  ];
  for (const p of sorted) {
    lines.push("", `## ${p.name} ${p.version}`, "", `Licence: ${p.license}`, "", ...block(p.licenseText));
    if (p.noticeText) lines.push("", "NOTICE:", "", ...block(p.noticeText));
  }
  return `${lines.join("\n")}\n`;
}

/** Text verbatim in a fenced block, with a fence longer than any backtick run inside it. */
function block(text: string): string[] {
  const fence = "`".repeat(Math.max(3, longestBacktickRun(text) + 1));
  return [`${fence}text`, text.replace(/\r\n/g, "\n").trimEnd(), fence];
}

function longestBacktickRun(text: string): number {
  return Math.max(0, ...[...text.matchAll(/`+/g)].map((m) => m[0].length));
}

/**
 * The bundled packages, read from the files the bundle was built from (esbuild's metafile inputs and the embedded
 * WebAssembly). Throws when a package has no name, version, licence or licence file: shipping it without its
 * notice would breach its licence.
 */
export function collectNotices(inputs: string[]): NoticePackage[] {
  return packageDirs(inputs).map((dir) => {
    const pkg = JSON.parse(readFileSync(join(dir, "package.json"), "utf8")) as Record<string, unknown>;
    const { name, version } = pkg;
    if (typeof name !== "string" || typeof version !== "string")
      throw new Error(`${dir}/package.json has no name or version`);
    const license = typeof pkg.license === "string" ? pkg.license : undefined;
    const entries = readdirSync(dir);
    const file = licenseFile(entries);
    if (!license || !file)
      throw new Error(`${name}@${version} has no ${license ? "licence file" : "licence in package.json"}`);
    const notice = shortest(entries.filter((e) => NOTICE_FILE.test(e)));
    return {
      name,
      version,
      license,
      licenseText: readFileSync(join(dir, file), "utf8"),
      ...(notice ? { noticeText: readFileSync(join(dir, notice), "utf8") } : {}),
    };
  });
}

/** Writes the notices for a bundle built from `inputs` (absolute paths) to `out`; returns how many packages. */
export function writeNotices(inputs: string[], out: string): number {
  const packages = collectNotices(inputs);
  if (!packages.length) throw new Error("found no bundled npm packages in esbuild's metafile");
  writeFileSync(out, renderNotices(packages));
  return packages.length;
}
