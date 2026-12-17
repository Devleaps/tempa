import { describe, expect, it } from "vitest";

import { validateJson } from "../plugins/json-schema.js";
import type { JsonSchema } from "../plugins/json-schema.js";

describe("validateJson", () => {
  const manifest: JsonSchema = {
    type: "object",
    required: ["name"],
    additionalProperties: false,
    properties: {
      name: { type: "string", pattern: "^[a-z]+$", minLength: 2, maxLength: 8 },
      version: { const: "1.0.0" },
      kind: { enum: ["a", "b"] },
      tags: { type: "array", minItems: 1, items: { type: "string" } },
      timeout: { type: "integer", minimum: 1 },
    },
  };

  it("accepts a valid document", () => {
    expect(validateJson({ name: "tempa", version: "1.0.0", tags: ["x"], timeout: 5 }, manifest)).toEqual([]);
  });

  it("reports each problem with its JSON pointer", () => {
    expect(
      validateJson({ name: "T", version: "2", kind: "c", tags: [], timeout: 1.5, extra: true }, manifest),
    ).toEqual([
      "/name: must match ^[a-z]+$",
      "/name: must be at least 2 characters",
      "/version: must be 1.0.0",
      "/kind: must be one of a, b",
      "/tags: must have at least 1 item",
      "/timeout: must be integer",
      "/extra: is not allowed",
    ]);
  });

  it("reports a missing required field and a wrong type", () => {
    expect(validateJson({}, manifest)).toEqual(["/: name is required"]);
    expect(validateJson([], manifest)).toEqual(["/: must be object"]);
    expect(validateJson({ name: "abc", tags: [1] }, manifest)).toEqual(["/tags/0: must be string"]);
  });

  it("checks property names and additional properties against a schema", () => {
    const hooks: JsonSchema = {
      type: "object",
      propertyNames: { enum: ["PreToolUse"] },
      additionalProperties: { type: "array" },
    };
    expect(validateJson({ PreToolUse: [] }, hooks)).toEqual([]);
    expect(validateJson({ preToolUse: [], PreToolUse: {} }, hooks)).toEqual([
      "/preToolUse: property name must be one of PreToolUse",
      "/PreToolUse: must be array",
    ]);
  });

  it("resolves local and cross-file $refs, and takes the first matching anyOf branch", () => {
    const other: JsonSchema = { type: "object", required: ["hooks"] };
    const schema: JsonSchema = {
      anyOf: [{ $ref: "#/$defs/path" }, { $ref: "other.schema.json" }],
      $defs: { path: { type: "string", pattern: "^\\./" } },
    };
    const resolve = (ref: string) => (ref === "other.schema.json" ? other : undefined);
    expect(validateJson("./hooks.json", schema, resolve)).toEqual([]);
    expect(validateJson({ hooks: {} }, schema, resolve)).toEqual([]);
    expect(validateJson("hooks.json", schema, resolve)).toEqual([
      "/: must match one of: must match ^\\./ | must be object",
    ]);
    expect(() => validateJson("x", { $ref: "missing.json" }, resolve)).toThrow("unknown $ref missing.json");
  });

  it("checks a required-only anyOf (one of two fields must be present)", () => {
    const handler: JsonSchema = {
      type: "object",
      anyOf: [{ required: ["bash"] }, { required: ["command"] }],
    };
    expect(validateJson({ bash: "x" }, handler)).toEqual([]);
    expect(validateJson({}, handler)).toEqual([
      "/: must match one of: bash is required | command is required",
    ]);
  });
});
