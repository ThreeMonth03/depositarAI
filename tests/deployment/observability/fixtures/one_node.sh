# shellcheck shell=bash
# Stands in for kubectl and sudo: print the volumes, or name the only node.
sudo() { :; }
kubectl() {
  if [[ $1 == apply ]]; then
    echo ---
    cat
  else
    echo '{"items": [{"metadata": {"labels":
      {"kubernetes.io/hostname": "example"}}}]}'
  fi
}
