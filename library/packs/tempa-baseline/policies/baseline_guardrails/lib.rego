package baseline_guardrails

# Helpers for the baseline guardrails. The bundle imports nothing, so it works next to any other bundle a
# tenant has. Every shell command arrives parsed, one segment of a chain or pipe at a time:
# input.parsed.{executable, subcommand, arguments, flags, options, repeated_options, redirects}, plus
# input.resolved_paths (workspace-relative forms of absolute paths) and input.expanded_words (words the shell
# expands, whose value the policy cannot see).

# The command's name without its directory: /usr/bin/sudo is sudo.
exe := name if {
	parts := split(input.parsed.executable, "/")
	name := parts[count(parts) - 1]
}

# The positional words: the subcommand (for tools the parser knows to have one) and then the arguments.
positionals := array.concat([input.parsed.subcommand], input.parsed.arguments) if input.parsed.subcommand != null

positionals := input.parsed.arguments if input.parsed.subcommand == null

# Every flag and option name, also of an option given more than once. A flag followed by a word is parsed
# as an option with that word as its value (git push --force origin), so both count.
switches contains name if some name in input.parsed.flags

switches contains name if some name, _ in input.parsed.options

switches contains name if some name, _ in input.parsed.repeated_options

# Every word that may name a file: arguments, option values and redirect targets.
path_words contains word if some word in input.parsed.arguments

path_words contains word if some _, word in input.parsed.options

path_words contains word if {
	some _, values in input.parsed.repeated_options
	some word in values
}

path_words contains redirect.path if some redirect in input.parsed.redirects

unquoted(word) := trim(word, "\"'")

expanded(word) if input.expanded_words[word]

resolved(word) := path if path := input.resolved_paths[word]

resolved(word) := word if not input.resolved_paths[word]

# A workspace-relative path: not absolute, not in a home directory, not climbing out with "..", and not a
# shell expansion ($HOME/x). /dev/null is always fine.
safe_path(word) if word == "/dev/null"

safe_path(word) if {
	not expanded(word)
	path := unquoted(resolved(word))
	not startswith(path, "/")
	not startswith(path, "~")
	path != ".."
	not startswith(path, "../")
	not contains(path, "/../")
	not endswith(path, "/..")
}

all_paths_safe if {
	every word in path_words {
		safe_path(word)
	}
}

all_redirects_safe if {
	every redirect in input.parsed.redirects {
		safe_path(redirect.path)
	}
}

help_request if "--help" in switches

help_request if {
	count(positionals) > 0
	positionals[0] == "help"
}
