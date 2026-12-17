package baseline_guardrails_test

# Rego unit tests for the baseline_guardrails bundle of the tempa-baseline pack. The input is what the policy
# engine's parser produces for one command; api/tests/test_library_policies.py runs real command lines
# through the engine.

import data.baseline_guardrails

command(executable, subcommand, arguments, flags, options) := {"parsed": {
	"executable": executable,
	"subcommand": subcommand,
	"arguments": arguments,
	"flags": flags,
	"options": options,
	"repeated_options": {},
	"redirects": [],
}}

actions(decisions) := {d.action | some d in decisions}

test_sudo_is_denied if {
	decisions := baseline_guardrails.decisions with input as command("sudo", null, ["ls"], [], {})
	actions(decisions) == {"deny"}
}

test_sudo_by_path_is_denied if {
	decisions := baseline_guardrails.decisions with input as command("/usr/bin/sudo", null, ["ls"], [], {})
	actions(decisions) == {"deny"}
}

test_rm_rf_outside_the_workspace_is_denied if {
	decisions := baseline_guardrails.decisions with input as command("rm", null, [], [], {"-rf": "/"})
	"deny" in actions(decisions)
}

test_rm_rf_of_a_folder_is_asked if {
	decisions := baseline_guardrails.decisions with input as command("rm", null, [], [], {"-rf": "build"})
	actions(decisions) == {"ask"}
}

test_env_file_is_denied if {
	decisions := baseline_guardrails.decisions with input as command("cat", null, [".env"], [], {})
	"deny" in actions(decisions)
}

test_env_example_is_allowed if {
	decisions := baseline_guardrails.decisions with input as command("cat", null, [".env.example"], [], {})
	actions(decisions) == {"allow"}
}

test_ssh_key_is_denied if {
	decisions := baseline_guardrails.decisions with input as command("cp", null, ["~/.ssh/id_ed25519", "k"], [], {})
	"deny" in actions(decisions)
}

test_environment_dump_is_denied if {
	decisions := baseline_guardrails.decisions with input as command("printenv", null, [], [], {})
	actions(decisions) == {"deny"}
}

test_set_with_shell_options_is_not_a_dump if {
	decisions := baseline_guardrails.decisions with input as command("set", null, [], [], {"-euo": "pipefail"})
	actions(decisions) == set()
}

test_git_status_is_allowed if {
	decisions := baseline_guardrails.decisions with input as command("git", "status", [], [], {})
	actions(decisions) == {"allow"}
}

test_git_force_push_is_denied if {
	decisions := baseline_guardrails.decisions with input as command("git", "push", ["main"], [], {"--force": "origin"})
	"deny" in actions(decisions)
}

test_git_push_to_main_is_asked if {
	decisions := baseline_guardrails.decisions with input as command("git", "push", ["origin", "main"], [], {})
	actions(decisions) == {"ask"}
}

test_git_push_of_a_branch_is_allowed if {
	decisions := baseline_guardrails.decisions with input as command("git", "push", ["feature"], [], {"-u": "origin"})
	actions(decisions) == {"allow"}
}

test_git_config_override_is_asked if {
	decisions := baseline_guardrails.decisions with input as command("git", "fetch", [], [], {"-c": "core.sshCommand=x"})
	"ask" in actions(decisions)
}

test_git_switch_create_is_allowed if {
	decisions := baseline_guardrails.decisions with input as command("git", "switch", [], [], {"-c": "feature"})
	actions(decisions) == {"allow"}
}

test_git_reset_hard_is_asked if {
	decisions := baseline_guardrails.decisions with input as command("git", "reset", [], ["--hard"], {})
	actions(decisions) == {"ask"}
}

test_kubectl_get_is_allowed if {
	decisions := baseline_guardrails.decisions with input as command("kubectl", "get", ["pods"], [], {})
	actions(decisions) == {"allow"}
}

test_kubectl_secret_values_are_denied if {
	decisions := baseline_guardrails.decisions with input as command("kubectl", "get", ["secret", "db"], [], {"-o": "yaml"})
	"deny" in actions(decisions)
}

test_kubectl_apply_is_asked if {
	decisions := baseline_guardrails.decisions with input as command("kubectl", "apply", [], [], {"-f": "k8s"})
	actions(decisions) == {"ask"}
}

test_kubectl_delete_is_denied if {
	decisions := baseline_guardrails.decisions with input as command("kubectl", "delete", ["pod", "web"], [], {})
	"deny" in actions(decisions)
}

test_aws_reads_are_allowed if {
	decisions := baseline_guardrails.decisions with input as command("aws", "ec2", ["describe-instances"], [], {})
	actions(decisions) == {"allow"}
}

test_aws_secret_value_is_denied if {
	decisions := baseline_guardrails.decisions with input as command("aws", "secretsmanager", ["get-secret-value"], [], {"--secret-id": "db"})
	"deny" in actions(decisions)
}

test_shell_from_a_pipe_is_denied if {
	decisions := baseline_guardrails.decisions with input as command("sh", null, [], [], {})
	actions(decisions) == {"deny"}
}

test_inline_shell_code_is_asked if {
	decisions := baseline_guardrails.decisions with input as command("bash", null, [], [], {"-c": "'echo hi'"})
	actions(decisions) == {"ask"}
}

test_publishing_is_asked if {
	decisions := baseline_guardrails.decisions with input as command("npm", "publish", [], [], {})
	actions(decisions) == {"ask"}
}

test_paths_outside_the_workspace_are_asked if {
	decisions := baseline_guardrails.decisions with input as command("ls", null, ["../other"], [], {})
	actions(decisions) == {"ask"}
}

test_redirect_outside_the_workspace_is_asked if {
	inp := object.union(command("echo", null, ["x"], [], {}), {"parsed": {"redirects": [{"op": ">", "path": "/etc/hosts"}]}})
	decisions := baseline_guardrails.decisions with input as inp
	"ask" in actions(decisions)
}
