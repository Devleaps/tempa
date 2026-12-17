package deploys_test

import rego.v1

import data.deploys

command(executable, subcommand) := {"parsed": {
	"executable": executable,
	"subcommand": subcommand,
	"arguments": [],
	"flags": [],
	"options": {},
}}

test_example_delete_asks if {
	decisions := deploys.decisions with input as command("example-tool", "delete")
	{d.action | some d in decisions} == {"ask"}
}

test_other_commands_have_no_opinion if {
	count(deploys.decisions) == 0 with input as command("ls", null)
}
