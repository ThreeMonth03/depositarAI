#!/bin/sh
set -eu

apt_update() {
    apt-get -o APT::Update::Error-Mode=any "$@" update
}

apt_install() {
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$@"
}

install_ci() {
    snapshot=${1#snapshot=}
    shift
    ca=
    for spec; do
        case "$spec" in
            ca-certificates=*) ca=$spec ;;
            *) ;;
        esac
    done
    test -n "$ca"
    sed -Ei "s|https?://[^ ]+/ubuntu/?|https://snapshot.ubuntu.com/ubuntu/$snapshot/|g" \
        /etc/apt/sources.list.d/ubuntu.sources
    # APT verifies the signed snapshot indexes while bootstrapping the CA bundle.
    apt_update -o Acquire::Check-Valid-Until=false \
        -o Acquire::https::snapshot.ubuntu.com::Verify-Peer=false
    apt_install -o Acquire::https::snapshot.ubuntu.com::Verify-Peer=false "$ca"
    apt_install "$@"
}

read_floor() {
    package=${1%%>=*}
    minimum=${1#*>=}
    installed=$(dpkg-query -W -f='${Version}' "$package")
}

apt_patch() {
    # Replace consumed specs with the names of packages needing upgrades.
    for spec; do
        shift
        read_floor "$spec"
        if ! dpkg --compare-versions "$installed" ge "$minimum"; then
            set -- "$@" "$package"
        fi
    done
    if [ "$#" -gt 0 ]; then
        apt_update
        apt_install --only-upgrade "$@"
    fi
    while IFS= read -r spec; do
        read_floor "$spec"
        if ! dpkg --compare-versions "$installed" ge "$minimum"; then
            printf 'Package %s did not reach security floor %s\n' "$package" "$minimum" >&2
            exit 1
        fi
    done <<EOF
$entries
EOF
}

manifest=$1
profile=$2
entries=$(awk -v section="[$profile]" '
    $0 == section { selected = 1; next }
    /^\[/ { selected = 0 }
    selected && NF && !/^#/ { print }
' "$manifest")
test -n "$entries"
set --
while IFS= read -r entry; do
    set -- "$@" "$entry"
done <<EOF
$entries
EOF

case "$profile" in
    ci) install_ci "$@" ;;
    runtime) apt_patch "$@" ;;
    redis|nginx) exec apk add --no-cache "$@" ;;
    *) printf 'Unknown OS package profile: %s\n' "$profile" >&2; exit 2 ;;
esac
rm -rf /var/lib/apt/lists/*
