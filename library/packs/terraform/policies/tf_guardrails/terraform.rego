package tf_guardrails

# Terraform, OpenTofu and Terragrunt from an agent session: formatting, validating and planning are allowed;
# apply, destroy and state surgery are asked about; -auto-approve is denied. Applying belongs in the
# reviewed pipeline, and the guardrails only see commands an agent runs, never CI's own. Self-contained.

exe := name if {
	parts := split(input.parsed.executable, "/")
	name := parts[count(parts) - 1]
}

tf_tools := {"terraform", "terragrunt", "tofu"}

tf if exe in tf_tools

positionals := array.concat([input.parsed.subcommand], input.parsed.arguments) if input.parsed.subcommand != null

positionals := input.parsed.arguments if input.parsed.subcommand == null

switches contains name if some name in input.parsed.flags

switches contains name if some name, _ in input.parsed.options

# The Terraform command: the first positional word. Terragrunt also runs one across modules
# (terragrunt run-all apply, terragrunt run --all apply), where it comes later or as an option's value.
verbs contains positionals[0] if {
	tf
	count(positionals) > 0
}

verbs contains word if {
	exe == "terragrunt"
	some word in positionals
}

verbs contains word if {
	exe == "terragrunt"
	some _, word in input.parsed.options
}

# State and module subcommands: terraform state rm, terraform workspace delete
sub_verb := positionals[1] if {
	tf
	count(positionals) > 1
}

help_request if {
	tf
	some name in {"--help", "-help", "-h"}
	name in switches
}

# --- -auto-approve: never from an agent ---------------------------------------------------------------------

# Also through TF_CLI_ARGS=-auto-approve or a Terragrunt option, so the whole command line counts
auto_approve if {
	tf
	contains(input.parsed.original, "auto-approve")
}

auto_approve if {
	exe == "terragrunt"
	some name in switches
	name in {"--non-interactive", "--terragrunt-non-interactive"}
	some verb in verbs
	verb in {"apply", "destroy"}
}

decisions contains decision if {
	auto_approve
	decision := {
		"action": "deny",
		"reason": "-auto-approve applies a plan nobody reviewed. Apply through the infrastructure pipeline, or run terraform apply without it and confirm the plan.",
	}
}

decisions contains decision if {
	exe == "export"
	some argument in input.parsed.arguments
	startswith(argument, "TF_CLI_ARGS")
	decision := {
		"action": "deny",
		"reason": "TF_CLI_ARGS adds options to every terraform command (such as -auto-approve). Pass options on the command itself.",
	}
}

# --- apply and destroy --------------------------------------------------------------------------------------

decisions contains decision if {
	tf
	some verb in verbs
	verb in {"apply", "destroy"}
	decision := {
		"action": "ask",
		"reason": "This changes real infrastructure. Where a pipeline applies, merge the change and let it apply; otherwise read the plan resource by resource and confirm.",
	}
}

# --- state and other changes --------------------------------------------------------------------------------

state_changes := {"mv", "push", "replace-provider", "rm"}

state_change if {
	"state" in verbs
	sub_verb in state_changes
}

state_change if {
	some verb in verbs
	verb in {"force-unlock", "import", "taint", "untaint"}
}

state_change if {
	"workspace" in verbs
	sub_verb == "delete"
}

decisions contains decision if {
	state_change
	decision := {
		"action": "ask",
		"reason": "This changes Terraform state directly, which no plan shows and is hard to undo. Prefer moved, import and removed blocks in code; confirm if this is intended.",
	}
}

# state pull, show -json, output -json/-raw and console print values, sensitive ones included
reveals_state if {
	"state" in verbs
	sub_verb == "pull"
}

reveals_state if {
	some verb in verbs
	verb in {"output", "show"}
	some name in switches
	name in {"-json", "-raw"}
}

reveals_state if "console" in verbs

decisions contains decision if {
	reveals_state
	decision := {
		"action": "ask",
		"reason": "This prints state values, secrets included, into the agent's context. Confirm it, or read only the outputs you need.",
	}
}

# terraform test creates real resources unless every run block uses command = plan
decisions contains decision if {
	"test" in verbs
	decision := {
		"action": "ask",
		"reason": "terraform test creates and destroys real resources unless its runs only plan. Confirm it.",
	}
}

# --- read-only and local work -------------------------------------------------------------------------------

tf_reads := {"fmt", "get", "graph", "init", "plan", "providers", "validate", "version"}

decisions contains {"action": "allow"} if {
	tf
	positionals[0] in tf_reads
	not auto_approve
}

decisions contains {"action": "allow"} if {
	tf
	positionals[0] in {"output", "show"}
	not reveals_state
}

decisions contains {"action": "allow"} if {
	tf
	positionals[0] in {"state", "workspace"}
	sub_verb in {"list", "select", "show"}
}

decisions contains {"action": "allow"} if help_request

# tflint and the formatters only read the code
decisions contains {"action": "allow"} if exe in {"terraform-docs", "tflint"}
