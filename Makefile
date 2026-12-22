.PHONY: help preflight tools up down reset test lint console

help:
	@echo "make preflight  check the machine"
	@echo "make tools      download pinned CLI tools into .bin/"
	@echo "make up         create the cluster and install everything (idempotent)"
	@echo "make reset      return the running cluster to the baseline state"
	@echo "make console    web console on http://127.0.0.1:8700"
	@echo "make down       delete the cluster and the local registry"
	@echo "make test       unit tests and policy tests"
	@echo "make test-integration  RBAC and admission checks against the cluster"
	@echo "make lint       ruff + mypy"
	@echo "make results    score the rules baseline offline and rebuild docs/results.md"

preflight:
	@infra/preflight.sh

tools:
	@infra/tools.sh

up:
	@infra/bootstrap.sh

reset:
	@infra/reset.sh

console:
	uv run python -m console

down:
	@infra/teardown.sh

test: tools
	uv run pytest
	.bin/opa test heimdall/policy/policies/

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	.bin/opa fmt --fail --list heimdall/policy/policies/

.PHONY: results
results:
	uv run python -m bench.run_bench --agent baseline_rules --offline --runs 5
	uv run python -m bench.report

.PHONY: test-integration
test-integration:
	@infra/admission/tests/run.sh
