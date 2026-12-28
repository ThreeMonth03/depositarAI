#!/bin/bash
# Stands in for kubectl while a test follows the monitoring page.
case $* in
  *port-forward*"${TAKEN-none}")
    echo 'address already in use'; exit 1
    ;;
  *port-forward*)
    echo $$ >> "$HOME/open"
    echo "Forwarding from 127.0.0.1:${*: -1} -> ${*: -1}"
    exec sleep 30
    ;;
  *) echo '{"serverVersion": {"gitVersion": "v1.36.7"}}' ;;
esac
