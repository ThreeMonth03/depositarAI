#!/usr/bin/env bash
set -euo pipefail
image_ids=$(make -s verify-api-images)
printf 'ids=%s\n' "$image_ids" >> "$GITHUB_OUTPUT"
