#!/usr/bin/env bash
# Test the image policy, then print the images that a change selects.
set -euo pipefail

python3 -B -m scripts.ci.unittest_proof image-policy -v tests.ci.test_container_scan \
  tests.ci.test_container_scope tests.ci.test_chart_scan \
  tests.deployment.images.test_dockerfile_policy
python3 -B -m scripts.ci.container_scope "$@"
