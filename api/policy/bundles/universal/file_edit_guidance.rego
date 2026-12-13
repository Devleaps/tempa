package universal

# Python file guidance
# METADATA
# title: Comment-to-code ratio of a Python file
# description: After an edit to a .py file, checks how much of it is comments.
# custom:
#   decision: guidance
#   reason: Comment-to-code ratio is <n>%. Write self-explanatory code. Consider removing redundant comments.
guidance_activations contains check if {
	endswith(input.file_path, ".py")
	check := "comment_ratio"
}

# METADATA
# title: Comments that repeat the code
# description: After an edit to a .py file (not __init__.py), checks for comments that only restate the code below them.
# custom:
#   decision: guidance
#   reason: "Ensure comments add value beyond describing what's obvious from the code. This comment may be redundant with the code it describes. Comments are fine when they add value beyond the code or separate segments of code."
guidance_activations contains check if {
	endswith(input.file_path, ".py")
	not endswith(input.file_path, "__init__.py")
	check := "comment_overlap"
}

# METADATA
# title: Commented-out code
# description: After an edit to a .py file, checks for a large block of commented-out code.
# custom:
#   decision: guidance
#   reason: If a large segment of code was commented out within a Git project, it should be removed rather than maintained for historical purposes.
guidance_activations contains check if {
	endswith(input.file_path, ".py")
	check := "commented_code"
}

# METADATA
# title: Legacy and backwards-compatibility notes
# description: After an edit to a .py file, checks for added notes on legacy, deprecated or backwards-compatible code.
# custom:
#   decision: guidance
#   reason: Detected a note on backwards compatibility, legacy, or deprecated code. Are you sure about backwards compatibility as a requirement? If not explicitly requested, check with the user first.
guidance_activations contains check if {
	endswith(input.file_path, ".py")
	check := "legacy_code"
}

# METADATA
# title: Imports in the middle of the code
# description: After an edit to a .py file, checks for import statements nested inside functions, classes or other blocks.
# custom:
#   decision: guidance
#   reason: Import statements should be at the top of the file, not nested inside functions, classes, or other blocks.
guidance_activations contains check if {
	endswith(input.file_path, ".py")
	check := "mid_code_import"
}

# README guidance
# METADATA
# title: License section in a README
# description: After an edit to a README.md, checks whether a License section was added.
# custom:
#   decision: guidance
#   reason: An AI is only allowed to add a License segment to documentation when explicit permission was granted by the user, and the user selected the license documented.
guidance_activations contains check if {
	endswith(input.file_path, "README.md")
	check := "license"
}
