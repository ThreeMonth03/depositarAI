#!/usr/bin/env bash
# Install the CLI alone or configure the disposable public-entry test runner.
set -euo pipefail
# shellcheck source=scripts/ci/install/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

mode=${2:---host}
case "$mode" in
  --host) [[ "${RUNNER_ENVIRONMENT:-}" == github-hosted ]] ;;
  --cli-only) ;;
  *)
    echo 'Expected --host or --cli-only.' >&2; exit 2
    ;;
esac
prepare_download "$1"
download_verified "$docker_cli_url" "$docker_cli_sha256" "$scratch/cli.deb"
if [[ "$mode" == --cli-only ]]; then
  dpkg -x "$scratch/cli.deb" "$scratch/cli"
  install -m 0755 -- "$scratch/cli/usr/bin/docker" "$destination/"
  printf 'PATH=%s\n' "$destination"
  exit 0
fi
download_verified "$containerd_url" "$containerd_sha256" "$scratch/containerd.deb"
download_verified "$engine_url" "$engine_sha256" "$scratch/engine.deb"

# Install on the system socket used by the isolated gateway's Docker client.
# Stop the preinstalled engine first: newer runner images ship a different
# containerd, and starting Docker before the pinned containerd is ready fails.
sudo systemctl stop docker.socket docker.service containerd.service
sudo dpkg -i "$scratch/containerd.deb" "$scratch/cli.deb" "$scratch/engine.deb"
sudo systemctl daemon-reload
sudo systemctl restart containerd.service
for attempt in 1 2 3; do
  # Package scripts can restart Docker several times while containerd is
  # replaced. Clear systemd's start-limit state before each attempt.
  sudo systemctl reset-failed docker.socket docker.service || true
  if sudo systemctl restart docker.service; then
    break
  fi
  if [[ "$attempt" == 3 ]]; then
    sudo systemctl --no-pager status containerd.service docker.service || true
    sudo journalctl --no-pager -n 80 -u containerd.service -u docker.service || true
    exit 1
  fi
  sleep "$((attempt * 3))"
done
actual_version="$(docker -H unix:///var/run/docker.sock version --format '{{.Server.Version}}')"
printf 'Docker Engine server %s\n' "$actual_version" >&2
test "$actual_version" = "$engine_version"
