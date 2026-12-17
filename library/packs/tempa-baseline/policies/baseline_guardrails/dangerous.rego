package baseline_guardrails

# Commands that are dangerous whatever the project: privilege escalation, machine and disk operations,
# deleting outside the workspace, code the policy cannot inspect, and publishing.

privilege_tools := {"doas", "pkexec", "su", "sudo"}

machine_tools := {"diskutil", "fdisk", "halt", "parted", "poweroff", "reboot", "sfdisk", "shred", "shutdown", "wipefs"}

decisions contains decision if {
	exe in privilege_tools
	decision := {
		"action": "deny",
		"reason": "Commands with elevated privileges (sudo, su, doas) are not run by an agent. Ask a person to run it.",
	}
}

decisions contains decision if {
	machine_command
	decision := {
		"action": "deny",
		"reason": "Disk, file system and power commands are not run by an agent. Ask a person to run it.",
	}
}

machine_command if exe in machine_tools

machine_command if startswith(exe, "mkfs")

decisions contains decision if {
	exe == "dd"
	decision := {
		"action": "ask",
		"reason": "dd writes raw data and can overwrite a disk. Confirm the input and output.",
	}
}

# --- rm ------------------------------------------------------------------------------------------------------

# rm -rf build parses as the option -rf with the value build: option values are targets too
rm_targets contains word if {
	exe == "rm"
	some word in input.parsed.arguments
}

rm_targets contains word if {
	exe == "rm"
	some _, word in input.parsed.options
}

rm_recursive if {
	exe == "rm"
	some name in switches
	regex.match(`^-[A-Za-z]*[rR]`, name)
}

rm_recursive if {
	exe == "rm"
	"--recursive" in switches
}

workspace_root_words := {".", "./", "*", "./*", ".*"}

decisions contains decision if {
	some target in rm_targets
	not safe_path(target)
	decision := {
		"action": "deny",
		"reason": "rm outside the workspace (an absolute path, a home directory, ../ or a shell variable) is not allowed. Delete inside the workspace with a relative path.",
	}
}

decisions contains decision if {
	rm_recursive
	some target in rm_targets
	unquoted(target) in workspace_root_words
	decision := {
		"action": "deny",
		"reason": "Recursively deleting the whole workspace is not allowed. Name the folder to delete.",
	}
}

decisions contains decision if {
	rm_recursive
	decision := {
		"action": "ask",
		"reason": "rm -r deletes a whole folder tree. Confirm the folder.",
	}
}

# --- code the policy cannot inspect -------------------------------------------------------------------------

shells := {"ash", "bash", "dash", "fish", "ksh", "sh", "zsh"}

# Commands that run another command given as their arguments
wrappers := {"eval", "exec", "nice", "nohup", "parallel", "script", "stdbuf", "time", "timeout", "unbuffer", "watch", "xargs"}

interpreter if exe in {"bun", "deno", "node", "perl", "php", "ruby"}

interpreter if startswith(exe, "python")

interpreter_inline_flags := {"--eval", "--print", "-E", "-c", "-e", "-p", "-r"}

shell_inline if {
	exe in shells
	some name in switches
	regex.match(`^-[A-Za-z]*c[A-Za-z]*$`, name)
}

inline_code if shell_inline

inline_code if {
	interpreter
	some name in switches
	name in interpreter_inline_flags
}

decisions contains decision if {
	inline_code
	decision := {
		"action": "ask",
		"reason": "This runs code given inline (sh -c, python -c, node -e), which the guardrails cannot inspect. Put it in a script file in the workspace, or confirm it.",
	}
}

decisions contains decision if {
	exe in wrappers
	decision := {
		"action": "ask",
		"reason": concat("", [exe, " runs another command that the guardrails cannot inspect. Run that command directly, or confirm it."]),
	}
}

decisions contains decision if {
	exe == "env"
	count(input.parsed.arguments) > 0
	decision := {
		"action": "ask",
		"reason": "env runs another command that the guardrails cannot inspect. Run that command directly, or confirm it.",
	}
}

# A shell that reads its commands from a pipe (curl ... | sh)
decisions contains decision if {
	exe in shells
	not shell_inline
	count(input.parsed.arguments) == 0
	count(input.parsed.options) == 0
	decision := {
		"action": "deny",
		"reason": "Piping into a shell (curl ... | sh) runs code nobody reviewed. Download the script into the workspace, read it, then run it.",
	}
}

decisions contains decision if {
	exe in shells
	"-s" in switches
	decision := {
		"action": "deny",
		"reason": "Piping into a shell (curl ... | sh -s) runs code nobody reviewed. Download the script into the workspace, read it, then run it.",
	}
}

# --- publishing ---------------------------------------------------------------------------------------------

publish_commands := {
	["cargo", "publish"], ["docker", "push"], ["gem", "push"], ["gradle", "publish"], ["gradlew", "publish"],
	["mvn", "deploy"], ["mvnw", "deploy"], ["npm", "publish"], ["pnpm", "publish"], ["poetry", "publish"],
	["podman", "push"], ["twine", "upload"], ["uv", "publish"], ["yarn", "publish"],
}

decisions contains decision if {
	some word in positionals
	[exe, word] in publish_commands
	decision := {
		"action": "ask",
		"reason": "Publishing a package or image makes it visible outside the team. A person confirms it.",
	}
}
