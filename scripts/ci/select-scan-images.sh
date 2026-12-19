#!/usr/bin/env bash
/usr/bin/python3 -B -m scripts.ci.unittest_proof inventory -v \
  tests.unit.deployment.test_container_scan \
  tests.unit.deployment.test_container_scope \
  tests.unit.deployment.test_chart_scan
/usr/bin/python3 -B -m scripts.ci.container_scope >> "$GITHUB_OUTPUT"
