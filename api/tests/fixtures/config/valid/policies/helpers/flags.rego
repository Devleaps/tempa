package helpers

has_flag(flag) if {
	input.parsed.flags[_] == flag
}
