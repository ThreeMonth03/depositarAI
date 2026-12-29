#!/usr/bin/env bash
# Install the monitoring as its page says, first with the chart of an earlier version.
set -euo pipefail
# The hosted test and the page set these before the functions use them.
declare checkout OBS_NAMESPACE OBS_RELEASE OBS_SITE_VALUES prometheus_way grafana_way
monitoring_page() {
  follow "$1" monitoring.md "${2:-1}"
}

earlier_chart() { # Save the newest released chart that isn't the one under test.
  local version chart=(deploy/charts/observability deploy/k3s/values-metrics.yaml)
  cd "$checkout"
  for version in $(git tag --list 'v*' --sort=-version:refname) \
    $(git log --first-parent --format=%H origin/main -- "${chart[@]}"); do
    if ! git diff --quiet "$version" HEAD -- "${chart[@]}"; then
      git log -1 --format='The monitoring starts with the chart of %h, "%s".' "$version"
      mkdir "$1"
      git archive "$version" "${chart[@]}" | tar -x -C "$1"
      return
    fi
  done
  echo 'No version has another chart.' >&2
  return 1
}

has_port() { # Wait until this process of kubectl says that it has the port.
  until grep -qF "Forwarding from 127.0.0.1:$1 ->" "$HOME/ways"; do
    kill -0 "$2"
    sleep 1
  done
}

close_ways() {
  local status
  set +e
  cat "$HOME/ways"
  monitoring_page 'See that it works' 4
  status=$?
  wait "$prometheus_way" "$grafana_way"
  set -e
  return "$status"
}

alarm() ( # See that every target is up, every alarm is there and one is in this state.
  since=$(date +%s)
  if [[ $1 == inactive ]]; then
    monitoring_page 'See that it works' 3 | grep -F '"status": "checked"'
  fi
  helm get manifest "$OBS_RELEASE" --namespace "$OBS_NAMESPACE" > "$HOME/monitoring.yaml"
  monitoring_page 'See that it works' > "$HOME/ways" 2>&1
  trap close_ways EXIT
  has_port 9090 "$prometheus_way"
  has_port 3000 "$grafana_way"
  monitoring_page 'See that it works' 2 | ours monitoring "$HOME/monitoring.yaml" "$1" "$since"
)

kept() { # An update keeps the settings and the disks.
  helm get values "$OBS_RELEASE" --namespace "$OBS_NAMESPACE"
  kubectl --namespace "$OBS_NAMESPACE" get pvc --output json |
    jq --compact-output '.items[] | [.metadata.uid, .spec.volumeName, .status.phase]'
}

monitoring_logs() { # The page prints them for a Pod that doesn't start. Leave out the password.
  local password
  password=$(monitoring_page 'See that it works' 2 | tail -n 1)
  kubectl --namespace "$OBS_NAMESPACE" get pods --output wide
  monitoring_page '5. Install it' 2 | sed "s/$password/PASSWORD/g"
}

monitoring_before() {
  names
  monitoring_page 'Monitor a small site'
  earlier_chart "$HOME/earlier"
  cd "$HOME/depositarAI"
  monitoring_page '1. Let it read the numbers'
  ours page '1. Let it read the numbers' monitoring.md 1 yaml >> "$HOME/my-site/site.yaml"
  follow 'Start the installation'
  monitoring_page '2. Make a password for Grafana'
  monitoring_page '3. Give each program a disk of its own'
  trap monitoring_logs EXIT
  cd "$HOME/earlier"
  monitoring_page '4. Get the images'
  monitoring_page '5. Install it'
  alarm firing
  kept > "$HOME/kept"
}

monitoring() {
  names
  monitoring_page 'Monitor a small site'
  trap monitoring_logs EXIT
  # Somebody can have lost the file with the settings.
  mv "$OBS_SITE_VALUES" "$HOME/lost.yaml"
  cd "$HOME/depositarAI"
  monitoring_page 'Update it'
  alarm firing
  # The first revision worked, so its number on the page is the right one.
  monitoring_page 'Update it' 2
  monitoring_page 'Update it' 3
  monitoring_page 'Update it'
  alarm inactive
  kept | diff "$HOME/kept" -
}

monitoring_off() { # The site is removed later, and its test expects no volume.
  local part
  names
  monitoring_page 'Monitor a small site'
  helm uninstall "$OBS_RELEASE" --namespace "$OBS_NAMESPACE" --wait
  kubectl delete namespace "$OBS_NAMESPACE" --timeout=90s
  for part in metrics grafana; do
    kubectl delete pv "$OBS_RELEASE-obs-$part"
    sudo umount "/srv/monitoring/$part"
  done
}
