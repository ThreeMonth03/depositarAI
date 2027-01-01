# An index of the commands that developers use. The scripts hold the logic.
# Make passes TESTS and LANES to them as environment variables.
.DEFAULT_GOAL := help
.PHONY: help test format ci-dev images release

help: ## List these commands
	@awk -F ':.*## ' '/^[a-z-]+:.*## / { printf "make %-8s %s\n", $$1, $$2 }' Makefile

test: ## Run all Python tests that start no containers, or those you name, also of the page: make test TESTS=web/tests/english-ui.spec.ts:47
	bash scripts/ci/runner/ci-image.sh test

format: ## Format the Python files and shell scripts, and renew web/src/generated
	bash scripts/ci/runner/ci-image.sh format

ci-dev: ## Run the CI checks on your last commit, or some: make ci-dev LANES="lint public-diff"
	bash scripts/ci/runner/ci-image.sh dev

images: ## Build and load the images that k3s runs
	docker buildx bake -f deploy/docker/bake.json --load k3s

release: ## Release the published images: make release ARGS="RELEASE NAMESPACE REFRESH_ROOT". With --pull-only in front, only download them and show what would change. See docs/guide/operations/release.md
	bash scripts/operations/k3s-release.sh $(ARGS)
