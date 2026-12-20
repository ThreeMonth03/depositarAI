.DEFAULT_GOAL := help
.PHONY: help lint check-embedded-programs format regenerate-lint typecheck test \
  test-integration test-image verify-api-images test-api test-web ci ci-dev

help:
	@printf '%s\n' \
	  'Private trial: make product-up-private CONFIG=/absolute/path/to/product.json' \
	  'Product steps: make product-<command> CONFIG=/absolute/path/to/product.json' \
	  'Start here: docs/guide/operations.md' \
	  'Website development: docs/SEARCH_WEBSITE.md' \
	  'Checks: test (no Docker), test-integration, test-image, verify-api-images, test-api, test-web, lint, typecheck, ci' \
	  'Pinned offline check profiles: make ci-dev' \
	  'PR static checks: make static (see docs/guide/development.md for setup)' \
	  'SUITE selects a shard in CI. See docs/guide/development.md.' \
	  'Embedded programs: make check-embedded-programs' \
	  'Explicit Python formatting: make format' \
	  'Regenerate safe lint fixes: make regenerate-lint'

lint:
	bash scripts/ci/python-lint.sh check

check-embedded-programs:
	python3 -B -m scripts.ci.unittest_proof embedded-programs -v tests.unit.ci.test_programs_in_strings
	python3 -B -m scripts.ci.programs_in_strings --base "$${PROGRAMS_BASE:-$${BASE_SHA:-origin/main}}"

format:
	bash scripts/ci/python-lint.sh format

regenerate-lint:
	bash scripts/ci/regenerate-lint.sh

typecheck:
	bash scripts/ci/python-typecheck.sh

STATIC_TARGETS := static-lint static-types static-public-diff static-contribution \
  static-source static-duplication static-web static-docs static-k3s-lint \
  static-k3s-fixtures static-observability-lint static-observability-fixtures \
  static-image-policy static-chart-config
.PHONY: static $(STATIC_TARGETS) static-chart-scan static-chart-policy \
  static-contribution-fixtures

# Set BASE_SHA to the workflow's base when reproducing a particular run.
export BASE_SHA PR_EVENT GITLEAKS_BINARY STATIC_SOURCE_DIR STATIC_CHART_DIR
DOCS_PYTHON ?= python3

static: $(STATIC_TARGETS) check-embedded-programs

static-lint:
	python3 -B -m scripts.ci.unittest_proof tool-policy -v tests.unit.ci.test_tool_policy
	python3 -B -m scripts.ci.tool_policy
	uv lock --check --project dependencies --no-python-downloads
	python3 -B -m scripts.ci.unittest_proof dependency-versions -v tests.unit.ci.test_dependency_versions
	python3 -B -m scripts.ci.exception_lifecycle --dependency-versions --base "$${BASE_SHA:-origin/main}"
	python3 -B -m scripts.ci.unittest_proof python-gates -v tests.unit.deployment.test_python_lint_gate tests.unit.ci.test_python_gates
	CI_TEST_SUITE=office-smoke node --test $(NODE_TEST_REPORTERS) --test-reporter=./scripts/ci/node-test-proof.mjs tests/office-smoke.test.cjs
	$(MAKE) lint
	python3 -B -m scripts.ci.python_size cognitive-complexity
	python3 -B -m scripts.ci.python_size module-length
	python3 -B -m scripts.ci.python_signatures
	lint-imports --no-cache
	bash scripts/ci/static-check.sh imports
	bash scripts/ci/static-check.sh ruff-changed
	bash -o pipefail -ec "git ls-files -z -- '*.sh' '*.bash' | xargs -0 -r shellcheck --external-sources --source-path=SCRIPTDIR --source-path=."
	python3 -B -m scripts.ci.unittest_proof shellcheck-changed -v tests.unit.ci.test_shellcheck_changed
	bash scripts/ci/static-check.sh shell
	python3 -B -m scripts.ci.unittest_proof dockerfile-style -v tests.unit.ci.test_dockerfile_style
	python3 -B -m scripts.ci.dockerfile_style
	actionlint -color=false
	python3 -B -m scripts.ci.unittest_proof yaml-lint -v tests.unit.ci.test_yaml_lint
	bash scripts/ci/static-check.sh yaml
	python3 -B -m scripts.ci.unittest_proof lua-lint -v tests.unit.ci.test_lua_lint
	bash scripts/ci/static-check.sh lua
	zizmor --offline --collect=workflows,actions .github

static-types: typecheck
	bash scripts/ci/static-check.sh type-baseline

static-public-diff:
	bash scripts/ci/static-check.sh public-diff

static-contribution: static-contribution-fixtures
	bash scripts/ci/static-check.sh contribution

static-contribution-fixtures:
	python3 -B -m scripts.ci.unittest_proof contribution-fixtures tests.unit.deployment.test_contribution

static-source:
	bash scripts/ci/static-check.sh source

static-duplication:
	python3 -B -m pytest -v --ci-test-suite=duplication tests/unit/ci -m duplication
	bash scripts/ci/static-check.sh duplication

static-web:
	python3 -B -m scripts.ci.web_contrast
	bash scripts/ci/static-check.sh web-suppressions
	npm --prefix web run format:check
	npm --prefix web run lint
	CI_TEST_SUITE=web-lint NODE_OPTIONS="$${NODE_OPTIONS:-} $(NODE_TEST_REPORTERS) --test-reporter=../scripts/ci/node-test-proof.mjs" npm --prefix web run test:lint
	bash -o pipefail -ec 'python3 -B -m scripts.ci.export_web_schema | (cd web && node generate-contract.js /dev/stdin --check)'
	npm --prefix web run test:typecheck
	bash scripts/ci/static-check.sh web-build

static-docs:
	bash scripts/ci/static-check.sh docs "$(DOCS_PYTHON)"

static-k3s-lint static-observability-lint:
	bash scripts/ci/static-check.sh $(@:static-%=%)

static-k3s-fixtures:
	@command -v helm >/dev/null && command -v kubeconform >/dev/null || \
	  { echo 'Install the pinned Helm and kubeconform on PATH.' >&2; exit 2; }
	@test -d "$${K3S_STAGING_SCHEMAS:?Set K3S_STAGING_SCHEMAS}"
	python3 -B $(if $(COVERAGE_FILE),-m coverage run --parallel-mode) \
	  -m scripts.ci.unittest_proof k3s-fixtures -v tests.unit.deployment.k3s.test_access \
	  tests.unit.deployment.k3s.test_affinity tests.unit.deployment.k3s.test_preflight \
	  tests.unit.deployment.k3s.test_chart tests.unit.deployment.k3s.test_visibility \
	  tests.unit.deployment.k3s.test_runbook tests.unit.deployment.k3s.test_refresh_budget \
	  tests.unit.deployment.k3s.test_capacity tests.unit.deployment.k3s.test_release \
	  tests.unit.deployment.k3s.test_scratch_cleanup

static-observability-fixtures:
	@command -v helm >/dev/null && command -v kubeconform >/dev/null || \
	  { echo 'Install the pinned Helm and kubeconform on PATH.' >&2; exit 2; }
	python3 -B -m scripts.ci.unittest_proof observability-chart -v tests.unit.deployment.observability.test_chart

static-image-policy:
	python3 -B -m scripts.ci.unittest_proof image-policy -v tests.unit.deployment.test_container_scan \
	  tests.unit.deployment.test_container_scope tests.unit.deployment.test_chart_scan \
	  tests.unit.deployment.test_dockerfile_policy
	@python3 -B -m scripts.ci.container_scope $(IMAGE_SCOPE_ARGS) $(if $(GITHUB_OUTPUT),>> "$$GITHUB_OUTPUT")

static-chart-config:
	@output=$$(mktemp -d) && trap 'rm -rf -- "$$output"' EXIT && \
	  $(MAKE) static-chart-scan STATIC_CHART_DIR="$$output" && \
	  $(MAKE) static-chart-policy STATIC_CHART_DIR="$$output"

static-chart-scan:
	bash scripts/ci/scan-chart-config.sh helm trivy "$${STATIC_CHART_DIR:?Set STATIC_CHART_DIR}"

static-chart-policy:
	python3 -B -m scripts.ci.chart_scan "$${STATIC_CHART_DIR:?Set STATIC_CHART_DIR}/chart-config.json"

NODE_TEST_REPORTERS = --test-reporter=spec \
  --test-reporter-destination=stdout --test-reporter-destination=stdout
PYTEST = bash scripts/ci/run-pytest.sh
export SUITE API_IMAGE_IDS

test:
	$(PYTEST) --ci-test-suite=core-unit tests -m unit

test-integration:
	bash scripts/ci/test-integration.sh "$${SUITE:-all}"

test-image:
	@set -eu; \
	  image_ids=$$($(MAKE) --no-print-directory -s verify-api-images); \
	  $(MAKE) test-api API_IMAGE_IDS="$$image_ids"

verify-api-images:
	@bash scripts/ci/verify-api-images.sh

test-api:
	bash scripts/test-search-api.sh

test-web:
	bash scripts/test-search-web.sh --suite "$${SUITE:-all}"

ci-dev:
	bash "$(dir $(lastword $(MAKEFILE_LIST)))scripts/ci/ci-image.sh" dev

ci:
	$(MAKE) test
	$(MAKE) test-integration SUITE=all
	$(MAKE) test-image
ifneq ($(SUITE),core)
	$(MAKE) lint
	$(MAKE) test-web SUITE=all
endif

# Product staging commands never replace an active catalog or publish ports.
.PHONY: product-doctor product-sync product-status product-prepare-index product-start-index product-import-index product-reconcile-index product-build-vectors product-stage-catalog product-build-images product-build-catalog-images product-prepare-query product-prepare-secrets product-start-inference product-start-release product-prepare-gateway
product-doctor product-sync product-status product-prepare-index product-start-index product-import-index product-reconcile-index product-build-vectors product-stage-catalog product-build-images product-build-catalog-images product-prepare-query product-prepare-secrets product-start-inference product-start-release product-prepare-gateway:
	@test -n "$(CONFIG)" || { echo "CONFIG=/absolute/path/to/product.json is required" >&2; exit 2; }
	python3 scripts/depositarai.py --config "$(CONFIG)" $(patsubst product-%,%,$@)

.PHONY: product-package
.PHONY: product-up-private product-activate-gateway
product-up-private product-activate-gateway:
	@test -n "$(CONFIG)" || { echo "CONFIG=/absolute/path/to/product.json is required" >&2; exit 2; }
	python3 scripts/depositarai.py --config "$(CONFIG)" $(patsubst product-%,%,$@)

product-package:
	@test -n "$(CONFIG)" -a -n "$(DESTINATION)" -a -n "$(SCANNER)" || { echo "CONFIG, DESTINATION and SCANNER absolute paths are required" >&2; exit 2; }
	python3 scripts/depositarai.py --config "$(CONFIG)" package-product --destination "$(DESTINATION)" --scanner "$(SCANNER)"
