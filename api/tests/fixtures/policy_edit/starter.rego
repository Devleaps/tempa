package deploys

import rego.v1

# Rules on shell commands. input.parsed is one command of the line (every part of &&, ;, | and $( ) is
# checked on its own): executable, subcommand, arguments, flags and options.
# A decision is {"action": "allow" | "ask" | "deny", "reason": "..."}; the strictest one wins.
# Test the bundle in the Policies tab: unit tests in deploys_test.rego, sample events in samples.yaml.
# Each rule's METADATA says what it checks; the evidence report's appendix lists it (docs/policies.md).

# METADATA
# title: example-tool delete
# description: example-tool delete removes data, so a person confirms it first.
# custom:
#   decision: ask
decisions contains decision if {
	input.parsed.executable == "example-tool"
	input.parsed.subcommand == "delete"
	decision := {"action": "ask", "reason": "example-tool delete removes data: confirm it first"}
}
