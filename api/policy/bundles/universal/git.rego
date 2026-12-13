package universal

import data.helpers

# Git command policies
# - Allow common read operations (status, diff, log, show, ls-files, reflog)
# - Allow safe write operations (add, commit, push, fetch, pull, checkout, mv, init)
# - Deny dangerous operations (push --force, rm, branch -D)

# Helper to check if git has a specific flag
has_git_flag(flag) if {
	input.parsed.flags[_] == flag
}

# Helper to check if git has force flag (--force or -f)
# Note: --force can be parsed as either a flag or an option depending on what follows
has_force_flag if {
	has_git_flag("--force")
}

has_force_flag if {
	has_git_flag("-f")
}

has_force_flag if {
	input.parsed.options["--force"]
}

has_force_flag if {
	input.parsed.options["-f"]
}

# Helper to check if git has specific option
has_git_option(opt) if {
	input.parsed.options[opt]
}

# git status - allow
# METADATA
# title: git status
# description: Allows git status.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "status"
	decision := {"action": "allow"}
}

# git diff - allow
# METADATA
# title: git diff
# description: Allows git diff.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "diff"
	decision := {"action": "allow"}
}

# git log - allow
# METADATA
# title: git log
# description: Allows git log.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "log"
	decision := {"action": "allow"}
}

# git show - allow
# METADATA
# title: git show
# description: Allows git show.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "show"
	decision := {"action": "allow"}
}

# git ls-files - allow
# METADATA
# title: git ls-files
# description: Allows git ls-files.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "ls-files"
	decision := {"action": "allow"}
}

# git ls-tree - allow
# METADATA
# title: git ls-tree
# description: Allows git ls-tree.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "ls-tree"
	decision := {"action": "allow"}
}

# git reflog - allow
# METADATA
# title: git reflog
# description: Allows git reflog.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "reflog"
	decision := {"action": "allow"}
}

# git init with unsafe path - deny
# METADATA
# title: git init with unsafe path
# description: Denies git init with a path that is not workspace-relative (absolute, ../ or /tmp).
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "init"
	count(input.parsed.arguments) > 0
	not helpers.is_safe_path(input.parsed.arguments[0])
	decision := {
		"action": "deny",
		"reason": "git init with unsafe paths is not allowed. Use workspace-relative paths only (no absolute paths, no ../, no /tmp).",
	}
}

# git init without path or with safe relative path - allow
# METADATA
# title: git init without a path
# description: Allows git init in the current directory.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "init"
	count(input.parsed.arguments) == 0
	decision := {"action": "allow"}
}

# METADATA
# title: git init with a safe path
# description: Allows git init in a workspace-relative directory.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "init"
	count(input.parsed.arguments) > 0
	helpers.is_safe_path(input.parsed.arguments[0])
	decision := {"action": "allow"}
}

# git add -A - allow
# METADATA
# title: git add -A
# description: Allows git add -A.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "add"
	has_git_flag("-A")
	decision := {"action": "allow"}
}

# git add <safe paths> - allow
# METADATA
# title: git add with safe paths
# description: Allows git add when every path is workspace-relative.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "add"
	not has_git_flag("-A")
	count(input.parsed.arguments) > 0
	every arg in input.parsed.arguments {
		helpers.is_safe_path(arg)
	}
	decision := {"action": "allow"}
}

# git commit with message or amend - allow
# METADATA
# title: git commit with message or amend
# description: Allows git commit with -m, --message or --amend.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "commit"

	# Require one of: -m, --message, or --amend
	has_message_or_amend
	decision := {"action": "allow"}
}

# Helper to check if commit has message or amend
has_message_or_amend if {
	has_git_option("-m")
}

has_message_or_amend if {
	has_git_option("--message")
}

has_message_or_amend if {
	has_git_flag("--amend")
}

# git commit without message - deny
# METADATA
# title: git commit without message
# description: Denies git commit without -m, --message or --amend, which would open an editor.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "commit"
	not has_message_or_amend
	not help_request
	decision := {
		"action": "deny",
		"reason": "`git commit` requires a message. Use `git commit -m \"message\"` or `git commit --amend`.",
	}
}

# git mv <safe paths> - allow
# METADATA
# title: git mv with safe paths
# description: Allows git mv when every path is workspace-relative.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "mv"
	count(input.parsed.arguments) > 0
	every arg in input.parsed.arguments {
		helpers.is_safe_path(arg)
	}
	decision := {"action": "allow"}
}

# git mv with unsafe paths - deny
# METADATA
# title: git mv with unsafe paths
# description: Denies git mv with a path that is not workspace-relative (absolute, ../ or /tmp).
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "mv"
	count(input.parsed.arguments) > 0
	some arg in input.parsed.arguments
	not helpers.is_safe_path(arg)
	decision := {
		"action": "deny",
		"reason": "git mv: only workspace-relative paths are allowed (no absolute paths, no ../, no /tmp)",
	}
}

# git checkout - allow
# METADATA
# title: git checkout
# description: Allows git checkout.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "checkout"
	decision := {"action": "allow"}
}

# git fetch - allow
# METADATA
# title: git fetch
# description: Allows git fetch.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "fetch"
	decision := {"action": "allow"}
}

# git pull - allow
# METADATA
# title: git pull
# description: Allows git pull.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "pull"
	decision := {"action": "allow"}
}

# git push without force - allow
# METADATA
# title: git push without force
# description: Allows git push without --force or -f.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "push"
	not has_force_flag
	decision := {"action": "allow"}
}

# git push --force or -f - deny
# METADATA
# title: git push --force or -f
# description: Denies a force push, which can overwrite other people's commits on the remote.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "push"
	has_force_flag
	decision := {
		"action": "deny",
		"reason": "Force push is not allowed. Force pushing can overwrite history and cause data loss for other collaborators. Use `git push --force-with-lease` instead, which refuses the push if the remote branch has moved since your last fetch.",
	}
}

# git rm - deny (use trash instead)
# METADATA
# title: git rm
# description: "Denies git rm: use trash instead."
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "rm"
	decision := {
		"action": "deny",
		"reason": "`git rm` is not allowed. Use `trash` instead. The macOS `trash` command safely moves files to Trash.",
	}
}

# Read-only git branch flags
git_branch_read_flags := ["-a", "--all", "-r", "--remotes", "-v", "--verbose", "--list"]

# git branch (list branches) - allow
# METADATA
# title: git branch
# description: Allows git branch without arguments, which lists the branches.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "branch"
	count(input.parsed.arguments) == 0
	count(input.parsed.options) == 0
	decision := {"action": "allow"}
}

# git branch with read-only flags - allow
# METADATA
# title: git branch with read-only flags
# description: Allows git branch with only listing flags (-a, -r, -v, --list and their long forms).
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "branch"
	count(input.parsed.arguments) == 0
	count(input.parsed.flags) > 0
	every flag in input.parsed.flags {
		flag in git_branch_read_flags
	}
	count(input.parsed.options) == 0
	decision := {"action": "allow"}
}

# git branch new-branch (create branch locally) - allow
# METADATA
# title: git branch <name>
# description: Allows creating a local branch with git branch and a name, without options.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "branch"
	count(input.parsed.arguments) > 0
	count(input.parsed.options) == 0
	decision := {"action": "allow"}
}

# git branch -m (rename branch locally) - allow
# METADATA
# title: git branch -m
# description: Allows renaming a local branch.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "branch"
	input.parsed.options["-m"]
	decision := {"action": "allow"}
}

# git branch -d (safe delete - only merged branches) - allow
# METADATA
# title: git branch -d
# description: Allows the safe delete of a branch, which git refuses for a branch that is not merged.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "branch"
	input.parsed.options["-d"]
	decision := {"action": "allow"}
}

# git branch -D - deny (force delete)
# METADATA
# title: git branch -D
# description: Denies force-deleting a branch, which can lose unmerged commits.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "branch"
	input.parsed.options["-D"]
	decision := {
		"action": "deny",
		"reason": "`git branch -D` is not allowed. Force-deleting branches can result in data loss.",
	}
}

# Flags that move an in-progress rebase along without starting a new one
git_rebase_progress_flags := {"--continue", "--abort", "--skip", "--quit"}

# git rebase --continue/--abort/--skip/--quit - allow
# METADATA
# title: git rebase --continue/--abort/--skip/--quit
# description: Allows moving an in-progress rebase along with exactly one of --continue, --abort, --skip or --quit; starting a rebase is not covered.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "rebase"
	count(input.parsed.arguments) == 0
	count(input.parsed.options) == 0
	count(input.parsed.flags) == 1
	input.parsed.flags[0] in git_rebase_progress_flags
	decision := {"action": "allow"}
}

# git stash - allow all subcommands
# METADATA
# title: git stash
# description: "Allows git stash: all subcommands."
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "stash"
	decision := {"action": "allow"}
}

# Read-only git remote flags
git_remote_read_flags := ["-v", "--verbose"]

# git remote without arguments - allow (lists remotes)
# METADATA
# title: git remote without arguments
# description: "Allows git remote without arguments: lists remotes."
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "remote"
	count(input.parsed.arguments) == 0
	count(input.parsed.options) == 0
	decision := {"action": "allow"}
}

# git remote with read-only flags - allow
# METADATA
# title: git remote with read-only flags
# description: Allows git remote with only -v or --verbose.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "remote"
	count(input.parsed.flags) > 0
	every flag in input.parsed.flags {
		flag in git_remote_read_flags
	}
	decision := {"action": "allow"}
}

# git remote get-url - allow (read-only)
# METADATA
# title: git remote get-url
# description: "Allows git remote get-url: read-only."
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "remote"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "get-url"
	decision := {"action": "allow"}
}

# git remote show - allow (read-only)
# METADATA
# title: git remote show
# description: "Allows git remote show: read-only."
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.subcommand == "remote"
	count(input.parsed.arguments) > 0
	input.parsed.arguments[0] == "show"
	decision := {"action": "allow"}
}

# git --version - allow
# METADATA
# title: git --version
# description: Allows git --version.
# custom:
#   decision: allow
decisions contains decision if {
	input.parsed.executable == "git"
	some flag in input.parsed.flags
	flag == "--version"
	decision := {"action": "allow"}
}

# git with -C option and unsafe path - deny
# METADATA
# title: git -C with an unsafe path
# description: Denies git -C with a directory that is not workspace-relative (absolute, ../ or /tmp).
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "git"
	input.parsed.options["-C"]
	not helpers.is_safe_path(input.parsed.options["-C"])
	decision := {
		"action": "deny",
		"reason": "git -C: only workspace-relative paths are allowed (no absolute paths, no ../, no /tmp)",
	}
}

# git applies every -C in turn, so earlier ones count too
# METADATA
# title: git with a repeated -C and an unsafe path
# description: Denies git when any of several -C options names a directory that is not workspace-relative, since git applies every -C in turn.
# custom:
#   decision: deny
decisions contains decision if {
	input.parsed.executable == "git"
	some path in input.parsed.repeated_options["-C"]
	not helpers.is_safe_path(path)
	decision := {
		"action": "deny",
		"reason": "git -C: only workspace-relative paths are allowed (no absolute paths, no ../, no /tmp)",
	}
}
