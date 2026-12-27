#!/usr/bin/env bash
# Stands in for kubectl, sudo and curl while a test follows the monitoring pages.
case ${0##*/}:$* in
  kubectl:*endpointslices*)
    echo '{"items": [{"endpoints": [{"addresses": ["192.0.2.10"]}], "ports": [{"port": 6443}]}]}'
    ;;
  kubectl:version*) echo '{"serverVersion": {"gitVersion": "v1.36.7+k3s1"}}' ;;
  curl:*) jq -r '"\(.slug) \(.timeout) \(.name)"' ;;
  sudo:/*/k3s\ * | kubectl:*) echo "${0##*/} $*" ;;
  *) exit 1 ;; # sudo doesn't look where k3s is, so it needs the path.
esac
