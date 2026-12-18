#!/usr/bin/env bash
# Report the browser container's resource counters after its tests.
status=0
npm test || status=$?
for metric in pids.peak pids.events memory.peak memory.events; do
  if [[ -r "/sys/fs/cgroup/$metric" ]]; then
    printf 'CI_BROWSER_RESOURCE %s\n' "$metric"
    cat "/sys/fs/cgroup/$metric"
  fi
done
exit "$status"
