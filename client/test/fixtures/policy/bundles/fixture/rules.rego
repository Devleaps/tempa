# A tiny bundle for the CLI's local evaluation tests (TEMPA-123b). Its module, fixture.wasm next to bundles/, is
# built from api/ with: uv run tests/policy_parity/build_wasm.py ../client/test/fixtures/policy/fixture.wasm ../client/test/fixtures/policy/bundles
package fixture

decisions contains {"action": "deny", "reason": "rm is not allowed; use trash"} if input.parsed.executable == "rm"

decisions contains {"action": "allow", "reason": "listing is fine"} if input.parsed.executable == "ls"

decisions contains {"action": "ask", "reason": "pushing needs a look"} if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "push"
}

decisions contains {"action": "allow", "reason": "uv add is checked on PyPI"} if {
	input.parsed.executable == "uv"
	input.parsed.subcommand == "add"
}

guidances contains {"content": "Prefer pnpm over npm."} if input.parsed.executable == "npm"
