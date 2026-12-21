#!/usr/bin/env bash
/usr/bin/python3 -B -m scripts.ci.unittest_proof inventory -v \
  tests.ci.test_container_scan \
  tests.ci.test_container_scope \
  tests.ci.test_chart_scan
/usr/bin/python3 -B -m scripts.ci.container_scope >> "$GITHUB_OUTPUT"
