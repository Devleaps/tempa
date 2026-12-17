// Adds the modules' console pages to the tempa-web build (TEMPA-319, TEMPA-324, docs/modules.md), the way the
// plugin build lays plugins/overlays/<harness>/ over plugins/core/. A module brings its pages and Next.js API
// routes as modules/<id>/web/app/<path> at the repository root (or <dir>/<id>/web/app and <dir>/<id>/app in a
// folder named by TEMPA_WEB_MODULES, several separated by the path delimiter); they are copied to
// src/app/(app)/(modules)/<path>/, inside the signed-in console, so a page is served at /<path> and a route at
// /api/<path>. Public pages, outside the signed-in console (Tempa Cloud's pricing and signup, TEMPA-325), come as
// modules/<id>/web/public-app/<path> (or <dir>/<id>/public-app) and are copied to src/app/(public-modules)/<path>/,
// next to the core's public pages, and served at /<path> as well. Without modules there are no such folders and
// the build is the Community console.
//
// TEMPA_MODULES picks the modules (ids separated by spaces or commas, as in the image build argument); unset or
// `all` takes every module found, an empty value none. A named module that is not there stops the build; one
// without pages (an API-only module) brings nothing.
//
// A module page never replaces a core page: a path the core has (signed in or public), or that two modules both
// bring (in either folder), stops the build.
//
// It also writes src/generated/module-pages.ts: the URL paths of the public pages the modules brought, so the
// core can link to a module's page or send a visitor's "/" to a module's home page only when the build has it,
// and src/generated/module-slots.ts: each module's slots (app/_slots/<id>.tsx, src/lib/module-slots.ts), the
// cards, tabs and hooks a module adds to core pages. Without modules both lists are empty.
// `pnpm dev`, `pnpm build`, `pnpm lint`, `pnpm typecheck`, `pnpm test` and web/Dockerfile (through `pnpm build`)
// run this first.
// Usage: node scripts/modules.mjs
import { cpSync, existsSync, mkdirSync, readdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { delimiter, join, relative } from "node:path";
import process from "node:process";
import { URL, fileURLToPath } from "node:url";

const MODULE_ID = /^[a-z][a-z0-9_]{0,39}$/;

/** The two kinds of pages a module brings: its folder's name and where the overlay copies it, under src/app. */
const KINDS = [
  { key: "app", folder: "app", target: ["(app)", "(modules)"] },
  { key: "publicApp", folder: "public-app", target: ["(public-modules)"] },
];

/** Every file under `dir`, as paths relative to it. */
function files(dir) {
  return readdirSync(dir, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile())
    .map((entry) => relative(dir, join(entry.parentPath, entry.name)));
}

function isDir(path) {
  return existsSync(path) && statSync(path).isDirectory();
}

/** The ids TEMPA_MODULES names: null for every module (unset or `all`), [] for none. */
export function selectedModules(value) {
  if (value === undefined || value.trim() === "all") return null;
  return value.split(/[\s,]+/).filter(Boolean);
}

/**
 * The modules' web folders, by id: `app` is `<repo>/modules/<id>/web/app`, or `<dir>/<id>/web/app` or
 * `<dir>/<id>/app` of each folder in `extra`; `publicApp` the same with `public-app`. A module found has at least
 * one of them. `only` (null: all) picks ids; an id it names that is in none of the folders throws.
 * @returns {{ id: string, app?: string, publicApp?: string }[]}
 */
export function findModules(repo, extra = [], only = null) {
  const found = [];
  const present = new Set();
  for (const root of [join(repo, "modules"), ...extra]) {
    if (!root || !isDir(root)) continue;
    for (const id of readdirSync(root).sort()) {
      if (!MODULE_ID.test(id) || !isDir(join(root, id))) continue;
      present.add(id);
      if (only && !only.includes(id)) continue;
      const module = { id };
      for (const { key, folder } of KINDS) {
        const dir = [join(root, id, "web", folder), join(root, id, folder)].find(isDir);
        if (dir) module[key] = dir;
      }
      if (KINDS.some(({ key }) => module[key])) found.push(module);
    }
  }
  const missing = (only ?? []).filter((id) => !present.has(id));
  if (missing.length)
    throw new Error(`TEMPA_MODULES names modules that are not there: ${missing.join(", ")}`);
  return found;
}

/**
 * Lays the modules' pages over the console: empties `<web>/src/app/(app)/(modules)` and
 * `<web>/src/app/(public-modules)`, then copies each module's `app/` into the first and its `public-app/` into the
 * second. Throws on a path the core has (signed in or public) or that two modules bring. Returns what it copied,
 * per module (public pages as `public-app/<path>`).
 * @param {string} web
 * @param {{ id: string, app?: string, publicApp?: string }[]} modules
 * @returns {Record<string, string[]>}
 */
export function overlayModules(web, modules) {
  const app = join(web, "src", "app");
  const core = join(app, "(app)");
  // Generated, never committed (.gitignore).
  for (const { target } of KINDS) rmSync(join(app, ...target), { recursive: true, force: true });
  // Both folders serve their files at the same URLs: a path is one module's, in either of them.
  const owner = new Map();
  const copied = {};
  for (const module of modules) {
    for (const { key, folder } of KINDS) {
      if (!module[key]) continue;
      for (const file of files(module[key])) {
        if (existsSync(join(core, file)) || existsSync(join(app, file)))
          throw new Error(`module ${module.id}: ${file} is a core page`);
        if (owner.has(file))
          throw new Error(`modules ${owner.get(file)} and ${module.id} both bring ${file}`);
        owner.set(file, module.id);
        (copied[module.id] ??= []).push(key === "app" ? file : join(folder, file));
      }
    }
  }
  for (const { key, target } of KINDS) {
    const sources = modules.map((module) => module[key]).filter(Boolean);
    if (sources.length) mkdirSync(join(app, ...target), { recursive: true });
    for (const source of sources) cpSync(source, join(app, ...target), { recursive: true });
  }
  return copied;
}

/**
 * The URL paths of the public pages in what `overlayModules` copied (`public-app/<path>/page.tsx`), sorted. Route
 * groups (`(name)`) are no part of a URL, and a private folder (`_name`) holds no pages.
 * @param {Record<string, string[]>} copied
 * @returns {string[]}
 */
export function publicPagePaths(copied) {
  const paths = new Set();
  for (const file of Object.values(copied).flat()) {
    const parts = file.split(/[\\/]/);
    if (parts[0] !== "public-app" || !/^page\.(tsx|ts|jsx|js|mdx)$/.test(parts[parts.length - 1])) continue;
    const folders = parts.slice(1, -1);
    if (folders.some((folder) => folder.startsWith("_"))) continue;
    paths.add(`/${folders.filter((folder) => !/^\(.*\)$/.test(folder)).join("/")}`);
  }
  return [...paths].sort();
}

/**
 * Writes `<web>/src/generated/module-pages.ts` (generated, never committed): `MODULE_PUBLIC_PAGES`, the public
 * pages' paths, empty without modules.
 * @param {string} web
 * @param {string[]} paths
 */
export function writeModulePages(web, paths) {
  const dir = join(web, "src", "generated");
  mkdirSync(dir, { recursive: true });
  const list = paths.map((path) => `  ${JSON.stringify(path)},\n`).join("");
  writeFileSync(
    join(dir, "module-pages.ts"),
    "// Generated by web/scripts/modules.mjs: the public pages the modules bring (docs/modules.md). Do not edit.\n" +
      `export const MODULE_PUBLIC_PAGES: readonly string[] = [${list ? `\n${list}` : ""}];\n`,
  );
}

/**
 * The ids of the modules that brought a slot file, `app/_slots/<id>.tsx` (or `.ts`), in what `overlayModules`
 * copied, sorted. The file is named after its module, so two modules never bring the same one; a slot file named
 * otherwise throws.
 * @param {Record<string, string[]>} copied
 * @returns {string[]}
 */
export function slotModules(copied) {
  const ids = [];
  for (const [id, files] of Object.entries(copied)) {
    for (const file of files) {
      const parts = file.split(/[\\/]/);
      if (parts[0] !== "_slots") continue;
      if (parts.length !== 2 || !/^.+\.tsx?$/.test(parts[1]) || parts[1].replace(/\.tsx?$/, "") !== id)
        throw new Error(`module ${id}: ${file} is not its slot file, _slots/${id}.tsx`);
      ids.push(id);
    }
  }
  return [...new Set(ids)].sort();
}

/**
 * Writes `<web>/src/generated/module-slots.ts` (generated, never committed): `MODULE_SLOTS`, the `slots` each
 * module's slot file exports, in the order of the ids; empty without modules.
 * @param {string} web
 * @param {string[]} ids
 */
export function writeModuleSlots(web, ids) {
  const dir = join(web, "src", "generated");
  mkdirSync(dir, { recursive: true });
  const imports = ids
    .map((id, i) => `import { slots as module${i} } from "@/app/(app)/(modules)/_slots/${id}";\n`)
    .join("");
  writeFileSync(
    join(dir, "module-slots.ts"),
    "// Generated by web/scripts/modules.mjs: the slots the modules fill (docs/modules.md). Do not edit.\n" +
      'import type { ModuleSlots } from "@/lib/module-slots";\n' +
      imports +
      `export const MODULE_SLOTS: readonly ModuleSlots[] = [${ids.map((_, i) => `module${i}`).join(", ")}];\n`,
  );
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  const web = fileURLToPath(new URL("..", import.meta.url));
  const extra = (process.env.TEMPA_WEB_MODULES ?? "").split(delimiter).filter(Boolean);
  const only = selectedModules(process.env.TEMPA_MODULES);
  const copied = overlayModules(web, findModules(join(web, ".."), extra, only));
  writeModulePages(web, publicPagePaths(copied));
  writeModuleSlots(web, slotModules(copied));
  const ids = Object.keys(copied);
  process.stdout.write(`tempa-web modules: ${ids.length ? ids.join(", ") : "none (Community console)"}\n`);
}
