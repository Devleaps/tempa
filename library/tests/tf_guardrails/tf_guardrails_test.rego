package tf_guardrails_test

# Rego unit tests for the tf_guardrails bundle of the terraform pack. The input is what the policy engine's
# parser produces for one command; api/tests/test_library_policies.py runs real command lines through the
# engine.

import data.tf_guardrails

command(executable, subcommand, arguments, flags, options, original) := {"parsed": {
	"executable": executable,
	"subcommand": subcommand,
	"arguments": arguments,
	"flags": flags,
	"options": options,
	"repeated_options": {},
	"redirects": [],
	"original": original,
}}

actions(decisions) := {d.action | some d in decisions}

test_plan_is_allowed if {
	decisions := tf_guardrails.decisions with input as command("terraform", "plan", [], [], {"-out": "tfplan"}, "terraform plan -out tfplan")
	actions(decisions) == {"allow"}
}

test_apply_is_asked if {
	decisions := tf_guardrails.decisions with input as command("terraform", "apply", ["tfplan"], [], {}, "terraform apply tfplan")
	actions(decisions) == {"ask"}
}

test_destroy_is_asked if {
	decisions := tf_guardrails.decisions with input as command("terraform", "destroy", [], [], {}, "terraform destroy")
	actions(decisions) == {"ask"}
}

test_auto_approve_is_denied if {
	decisions := tf_guardrails.decisions with input as command("terraform", "apply", [], ["-auto-approve"], {}, "terraform apply -auto-approve")
	"deny" in actions(decisions)
}

test_auto_approve_through_the_environment_is_denied if {
	decisions := tf_guardrails.decisions with input as command("terraform", "apply", [], [], {}, "TF_CLI_ARGS_apply=-auto-approve terraform apply")
	"deny" in actions(decisions)
}

test_opentofu_counts_too if {
	decisions := tf_guardrails.decisions with input as command("tofu", null, ["apply"], ["-auto-approve"], {}, "tofu apply -auto-approve")
	"deny" in actions(decisions)
}

test_terragrunt_run_all_apply_is_asked if {
	decisions := tf_guardrails.decisions with input as command("terragrunt", "run-all", ["apply"], [], {}, "terragrunt run-all apply")
	actions(decisions) == {"ask"}
}

test_terragrunt_non_interactive_apply_is_denied if {
	decisions := tf_guardrails.decisions with input as command("terragrunt", "run-all", ["apply"], ["--non-interactive"], {}, "terragrunt run-all apply --non-interactive")
	"deny" in actions(decisions)
}

test_state_rm_is_asked if {
	decisions := tf_guardrails.decisions with input as command("terraform", "state", ["rm", "aws_s3_bucket.logs"], [], {}, "terraform state rm aws_s3_bucket.logs")
	actions(decisions) == {"ask"}
}

test_state_list_is_allowed if {
	decisions := tf_guardrails.decisions with input as command("terraform", "state", ["list"], [], {}, "terraform state list")
	actions(decisions) == {"allow"}
}

test_output_json_is_asked if {
	decisions := tf_guardrails.decisions with input as command("terraform", "output", [], ["-json"], {}, "terraform output -json")
	actions(decisions) == {"ask"}
}

test_exported_cli_args_are_denied if {
	decisions := tf_guardrails.decisions with input as command("export", null, ["TF_CLI_ARGS_apply=-input=false"], [], {}, "export TF_CLI_ARGS_apply=-input=false")
	actions(decisions) == {"deny"}
}
