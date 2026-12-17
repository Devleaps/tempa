package baseline_guardrails

# Cloud and cluster CLIs: reading is allowed, changing resources is asked about (prefer infrastructure as
# code), deleting them is denied. Secret reads and printed tokens are denied in secrets.rego. Terraform has its
# own pack.

cloud_clis := {"aws", "az", "gcloud", "gsutil", "helm", "kubectl"}

kubectl_reads := {
	"api-resources", "api-versions", "cluster-info", "describe", "diff", "events", "explain", "get", "logs",
	"top", "version",
}

kubectl_sub_reads := {
	"auth": {"can-i", "whoami"},
	"config": {"current-context", "get-clusters", "get-contexts", "view"},
	"rollout": {"history", "status"},
}

helm_reads := {"history", "lint", "list", "ls", "search", "show", "status", "template", "version"}

gcloud_az_reads := {"describe", "info", "list", "show", "version"}

gsutil_reads := {"du", "ls", "stat", "version"}

cloud_read if {
	exe == "kubectl"
	input.parsed.subcommand in kubectl_reads
}

cloud_read if {
	exe == "kubectl"
	input.parsed.arguments[0] in kubectl_sub_reads[input.parsed.subcommand]
}

cloud_read if {
	exe == "helm"
	positionals[0] in helm_reads
}

cloud_read if {
	exe == "helm"
	array.slice(positionals, 0, 2) == ["repo", "list"]
}

cloud_read if {
	exe == "aws"
	aws_read_verb(input.parsed.arguments[0])
}

cloud_read if {
	exe == "aws"
	input.parsed.subcommand == "s3"
	input.parsed.arguments[0] == "ls"
}

aws_read_verb(verb) if startswith(verb, "describe-")

aws_read_verb(verb) if startswith(verb, "list-")

aws_read_verb(verb) if startswith(verb, "get-")

cloud_read if {
	exe in {"az", "gcloud"}
	some word in positionals
	word in gcloud_az_reads
}

cloud_read if {
	exe == "gsutil"
	positionals[0] in gsutil_reads
}

cloud_delete if {
	exe == "kubectl"
	input.parsed.subcommand == "delete"
}

cloud_delete if {
	exe == "helm"
	positionals[0] in {"del", "delete", "uninstall", "un"}
}

cloud_delete if {
	exe == "aws"
	regex.match(`^(delete|terminate)-`, input.parsed.arguments[0])
}

cloud_delete if {
	exe == "aws"
	input.parsed.subcommand == "s3"
	input.parsed.arguments[0] in {"rb", "rm"}
}

cloud_delete if {
	exe in {"az", "gcloud"}
	some word in positionals
	word in {"delete", "purge"}
}

cloud_delete if {
	exe == "gsutil"
	positionals[0] in {"rb", "rm"}
}

decisions contains {"action": "allow"} if {
	exe in cloud_clis
	cloud_read
}

decisions contains {"action": "allow"} if {
	exe in cloud_clis
	help_request
}

decisions contains decision if {
	cloud_delete
	decision := {
		"action": "deny",
		"reason": "Deleting cloud or cluster resources is not done by an agent. Change the infrastructure code, or ask a person.",
	}
}

decisions contains decision if {
	exe in cloud_clis
	not cloud_read
	not help_request
	decision := {
		"action": "ask",
		"reason": "This changes cloud or cluster resources by hand. Prefer a change to the infrastructure code; confirm it if this is intended.",
	}
}

# --- gh -----------------------------------------------------------------------------------------------------

gh_read_resources := {"gist", "issue", "label", "pr", "release", "repo", "run", "secret", "variable", "workflow"}

gh_read_actions := {"checks", "diff", "list", "status", "view"}

decisions contains {"action": "allow"} if {
	exe == "gh"
	input.parsed.subcommand in gh_read_resources
	input.parsed.arguments[0] in gh_read_actions
}

decisions contains {"action": "allow"} if {
	exe == "gh"
	input.parsed.subcommand == "auth"
	input.parsed.arguments[0] == "status"
}

gh_api_methods contains upper(unquoted(method)) if {
	exe == "gh"
	input.parsed.subcommand == "api"
	some name in {"-X", "--method"}
	method := input.parsed.options[name]
}

# gh api is a GET unless it sends fields or names another method
gh_api_write if {
	some method in gh_api_methods
	method != "GET"
}

gh_api_write if {
	exe == "gh"
	input.parsed.subcommand == "api"
	some name in {"-f", "-F", "--field", "--raw-field", "--input"}
	name in switches
}

decisions contains {"action": "allow"} if {
	exe == "gh"
	input.parsed.subcommand == "api"
	not gh_api_write
}

gh_destructive if {
	exe == "gh"
	input.parsed.subcommand in {"release", "repo"}
	input.parsed.arguments[0] in {"archive", "delete", "rename"}
}

gh_destructive if {
	exe == "gh"
	input.parsed.subcommand in {"secret", "variable"}
	input.parsed.arguments[0] in {"delete", "remove", "set"}
}

gh_destructive if {
	exe == "gh"
	input.parsed.subcommand == "pr"
	input.parsed.arguments[0] == "merge"
}

decisions contains decision if {
	gh_api_write
	decision := {
		"action": "ask",
		"reason": "gh api with another method than GET, or with fields, changes something on GitHub. Confirm it.",
	}
}

decisions contains decision if {
	gh_destructive
	decision := {
		"action": "ask",
		"reason": "This merges a pull request, or deletes, renames or archives something on GitHub, or changes its secrets. A person confirms it.",
	}
}
