.DEFAULT_GOAL := help
.PHONY: help lint format typecheck test test-integration test-image verify-api-images test-api test-web ci

help:
	@printf '%s\n' \
	  'Private trial: make product-up-private CONFIG=/absolute/path/to/product.json' \
	  'Product steps: make product-<command> CONFIG=/absolute/path/to/product.json' \
	  'Start here: docs/guide/operations.md' \
	  'Website development: docs/SEARCH_WEBSITE.md' \
	  'Checks: test (no Docker), test-integration, test-image, verify-api-images, test-api, test-web, lint, typecheck, ci' \
	  'SUITE selects a shard in CI. See docs/guide/development.md.' \
	  'Explicit Python formatting: make format'

lint:
	bash scripts/ci/python-lint.sh check

format:
	bash scripts/ci/python-lint.sh format

typecheck:
	bash scripts/ci/python-typecheck.sh

PYTEST = bash scripts/ci/run-pytest.sh
export SUITE API_IMAGE_IDS

test:
	$(PYTEST) tests -m unit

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
