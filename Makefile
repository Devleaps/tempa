.PHONY: install lint test build schema schema-check library-packs

SCHEMAS := event decision profile pack

install:
	cd api && uv sync
	pnpm install

# demo/ and the modules are linted with the core's rules where the tree has them (the public snapshot has neither).
LINT_EXTRA := $(addprefix ../,$(wildcard demo modules))

lint:
	cd api && uv run ruff check . $(LINT_EXTRA) && uv run ruff format --check . $(LINT_EXTRA) && uv run mypy tempa_api tempa_config tests
	pnpm format:check && pnpm lint && pnpm typecheck

test:
	cd api && uv run pytest -q
	pnpm test

build:
	pnpm build

# Pydantic models (api) and TypeScript types (client, web) from schema/*.json.
schema:
	@for s in $(SCHEMAS); do \
		cd api && uv run datamodel-codegen --input ../schema/$$s.json --input-file-type jsonschema \
			--output tempa_api/schema/$$s.py --output-model-type pydantic_v2.BaseModel \
			--target-python-version 3.12 --use-standard-collections --use-union-operator \
			--use-double-quotes --enum-field-as-literal all --use-title-as-name --collapse-root-models --field-constraints \
			--formatters builtin --disable-timestamp --custom-file-header "# Generated from schema/$$s.json by \`make schema\`. Do not edit." \
			|| exit 1; cd ..; \
	done
	cd api && uv run ruff format -q tempa_api/schema && uv run ruff check -q --fix tempa_api/schema
	node scripts/gen-types.mjs

# The starter packs (TEMPA-119) as library/dist/<id>-<version>.tar.gz, validated with the forbid list first.
# Publishing them is an operator's step: docs/library.md#the-starter-packs-tempa-119.
# Plus TEMPA_LIBRARY_FORBID from the environment (words kept out of this repository; spaces or commas).
comma := ,
LIBRARY_FORBID := $(foreach word,$(shell cat library/forbidden-words.txt) $(subst $(comma), ,$(TEMPA_LIBRARY_FORBID)),--forbid $(word))

library-packs:
	cd api && uv run python -m tempa_config pack-archive $(addprefix ../,$(wildcard library/packs/*)) --out ../library/dist $(LIBRARY_FORBID)

GENERATED := api/tempa_api/schema client/src/generated web/src/generated

schema-check: schema
	@git diff --quiet -- $(GENERATED) && test -z "$$(git ls-files --others --exclude-standard -- $(GENERATED))" \
		|| (git status --short -- $(GENERATED); echo "Generated schema code is out of date, run make schema"; exit 1)
