#!/usr/bin/env bash
python3 -I -S -B scripts/ci/catalog_summary.py \
  2>/dev/null >> "$GITHUB_STEP_SUMMARY" ||
  printf '%s\n' 'Catalog recipe changes could not be determined.' \
    2>/dev/null >> "$GITHUB_STEP_SUMMARY" || true
