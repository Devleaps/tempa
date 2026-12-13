package universal

import data.helpers

# METADATA
# title: git status
# description: Lets the agent read the working tree's status.
# custom:
#   decision: allow
decisions[decision] if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "status"
	decision := {"action": "allow"}
}

# METADATA
# title: git push --force
# description: A force push can overwrite other people's commits on the remote.
# custom:
#   decision: deny
decisions[decision] if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "push"
	helpers.has_flag("--force")
	decision := {"action": "deny", "reason": "Force push is not allowed"}
}
