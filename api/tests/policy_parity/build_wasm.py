"""Builds `api/policy/bundles` to the WebAssembly module the CLI's parity test evaluates (TEMPA-123b), the
same way tempa-api builds a config version's bundles (`tempa_config.wasm.build`). From `api/`, with `opa` on
the PATH:

    uv run tests/policy_parity/build_wasm.py ../client/test/.parity/policy.wasm

The CLI's test (`client/test/policy-parity.test.ts`) reads the module from `TEMPA_PARITY_WASM` and runs every
corpus case through the TypeScript parser and the module: local must equal the server. A second argument
builds another bundles directory instead (the CLI's test fixtures, `client/test/fixtures/policy/`).
"""

import sys
from pathlib import Path

from policy.evaluation.rego import DEFAULT_POLICY_DIR
from tempa_config.wasm import build


def main(out: str, source: Path = DEFAULT_POLICY_DIR) -> None:
    modules = {
        str(path.relative_to(source)): path.read_text()
        for path in sorted(source.rglob("*.rego"))
        if not path.name.endswith("_test.rego")
    }
    module = build(modules)
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(module.wasm)
    print(f"{target}: {len(module.wasm)} bytes, sha256 {module.sha256}, ABI {module.abi}, OPA {module.opa}")
    print(f"entrypoints: {', '.join(module.entrypoints)}")


if __name__ == "__main__":
    main(sys.argv[1], *(Path(a) for a in sys.argv[2:3]))
