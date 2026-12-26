#!/usr/bin/env bash
# Functions for the hosted installer test.
set -euo pipefail
# The hosted test sets these before calling the functions.
declare SITE_NAMESPACE REFRESH_ROOT
end_certificate() { # Let the index run with a certificate that has ended.
  local private=$REFRESH_ROOT/private secret
  secret=$(value .inputs.catalogTLS)
  openssl req -new -key "$private/index/node-key.pem" -subj /CN=opensearch-search \
    -addext 'subjectAltName=DNS:opensearch-search,IP:127.0.0.1' |
    openssl x509 -req -copy_extensions copy -CA "$private/index-ca/root-ca.pem" \
      -CAkey "$private/index-ca/root-ca-key.pem" -set_serial 1 -days -1 -out "$HOME/ended.pem"
  openssl x509 -in "$HOME/ended.pem" -noout -enddate
  never openssl x509 -in "$HOME/ended.pem" -noout -checkend 0
  cat "$HOME/ended.pem" > "$private/index/node.pem"
  kubectl --namespace "$SITE_NAMESPACE" get secret "$secret" --output json |
    jq --rawfile pem "$HOME/ended.pem" --rawfile key "$private/index/node-key.pem" \
      '.data += ({"node.pem": $pem, "node-key.pem": $key} | map_values(@base64)) |
        del(.metadata.uid, .metadata.resourceVersion)' |
    kubectl replace --force -f -
  # Kubernetes keeps the old Secret, which can't change, until it starts again.
  sudo systemctl restart k3s
  timeout 120 bash -c 'until kubectl get --raw /readyz; do sleep 2; done'
  kubectl --namespace "$SITE_NAMESPACE" delete pod opensearch-search-0
  kubectl --namespace "$SITE_NAMESPACE" wait pod/opensearch-search-0 \
    --for=create --timeout=60s
  kubectl --namespace "$SITE_NAMESPACE" wait pod/opensearch-search-0 \
    --for=jsonpath='{.status.phase}'=Running --timeout=120s
  kubectl --namespace "$SITE_NAMESPACE" exec opensearch-search-0 -- \
    cat /usr/share/opensearch/config/node.pem | cmp - "$HOME/ended.pem"
  never index_ready 90s
}

by_hand() { # The page for a site with the nightly refresh, where install only stops
  names
  end_certificate
  follow 'Replace an ended certificate of the index' certificates.md
  index_ready 10s
}

too_late() { # The certificate of the index has ended, and the same command helps.
  names
  end_certificate
  # The site stays as it is while the next version can't start.
  touch "$HOME/depositarAI/changed"
  refused 'the release failed' "$HOME/my-site/site.yaml"
  kubectl --namespace "$SITE_NAMESPACE" get deployment/web statefulset/opensearch-search
  rm "$HOME/depositarAI/changed"
  follow 'Start the installation' | tee "$HOME/too_late.log"
  grep '^Removing the programs' "$HOME/too_late.log"
  # The vectors were there all the time.
  never grep '^Computing' "$HOME/too_late.log"
  search
}

kubeconfig_end() {
  kubectl config view --raw --output 'jsonpath={.users[0].user.client-certificate-data}' |
    base64 -d | openssl x509 -noout -enddate
}

renew() { # The certificates of Kubernetes too, long before they end
  local after before
  names
  before=$(kubeconfig_end)
  follow 'Renew the certificates' update-the-site.md
  after=$(kubeconfig_end)
  echo "$before, and now $after"
  [[ $before != "$after" ]]
  sudo k3s certificate check --output table
  search
}
