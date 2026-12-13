package universal

import data.helpers

# Redirect path validation
# Special case: /dev/null is allowed
# Everything else must be workspace-relative

# Helper to check if redirect is to /dev/null
is_dev_null(path) if {
	path == "/dev/null"
}

# Deny commands with unsafe redirects
# METADATA
# title: Redirect to an unsafe path
# description: Denies any command that redirects to a path that is not workspace-relative (absolute, ../ or /tmp); /dev/null is allowed.
# custom:
#   decision: deny
decisions contains decision if {
	count(input.parsed.redirects) > 0
	some redirect in input.parsed.redirects
	path := redirect.path

	# Allow /dev/null
	not is_dev_null(path)

	# Everything else must be workspace-relative
	not helpers.is_safe_path(path)

	decision := {
		"action": "deny",
		"reason": "Redirects must use workspace-relative paths (no absolute paths, no ../, no /tmp). Exception: /dev/null is allowed.",
	}
}
