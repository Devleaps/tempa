package baseline_guardrails

# Secrets stay out of an agent's context: no credential files, no environment dumps, no secret store reads
# and no printed access tokens.

secret_patterns := [
	`(^|/)\.env(\.[^/]+)?$`,
	`(^|/)\.envrc$`,
	`(^|/)id_(rsa|dsa|ecdsa|ed25519)$`,
	`\.(pem|key|p12|pfx|jks|keystore)$`,
	`(^|/)\.(netrc|pgpass|pypirc|git-credentials)$`,
	`(^|/)\.(ssh|gnupg|azure)(/|$)`,
	`(^|/)\.aws/credentials$`,
	`(^|/)\.config/gcloud(/|$)`,
	`(^|/)\.kube/config$`,
	`(^|/)\.docker/config\.json$`,
	`(^|/)credentials\.json$`,
	`\.tfstate(\.backup)?$`,
]

# Templates that hold no values
public_template(path) if regex.match(`(^|/)\.env\.(example|sample|template|dist|defaults)$`, path)

secret_file(word) if {
	path := lower(unquoted(word))
	not contains(path, " ")
	some pattern in secret_patterns
	regex.match(pattern, path)
	not public_template(path)
}

decisions contains decision if {
	some word in path_words
	secret_file(word)
	decision := {
		"action": "deny",
		"reason": "This command touches a file that holds credentials (.env, keys, SSH or cloud credentials, Terraform state). Agents keep out of them; ask a person if the task needs one.",
	}
}

# --- environment dumps --------------------------------------------------------------------------------------

decisions contains decision if {
	exe in {"env", "printenv"}
	count(input.parsed.arguments) == 0
	count(input.parsed.options) == 0
	decision := {
		"action": "deny",
		"reason": "Printing the whole environment shows every secret in it. Print the one variable you need (printenv NAME) if it is not a secret.",
	}
}

variable_listing if {
	exe in {"declare", "export", "typeset"}
	count(input.parsed.arguments) == 0
	count(input.parsed.options) == 0
}

# set with flags (set -euo pipefail) changes shell options; only a bare set lists variables
variable_listing if {
	exe == "set"
	count(input.parsed.arguments) == 0
	count(input.parsed.flags) == 0
	count(input.parsed.options) == 0
}

decisions contains decision if {
	variable_listing
	decision := {
		"action": "deny",
		"reason": "Listing the shell's variables shows every secret in them. Print the one variable you need if it is not a secret.",
	}
}

# --- secret stores and tokens -------------------------------------------------------------------------------

secret_read if {
	exe == "aws"
	input.parsed.subcommand == "secretsmanager"
	input.parsed.arguments[0] == "get-secret-value"
}

secret_read if {
	exe == "aws"
	input.parsed.subcommand == "ssm"
	startswith(input.parsed.arguments[0], "get-parameter")
	"--with-decryption" in switches
}

secret_read if {
	exe == "gcloud"
	input.parsed.subcommand == "secrets"
	array.slice(input.parsed.arguments, 0, 2) == ["versions", "access"]
}

secret_read if {
	exe == "az"
	input.parsed.subcommand == "keyvault"
	input.parsed.arguments[0] == "secret"
	input.parsed.arguments[1] in {"download", "show"}
}

# kubectl get secret NAME -o yaml prints the values (base64 is not encryption)
secret_read if {
	exe == "kubectl"
	input.parsed.subcommand == "get"
	some argument in input.parsed.arguments
	startswith(argument, "secret")
	some name in switches
	regex.match(`^(-o|--output)`, name)
}

secret_read if {
	exe == "vault"
	positionals[0] == "read"
}

secret_read if {
	exe == "vault"
	array.slice(positionals, 0, 2) == ["kv", "get"]
}

secret_read if {
	exe == "op"
	positionals[0] in {"inject", "read"}
}

secret_read if {
	exe == "op"
	array.slice(positionals, 0, 2) == ["item", "get"]
}

secret_read if {
	exe == "security"
	regex.match(`^find-(generic|internet)-password$`, positionals[0])
}

token_print if {
	exe == "gh"
	input.parsed.subcommand == "auth"
	input.parsed.arguments[0] == "token"
}

token_print if {
	exe == "gcloud"
	input.parsed.subcommand == "auth"
	some word in input.parsed.arguments
	word in {"print-access-token", "print-identity-token"}
}

token_print if {
	exe == "az"
	input.parsed.subcommand == "account"
	input.parsed.arguments[0] == "get-access-token"
}

token_print if {
	exe == "aws"
	input.parsed.arguments[0] in {"get-authorization-token", "get-login-password", "get-session-token"}
}

token_print if {
	exe == "kubectl"
	input.parsed.subcommand == "create"
	input.parsed.arguments[0] == "token"
}

decisions contains decision if {
	secret_read
	decision := {
		"action": "deny",
		"reason": "Reading a secret from a secret store puts it in the agent's context and transcript. Ask a person, or have the application read it at runtime.",
	}
}

decisions contains decision if {
	token_print
	decision := {
		"action": "deny",
		"reason": "This prints an access token, which would end up in the agent's context and transcript. Let the tool authenticate itself instead.",
	}
}
