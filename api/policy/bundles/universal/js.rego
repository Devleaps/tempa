package universal

# JavaScript/Node.js command policies
# - npm: Allow common development commands
# - yarn: Allow common development commands
# - pnpm: Allow common development commands

# node inline evaluation flags
node_eval_options := {"-e", "--eval", "-p", "--print", "-pe"}

# node -e / -p - deny (arbitrary code execution)
# METADATA
# title: node -e / -p with code
# description: Denies inline code execution with node -e, --eval, -p, --print or -pe followed by code.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "node"
	some key, _ in input.parsed.options
	key in node_eval_options
	decision := {
		"action": "deny",
		"reason": "By policy, inline code execution via `node -e` or `node -p` is not allowed. Place code in a script file or use the existing test framework instead.",
	}
}

# METADATA
# title: node -e / -p as a flag
# description: Denies node -e, --eval, -p, --print or -pe however the command parser reads it (as a flag without a value).
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "node"
	some flag in input.parsed.flags
	flag in node_eval_options
	decision := {
		"action": "deny",
		"reason": "By policy, inline code execution via `node -e` or `node -p` is not allowed. Place code in a script file or use the existing test framework instead.",
	}
}

# npm test - allow
# METADATA
# title: npm test
# description: Allows npm test.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "npm"
	input.parsed.subcommand == "test"
	decision := {"action": "allow"}
}

# npm run test - allow
# METADATA
# title: npm run test
# description: Allows npm run test.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "npm"
	input.parsed.subcommand == "run"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "test"
	decision := {"action": "allow"}
}

# npm run build - allow
# METADATA
# title: npm run build
# description: Allows npm run build.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "npm"
	input.parsed.subcommand == "run"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "build"
	decision := {"action": "allow"}
}

# yarn test - allow
# METADATA
# title: yarn test
# description: Allows yarn test.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "yarn"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "test"
	decision := {"action": "allow"}
}

# yarn start - allow
# METADATA
# title: yarn start
# description: Allows yarn start.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "yarn"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "start"
	decision := {"action": "allow"}
}

# yarn build - allow
# METADATA
# title: yarn build
# description: Allows yarn build.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "yarn"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "build"
	decision := {"action": "allow"}
}

# yarn remove - allow
# METADATA
# title: yarn remove
# description: Allows yarn remove.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "yarn"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "remove"
	decision := {"action": "allow"}
}

# yarn why - allow
# METADATA
# title: yarn why
# description: Allows yarn why.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "yarn"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "why"
	decision := {"action": "allow"}
}

# pnpm build - allow
# METADATA
# title: pnpm build
# description: Allows pnpm build.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "pnpm"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "build"
	decision := {"action": "allow"}
}
