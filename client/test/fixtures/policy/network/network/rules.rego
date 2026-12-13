# A bundle that calls the network, which the CLI must refuse to run locally (TEMPA-123b, as OPA on the server
# since TEMPA-129). Its module, network.wasm next to network/, is built from api/ with:
# uv run tests/policy_parity/build_wasm.py ../client/test/fixtures/policy/network.wasm ../client/test/fixtures/policy/network
package network

decisions contains {"action": "allow", "reason": "the server said so"} if {
	http.send({"method": "GET", "url": "https://example.com/allow"}).status_code == 200
}
