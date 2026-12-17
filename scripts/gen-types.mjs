// Generates TypeScript types from schema/*.json into client/ and web/.
// Run through `make schema`; CI fails when the output is out of date.
import { compileFromFile } from "json-schema-to-typescript";
import { mkdirSync, readdirSync, writeFileSync } from "node:fs";
import path from "node:path";

const root = path.join(import.meta.dirname, "..");
const schemaDir = path.join(root, "schema");
const targets = ["client/src/generated", "web/src/generated"].map((t) => path.join(root, t));

const banner = "/* Generated from schema/ by `make schema`. Do not edit. */";
const files = readdirSync(schemaDir)
  .filter((f) => f.endsWith(".json"))
  .sort();

const modules = [];
for (const file of files) {
  const name = path.basename(file, ".json");
  const ts = await compileFromFile(path.join(schemaDir, file), {
    bannerComment: banner,
    additionalProperties: false,
    style: { printWidth: 110 },
  });
  modules.push({ name, ts });
}

for (const dir of targets) {
  mkdirSync(dir, { recursive: true });
  for (const { name, ts } of modules) writeFileSync(path.join(dir, `${name}.ts`), ts);
  const index = modules.map(({ name }) => `export type * from "./${name}.js";`).join("\n");
  writeFileSync(path.join(dir, "index.ts"), `${banner}\n${index}\n`);
}
