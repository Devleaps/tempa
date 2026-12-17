package uv_only_test

import data.uv_only

test_pip if {
	count(uv_only.decisions) == 1 with input as {"parsed": {"executable": "pip"}}
}
