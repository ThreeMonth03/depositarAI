#!/usr/bin/env bash
# Match the public-entry test station on disposable GitHub-hosted jobs.
set -euo pipefail

[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_OS:-}" == Linux && "${RUNNER_ARCH:-}" == X64 ]]
[[ -n "${RUNNER_TEMP:-}" && -d "$RUNNER_TEMP" ]]
packages="$(mktemp -d "$RUNNER_TEMP/depositar-engine.XXXXXX")"
readonly pool=https://download.docker.com/linux/ubuntu/dists/noble/pool/stable/amd64
readonly engine_version=29.7.2
readonly suffix='-1~ubuntu.24.04~noble_amd64.deb'

download() {
  local package="$1" digest="$2"
  curl --fail --silent --show-error --location --proto '=https' \
    --proto-redir '=https' --max-time 120 --retry 3 \
    --output "$packages/$package" "$pool/$package"
  printf '%s  %s\n' "$digest" "$packages/$package" | sha256sum --check
}

# https://download.docker.com/linux/ubuntu/dists/noble/stable/binary-amd64/Packages.gz
download "containerd.io_2.2.6${suffix}" ad9d5ed46615d5adf0fab492101996a395776f0f15fdc37ff425c59d5c4dca02
download "docker-ce-cli_${engine_version}${suffix}" 920a5fa031f33f2dd5b56b4a9bc4c725bc9549d6007004a6610a469873ec69fe
download "docker-ce_${engine_version}${suffix}" 8243f97d569a0fa33ea32417e399e9f524e7d75d3898fa9d24e0eadaa486af68

# Install on the system socket used by the isolated gateway's Docker client.
sudo dpkg -i "$packages"/containerd.io_*.deb "$packages"/docker-ce-cli_*.deb "$packages"/docker-ce_*.deb
sudo systemctl restart docker
actual_version="$(docker -H unix:///var/run/docker.sock version --format '{{.Server.Version}}')"
printf 'Docker Engine server %s\n' "$actual_version"
test "$actual_version" = "$engine_version"
