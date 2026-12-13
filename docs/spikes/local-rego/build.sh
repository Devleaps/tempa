#!/bin/sh
# TEMPA-122 spike: compile the Rego bundles shipped in api/policy/bundles to one WebAssembly module.
# Run from this directory: ./build.sh
# Output (gitignored): build/bundles/ (patched copy), build/bundle.tar.gz, build/policy.wasm
set -eu

SRC=../../../api/policy/bundles
OUT=build

rm -rf "$OUT/bundles"
mkdir -p "$OUT"
cp -R "$SRC" "$OUT/bundles"

# The two changes OPA needs (regopy accepts the originals):
# 1. `every key, value` declares `key` and never uses it: a compile error in Rego v1 (OPA 1.x).
sed -i.orig 's/every key, value in input.parsed.options/every _, value in input.parsed.options/' \
  "$OUT/bundles/universal/file_operations.rego"
# 2. vale.rego calls helpers.is_safe_path without importing data.helpers. regopy resolves it through
#    another file of the same package; OPA scopes imports per file.
sed -i.orig 's/^import rego.v1$/import rego.v1\
\
import data.helpers/' "$OUT/bundles/universal/vale.rego"
find "$OUT/bundles" -name '*.orig' -delete

opa check "$OUT/bundles"

# One module, one entrypoint per rule set a package defines (the same set regopy compiles).
opa build -t wasm \
  -e universal/decisions -e universal/guidances -e universal/guidance_activations \
  -e python_uv/decisions -e python_uv/guidance_activations \
  -e python_pip/decisions \
  -e demo_bundles/decisions \
  "$OUT/bundles" -o "$OUT/bundle.tar.gz"

tar -xzf "$OUT/bundle.tar.gz" -C "$OUT" /policy.wasm 2>/dev/null || tar -xzf "$OUT/bundle.tar.gz" -C "$OUT" policy.wasm
ls -l "$OUT/policy.wasm"
gzip -9 -c "$OUT/policy.wasm" | wc -c | sed 's/^ */gzip -9 bytes: /'
