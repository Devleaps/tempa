package python_uv

# UV-specific guidance (inherits universal Python guidance)
# METADATA
# title: Dependencies edited in pyproject.toml
# description: After an edit to pyproject.toml, points to uv add for changing dependencies.
# custom:
#   decision: guidance
#   reason: "A change was detected on pyproject.toml. In the case that dependencies were modified: Use 'uv add package-name' instead, which has an integrated whitelist for security. Example: uv add requests"
guidance_activations contains check if {
	endswith(input.file_path, "pyproject.toml")
	check := "uv_pyproject"
}
