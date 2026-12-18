#!/usr/bin/env bash
/usr/bin/python3 -B -m scripts.ci.container_scan skipped \
  "$RUNNER_TEMP/skipped.sarif" "$SKIPPED_IMAGES"
