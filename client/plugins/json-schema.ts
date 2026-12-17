// A small JSON Schema validator for the plugin manifests (TEMPA-140): the keywords plugins/schema/*.json use,
// and nothing else, so the build needs no schema library. Annotations (title, description, x-*) are ignored.
// Supported: type, const, enum, pattern, minLength, maxLength, minimum, required, properties,
// additionalProperties, propertyNames, items, minItems, anyOf, $ref (#/$defs/<name> or another schema file).

export type JsonSchema = { [keyword: string]: unknown };
/** Looks up another schema file by its $ref (for example `codex-hooks.schema.json`). */
export type SchemaResolver = (ref: string) => JsonSchema | undefined;

interface Scope {
  root: JsonSchema;
  resolve: SchemaResolver;
}

/** Every problem in `value`, as `<JSON pointer>: <message>`; empty when it is valid. */
export function validateJson(value: unknown, schema: JsonSchema, resolve: SchemaResolver = () => undefined) {
  return check(value, schema, "", { root: schema, resolve });
}

function check(value: unknown, schema: JsonSchema, path: string, scope: Scope): string[] {
  if (typeof schema.$ref === "string") {
    const target = deref(schema.$ref, scope);
    return check(value, target.schema, path, target.scope);
  }
  const at = (message: string) => `${path || "/"}: ${message}`;
  if (schema.type !== undefined && !hasType(value, schema.type)) {
    return [at(`must be ${[schema.type].flat().join(" or ")}`)];
  }
  const errors: string[] = [];
  if ("const" in schema && JSON.stringify(value) !== JSON.stringify(schema.const)) {
    errors.push(at(`must be ${show(schema.const)}`));
  }
  if (Array.isArray(schema.enum) && !schema.enum.some((v) => JSON.stringify(v) === JSON.stringify(value))) {
    errors.push(at(`must be one of ${schema.enum.map(show).join(", ")}`));
  }
  if (typeof value === "string") errors.push(...checkString(value, schema).map(at));
  if (typeof value === "number" && typeof schema.minimum === "number" && value < schema.minimum) {
    errors.push(at(`must be at least ${schema.minimum}`));
  }
  if (Array.isArray(value)) errors.push(...checkArray(value, schema, path, scope));
  if (isObject(value)) errors.push(...checkObject(value, schema, path, scope));
  if (Array.isArray(schema.anyOf))
    errors.push(...checkAnyOf(value, schema.anyOf as JsonSchema[], path, scope));
  return errors;
}

function deref(ref: string, scope: Scope): { schema: JsonSchema; scope: Scope } {
  const local = /^#\/\$defs\/(.+)$/.exec(ref);
  const defs = scope.root.$defs as Record<string, JsonSchema> | undefined;
  if (local?.[1] && defs?.[local[1]]) return { schema: defs[local[1]] as JsonSchema, scope };
  const other = local ? undefined : scope.resolve(ref);
  if (!other) throw new Error(`unknown $ref ${ref}`);
  return { schema: other, scope: { root: other, resolve: scope.resolve } };
}

function checkString(value: string, schema: JsonSchema): string[] {
  const errors: string[] = [];
  if (typeof schema.pattern === "string" && !new RegExp(schema.pattern).test(value)) {
    errors.push(`must match ${schema.pattern}`);
  }
  if (typeof schema.minLength === "number" && value.length < schema.minLength) {
    errors.push(`must be at least ${schema.minLength} characters`);
  }
  if (typeof schema.maxLength === "number" && value.length > schema.maxLength) {
    errors.push(`must be at most ${schema.maxLength} characters`);
  }
  return errors;
}

function checkArray(value: unknown[], schema: JsonSchema, path: string, scope: Scope): string[] {
  const errors: string[] = [];
  if (typeof schema.minItems === "number" && value.length < schema.minItems) {
    errors.push(
      `${path || "/"}: must have at least ${schema.minItems} item${schema.minItems === 1 ? "" : "s"}`,
    );
  }
  if (isObject(schema.items)) {
    value.forEach((item, i) =>
      errors.push(...check(item, schema.items as JsonSchema, `${path}/${i}`, scope)),
    );
  }
  return errors;
}

function checkObject(
  value: Record<string, unknown>,
  schema: JsonSchema,
  path: string,
  scope: Scope,
): string[] {
  const errors: string[] = [];
  for (const name of (schema.required as string[] | undefined) ?? []) {
    if (!(name in value)) errors.push(`${path || "/"}: ${name} is required`);
  }
  const properties = (schema.properties ?? {}) as Record<string, JsonSchema>;
  for (const [key, child] of Object.entries(value)) {
    const childPath = `${path}/${key}`;
    if (isObject(schema.propertyNames)) {
      const bad = check(key, schema.propertyNames, childPath, scope);
      errors.push(...bad.map((e) => e.replace(`${childPath}: `, `${childPath}: property name `)));
    }
    if (properties[key]) errors.push(...check(child, properties[key], childPath, scope));
    else if (schema.additionalProperties === false) errors.push(`${childPath}: is not allowed`);
    else if (isObject(schema.additionalProperties)) {
      errors.push(...check(child, schema.additionalProperties, childPath, scope));
    }
  }
  return errors;
}

function checkAnyOf(value: unknown, branches: JsonSchema[], path: string, scope: Scope): string[] {
  const reasons: string[] = [];
  for (const branch of branches) {
    const errors = check(value, branch, path, scope);
    if (errors.length === 0) return [];
    reasons.push((errors[0] as string).replace(/^[^:]*: /, ""));
  }
  return [`${path || "/"}: must match one of: ${reasons.join(" | ")}`];
}

function hasType(value: unknown, type: unknown): boolean {
  return [type].flat().some((t) => {
    if (t === "object") return isObject(value);
    if (t === "array") return Array.isArray(value);
    if (t === "integer") return Number.isInteger(value);
    if (t === "null") return value === null;
    return typeof value === t;
  });
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function show(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value);
}
