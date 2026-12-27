#!/usr/bin/env bash
# See with a Pod of our own that Kubernetes keeps two limits of the site.
#   check-pod-limits.sh logs      Each part keeps at most three small log files.
#   check-pod-limits.sh internet  A new Pod of the site can't reach the internet.
# It ends with 0 only if it has seen this. A Pod that fails shows nothing.
set -euo pipefail

stop() {
  printf '%s\n' "$1" >&2
  exit 1
}

pod=limit-test-$(date +%s%N) scope=(--namespace "${SITE_NAMESPACE:?}")
image=$(kubectl "${scope[@]}" get deployment web \
  --output 'jsonpath={.spec.template.spec.containers[0].image}')
delete() { kubectl "${scope[@]}" delete pod "$pod" --ignore-not-found; }
trap delete EXIT

run() { # Run a Python program in a new Pod, and wait until it has succeeded.
  kubectl "${scope[@]}" run "$pod" --image "$image" --image-pull-policy Never \
    --restart Never --command -- python3 -c "$1"
  kubectl "${scope[@]}" wait "pod/$pod" --timeout 4m \
    --for 'jsonpath={.status.phase}=Succeeded'
}

case ${1-} in
  logs)
    # 14 MB in the file, six times. Kubernetes looks at it every 10 seconds.
    run 'import time
for part in range(6):
    print(("x" * 99 + "\n") * 100_000, flush=True)
    time.sleep(15)'
    files=$(sudo find /var/log/pods -path "/var/log/pods/${SITE_NAMESPACE}_${pod}_*" -type f)
    count=$(wc -l <<< "$files")
    [[ $count == 3 ]] ||
      stop "Not limited to three log files:"$'\n'"$files"
    echo 'Limited: three log files stay.'
    ;;
  internet)
    seen=''
    for namespace in default "$SITE_NAMESPACE"; do
      scope=(--namespace "$namespace")
      # The rules reach a new Pod after some seconds.
      run 'import socket, time
time.sleep(15)
try: socket.create_connection(("1.1.1.1", 443), 10)
except OSError: print("closed")
else: print("open")'
      seen+="$(kubectl "${scope[@]}" logs "$pod") "
      delete
    done
    case $seen in
      'open closed ') echo "Closed: a new Pod of the site can't reach the internet." ;;
      'open open ') stop 'Open: a new Pod of the site can reach the internet.' ;;
      *) stop "Not checked: a Pod outside the site doesn't reach 1.1.1.1." ;;
    esac
    ;;
  *) stop 'Choose logs or internet.' ;;
esac
