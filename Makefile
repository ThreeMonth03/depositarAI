.DEFAULT_GOAL := help
.PHONY: help ci-dev format images release test

help:
	@printf '%s\n' \
	  'Run the PR checks in the CI image: make ci-dev' \
	  'Run only some of them: make ci-dev LANES="lint public-diff"' \
	  'Run the fast Python tests, without Docker: make test' \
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

test:
	bash scripts/ci/run-pytest.sh --core-unit

# Keep command-line lane names literal when GNU Make exports them.
ci-dev: override export LANES := $(value LANES)
ci-dev:
	bash "$(dir $(lastword $(MAKEFILE_LIST)))scripts/ci/ci-image.sh" dev
