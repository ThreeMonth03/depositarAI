# shellcheck shell=bash
# $state says whether the namespace exists, or whether nobody can tell.
helm() { :; }
kubectl() {
  if [[ $1 == get ]]; then
    [[ ${state:?} != failed ]] || return 1
    if [[ $state == existing ]]; then echo namespace/fixture; fi
  elif [[ $1 == label ]]; then
    [[ $state == existing ]] || return 1
    echo label
  fi
}
sudo() { echo folder; }
install() { echo mark; }
