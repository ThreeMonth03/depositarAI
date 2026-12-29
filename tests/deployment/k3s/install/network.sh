#!/usr/bin/env bash
# Functions for the hosted installer test.
set -euo pipefail
# The hosted test sets these before calling the functions.
declare SITE_NAMESPACE step
outside() { # Only what listened before the installation may listen now.
  # The guide must show the stand-in and leave out the expected k3s ports.
  local ports
  ports=$(listeners)
  grep -qE '^tcp .*:8081$' <<< "$ports"
  if grep -qE ':(6443|10250|8472)$' <<< "$ports"; then
    return 1
  fi
  diff "$HOME/listeners" - <<< "$ports"
  other_computer
  echo 'Nothing new can be reached from outside.'
}

other_computer() { # It has an address of its own, and the firewall stops it.
  local address log='UFW BLOCK.* SRC=192.0.2.2 .*PROTO=UDP .*DPT=8472 '
  address=$(ip -4 -json route get 1.1.1.1 | jq -r '.[0].prefsrc')
  sudo ip netns add other
  sudo ip link add to-other type veth peer name eth0 netns other
  sudo ip address add 192.0.2.1/24 dev to-other
  sudo ip link set to-other up
  sudo ip -n other address add 192.0.2.2/24 dev eth0
  sudo ip -n other link set eth0 up
  sudo ip -n other route add default via 192.0.2.1
  # This port never answers, so the firewall has to say that it stopped us.
  timeout 120 bash -c "until sudo journalctl --dmesg --since -3min | grep '$log'; do
    sudo ip netns exec other bash -c 'echo > /dev/udp/$address/8472'; sleep 5; done"
  never answers 6443
  never answers 10250
  # Without the firewall, both would answer.
  sudo ufw allow from 192.0.2.2
  answers 6443
  answers 10250
  sudo ufw delete allow from 192.0.2.2
  never answers 6443
  sudo ip netns delete other
}

answers() { # Ask as the page says, from the other computer.
  sudo ip netns exec other curl --insecure --silent --show-error --max-time 5 \
    --output /dev/null "https://$address:$1"
}

show() {
  free -m
  df -h /
  export KUBECONFIG=$HOME/.kube/config
  local SITE_NAMESPACE=depositarai
  [[ ! $step =~ ^(another_name|nights)$ ]] || SITE_NAMESPACE=library
  kubectl get nodes,pods,pvc,pv --all-namespaces --output wide || true
  kubectl top pods --all-namespaces || true
  kubectl --namespace "$SITE_NAMESPACE" get events --sort-by .lastTimestamp | tail -40 || true
  for part in service/conversation-api deployment/filtered-embedding deployment/web \
    statefulset/opensearch-search; do
    echo "== $part"
    kubectl --namespace "$SITE_NAMESPACE" logs "$part" --all-containers --tail 40 || true
  done
  du -sh "/srv/$SITE_NAMESPACE"/* || true
}
