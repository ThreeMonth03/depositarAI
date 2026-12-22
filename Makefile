.DEFAULT_GOAL := help
.PHONY: help ci-dev format images release test

help:
	@printf '%s\n' \
	  'Run the PR checks in the CI image: make ci-dev' \
	  'Run only some of them: make ci-dev LANES="lint public-diff"' \
	  'Run the Python tests, except those that need Docker: make test' \
	  'Run some of them: make test TESTS=tests/api' \
	  'Format the Python files: make format' \
	  'Build the k3s images: make images' \
	  'Release the images that main published: make release (see docs/guide/operations.md)' \
	  'Contributor guide: docs/guide/development.md' \
	  'Operator guide: docs/guide/operations.md'

format:
	bash scripts/ci/python-lint.sh format

images:
	docker buildx bake -f deploy/docker/bake.json --load k3s

release:
	bash scripts/operations/k3s-release.sh $(ARGS)

test: TESTS ?= tests
test:
	python3 -B -m pytest -q -n auto --maxprocesses=4 --dist loadgroup $(TESTS)

# Keep command-line lane names literal when GNU Make exports them.
ci-dev: override export LANES := $(value LANES)
ci-dev:
	bash "$(dir $(lastword $(MAKEFILE_LIST)))scripts/ci/ci-image.sh" dev
