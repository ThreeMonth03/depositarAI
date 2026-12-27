# shellcheck shell=bash
# $VOLUME is the folder of the volume, or empty if Kubernetes names none.
export SITE_NAMESPACE=fixture
kubectl() {
  case "$*" in
    '--namespace fixture scale statefulset/quota-redis --replicas='*)
      local replicas=${*: -1}
      echo "scale ${replicas##*=}"
      ;;
    '--namespace fixture wait --for=delete pod/quota-redis-0 '*) echo deleted ;;
    '--namespace fixture get pvc/data-quota-quota-redis-0 '*) echo fixture-quota ;;
    'get pv/fixture-quota '*) echo "${VOLUME-}" ;;
    *) return 1 ;;
  esac
}
sudo() { "$@"; }
