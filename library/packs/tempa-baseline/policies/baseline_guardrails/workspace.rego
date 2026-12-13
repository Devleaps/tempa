package baseline_guardrails

# Everyday commands that read or change files in the workspace: allowed with workspace-relative paths, asked
# about when a path leaves the workspace. Anything else no rule covers gets the profile's default decision.

local_tools := {
	"basename", "cat", "cp", "cut", "diff", "dirname", "du", "file", "find", "grep", "head", "ls", "mkdir",
	"mv", "realpath", "rg", "sort", "stat", "tail", "touch", "tree", "uniq", "wc",
}

# Commands that name no files (their redirects still count)
text_tools := {"echo", "false", "printf", "pwd", "true", "which", "whoami"}

# find actions that run or write something for every match
find_actions := {"-delete", "-exec", "-execdir", "-fls", "-fprint", "-fprint0", "-fprintf", "-ok", "-okdir"}

find_acts if {
	exe == "find"
	some name in switches
	name in find_actions
}

decisions contains {"action": "allow"} if {
	exe in local_tools
	not find_acts
	all_paths_safe
}

decisions contains {"action": "allow"} if {
	exe in text_tools
	all_redirects_safe
}

# cd itself reads nothing; the engine evaluates what follows from where it leads
decisions contains {"action": "allow"} if {
	exe == "cd"
	all_paths_safe
}

decisions contains decision if {
	exe in local_tools
	not all_paths_safe
	decision := {
		"action": "ask",
		"reason": "This command uses a path outside the workspace (absolute, in a home directory, with ../ or a shell variable). Use workspace-relative paths, or confirm it.",
	}
}

decisions contains decision if {
	find_acts
	decision := {
		"action": "ask",
		"reason": "find -exec, -delete and the like run or change something for every match. Confirm it, or list the matches first.",
	}
}

decisions contains decision if {
	some redirect in input.parsed.redirects
	not safe_path(redirect.path)
	decision := {
		"action": "ask",
		"reason": "This command redirects to or from a file outside the workspace. Use a workspace-relative path (or /dev/null), or confirm it.",
	}
}
