{{- define "observability.name" -}}
{{- printf "%s-obs" (.Release.Name | trunc 43 | trimSuffix "-") -}}
{{- end -}}

{{- define "observability.podSecurity" -}}
securityContext:
  runAsNonRoot: true
  runAsUser: 65532
  runAsGroup: 65532
  fsGroup: 65532
  {{ if semverCompare ">=1.35.0-0" .Capabilities.KubeVersion.Version }}supplementalGroupsPolicy: Strict{{ end }}
  seccompProfile: {type: RuntimeDefault}
{{- end -}}

{{- define "observability.apiIdentity" -}}
- serviceAccountToken: {path: token, expirationSeconds: 3600}
- configMap:
    name: kube-root-ca.crt
    items: [{key: ca.crt, path: ca.crt}]
{{- end -}}

{{- define "observability.selector" -}}
app.kubernetes.io/name: depositarai-observability
app.kubernetes.io/instance: {{ . | quote -}}
{{- end -}}

{{- define "observability.questionLogs" -}}
{{- $logs := dict "retentionDays" 365 "quotaGiB" 24 "ingestionMiBPerSecond" 0.1 -}}
{{- $given := .Values.questionLogs | default dict -}}
{{- /* Remove after 2027-03-31, with qa: Helm merges chart defaults before rendering. */}}
{{- range $key, $value := .Values.qa -}}
  {{- if not (hasKey $logs $key) -}}
    {{- fail "unknown setting below qa" -}}
  {{- end -}}
  {{- if and (hasKey $given $key) (ne (toJson (get $given $key)) (toJson $value)) -}}
    {{- fail (printf "qa.%s and questionLogs.%s disagree" $key $key) -}}
  {{- end -}}
  {{- $_ := set $logs $key $value -}}
{{- end -}}
{{- $_ := mergeOverwrite $logs $given -}}
{{- toJson $logs -}}
{{- end -}}

{{- define "observability.scrapeSearchApi" -}}
{{- $scrape := .Values.scrapeSearchApi -}}
{{- /* Remove after 2027-03-31: older monitoring values use these names. */}}
{{- range $old := list "scrapeWithdrawals" "scrapeEligibility" -}}
  {{- $value := index $.Values $old -}}
  {{- if ne $value nil -}}
    {{- if and (ne $scrape nil) (ne (toJson $scrape) (toJson $value)) -}}
      {{- fail (printf "%s and scrapeSearchApi disagree. Clear the old name: set %s: null" $old $old) -}}
    {{- end -}}
    {{- $scrape = $value -}}
  {{- end -}}
{{- end -}}
{{- if and (ne $scrape nil) (not (kindIs "bool" $scrape)) -}}
  {{- fail "scrapeSearchApi must be a boolean" -}}
{{- end -}}
{{- if $scrape }}true{{ end -}}
{{- end -}}

{{- define "observability.check" -}}
{{- if or (not (kindIs "bool" .Values.collectCountry)) (and .Values.collectCountry (not .Values.collectLogs)) -}}
  {{- fail "collectCountry must be a boolean and requires log collection" -}}
{{- end -}}
{{- if not (kindIs "bool" .Values.collectLogs) -}}
  {{- fail "collectLogs must be a boolean" -}}
{{- end -}}
{{- if and (include "observability.scrapeSearchApi" .) .Values.grafana.alertRulesConfigMap -}}
  {{- fail "scrapeSearchApi requires the bundled Grafana rule mount" -}}
{{- end -}}
{{- if .Values.imageFilesystem -}}
  {{- fail "Remove imageFilesystem and set up the depositar-disk timer" -}}
{{- end -}}
{{- if not (kindIs "bool" .Values.grafana.provisionAbuseAlerts) -}}
  {{- fail "grafana.provisionAbuseAlerts must be a boolean" -}}
{{- end -}}
{{- if and .Values.grafana.provisionAbuseAlerts .Values.grafana.alertRulesConfigMap -}}
  {{- fail "select bundled Grafana abuse rules or an external rules ConfigMap" -}}
{{- end -}}
{{- if and (not .Values.collectLogs) (or .Values.grafana.provisionAbuseAlerts .Values.grafana.alertRulesConfigMap) -}}
  {{- fail "the provisioned Grafana alerts require log collection" -}}
{{- end -}}
{{- $site := .Values.productNamespace -}}
{{- $dnsLabel := "^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$" -}}
{{- if or (not (kindIs "string" $site)) (not (regexMatch $dnsLabel $site)) -}}
  {{- fail "Set productNamespace to the site namespace." -}}
{{- end -}}
{{- if not .Values.grafana.credentialsSecret -}}
  {{- fail "an existing Grafana credentials secret is required" -}}
{{- end -}}
{{- range $image := .Values.images -}}
  {{- if not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" (toString $image)) -}}
    {{- fail "observability images require immutable references" -}}
  {{- end -}}
{{- end -}}
{{- $octet := "(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])" -}}
{{- $address := toString .Values.apiServer.address -}}
{{- $ipv4Host := printf "^%s\\.%s\\.%s\\.%s$" $octet $octet $octet $octet -}}
{{- $excludedPrefix := "^(0|127|169\\.254|22[4-9]|23[0-9]|24[0-9]|25[0-5])\\." -}}
{{- $checks := .Values.grafana.healthchecks -}}
{{- if $checks.secret -}}
  {{- if .Values.grafana.alertRulesConfigMap -}}
    {{- fail "grafana.healthchecks.secret requires the bundled Grafana rule mount" -}}
  {{- end -}}
  {{- if not $checks.addresses -}}
    {{- fail "grafana.healthchecks.addresses must list the addresses of hc-ping.com" -}}
  {{- end -}}
  {{- range $checks.addresses -}}
    {{- if or (not (regexMatch $ipv4Host (toString .))) (regexMatch $excludedPrefix (toString .)) -}}
      {{- fail "each address in grafana.healthchecks.addresses must be one unicast IPv4 host" -}}
    {{- end -}}
  {{- end -}}
{{- end -}}
{{- $health := .Values.productHealth -}}
{{- if or (not (kindIs "slice" $health.secretNames)) (not (kindIs "slice" $health.edgeTargets)) -}}
  {{- fail "productHealth.secretNames and productHealth.edgeTargets must be lists" -}}
{{- end -}}
{{- if and $health.edgeTargets (not $health.secretNames) -}}
  {{- fail "edgeTargets require the product Secret inventory" -}}
{{- end -}}
{{- if $health.secretNames -}}
{{- if or (not .Values.collectLogs) .Values.grafana.alertRulesConfigMap -}}
  {{- fail "productHealth requires log collection and the bundled Grafana rule mount" -}}
{{- end -}}
{{- $label := "[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?" -}}
{{- $dnsName := printf "^%s(\\.%s)*$" $label $label -}}
{{- $names := dict -}}
{{- range $name := $health.secretNames -}}
  {{- if or (not (kindIs "string" $name)) (gt (len (toString $name)) 253) (not (regexMatch $dnsName (toString $name))) (hasKey $names (toString $name)) -}}
    {{- fail "productHealth.secretNames must contain unique Kubernetes Secret names" -}}
  {{- end -}}
  {{- $_ := set $names $name true -}}
{{- end -}}
{{- $targets := dict -}}
{{- range $target := $health.edgeTargets -}}
  {{- if not (kindIs "map" $target) -}}
    {{- fail "each productHealth.edgeTargets entry must be a map" -}}
  {{- end -}}
  {{- if or (not (kindIs "string" $target.name)) (not (regexMatch (printf "^%s$" $label) (toString $target.name))) (hasKey $targets (toString $target.name)) -}}
    {{- fail "productHealth.edgeTargets must have unique DNS label names" -}}
  {{- end -}}
  {{- if or (not (regexMatch $ipv4Host (toString $target.address))) (regexMatch $excludedPrefix (toString $target.address)) -}}
    {{- fail "each productHealth edge address must be one unicast IPv4 host" -}}
  {{- end -}}
  {{- if or (not (regexMatch "^[1-9][0-9]{0,4}$" (toString $target.port))) (gt (int $target.port) 65535) -}}
    {{- fail "each productHealth edge port must be valid" -}}
  {{- end -}}
  {{- if or (not (kindIs "string" $target.serverName)) (gt (len (toString $target.serverName)) 253) (not (regexMatch $dnsName (toString $target.serverName))) -}}
    {{- fail "each productHealth edge serverName must be a DNS name" -}}
  {{- end -}}
  {{- $_ := set $targets $target.name true -}}
{{- end -}}
{{- end -}}
{{- if .Values.collectLogs -}}
{{- if or (not (regexMatch $ipv4Host $address)) (regexMatch $excludedPrefix $address) -}}
  {{- fail "apiServer.address must be the single-node k3s API backend address (one unicast IPv4 host)" -}}
{{- end -}}
{{- $port := .Values.apiServer.port -}}
{{- if or (not (regexMatch "^[1-9][0-9]{0,4}$" (toString $port))) (gt (int $port) 65535) -}}
  {{- fail "apiServer.port must be the Kubernetes Service backend port" -}}
{{- end -}}
{{- end -}}
{{- if .Values.collectCountry -}}
{{- if not .Values.geoip.claimName -}}
  {{- fail "geoip.claimName must name the claim with the table of countries" -}}
{{- end -}}
{{- if not (regexMatch "^[a-f0-9]{64}$" (toString .Values.geoip.sha256)) -}}
  {{- fail "geoip.sha256 must be a SHA-256 digest" -}}
{{- end -}}
{{- if not (regexMatch "^[0-9]{4}-(0[1-9]|1[0-2])$" (toString .Values.geoip.edition)) -}}
  {{- fail "geoip.edition must be a year and month" -}}
{{- end -}}
{{- end -}}
{{- $questions := include "observability.questionLogs" . | fromJson -}}
{{- $limits := dict "metrics" 395 "questionLogs" 365 "access" 180 -}}
{{- range $layer, $limit := $limits -}}
  {{- $days := (ternary $questions (get $.Values $layer) (eq $layer "questionLogs")).retentionDays -}}
  {{- if or (not (regexMatch "^[1-9][0-9]{0,2}$" (toString $days))) (gt (int $days) $limit) -}}
    {{- fail (printf "%s.retentionDays must be an integer from 1 to %d" $layer $limit) -}}
  {{- end -}}
{{- end -}}
{{- $layers := dict "metrics" .Values.metrics "grafana" .Values.grafana -}}
{{- if .Values.collectLogs -}}
  {{- $_ := set $layers "questionLogs" $questions -}}
  {{- $_ := set $layers "access" .Values.access -}}
{{- end -}}
{{- range $layer, $config := $layers -}}
  {{- if or (not (regexMatch "^[1-9][0-9]{0,3}$" (toString $config.quotaGiB))) (lt (int $config.quotaGiB) 2) -}}
    {{- fail (printf "%s.quotaGiB must be an integer from 2 to 9999" $layer) -}}
  {{- end -}}
  {{- if eq $layer "grafana" -}}
    {{- continue -}}
  {{- end -}}
  {{- if ne $layer "metrics" -}}
    {{- $rate := float64 $config.ingestionMiBPerSecond -}}
    {{- $daily := mulf $rate 86400 -}}
    {{- $reserve := mulf (float64 $config.quotaGiB) 1024 0.4 -}}
    {{- if or (le $rate 0.0) (gt $daily $reserve) -}}
      {{- fail (printf "%s requires a daily ingestion budget greater than zero and at most 40 percent of its volume" $layer) -}}
    {{- end -}}
  {{- end -}}
{{- end -}}
{{- end -}}

{{- define "observability.security" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities: {drop: [ALL]}
{{- end -}}

{{- define "observability.productPeer" -}}
{{- /* Older sites keep the second name, as in productPodSelector. */ -}}
- namespaceSelector:
    matchLabels:
      kubernetes.io/metadata.name: {{ .root.Values.productNamespace | quote }}
  podSelector:
    matchLabels:
      app.kubernetes.io/component: {{ .component }}
    matchExpressions:
      - key: app.kubernetes.io/name
        operator: In
        values: [depositarai, depositarai-shadow]
{{- end -}}

{{- define "observability.apiServerEgress" -}}
- to:
    - ipBlock:
        cidr: {{ printf "%s/32" .Values.apiServer.address | quote }}
  ports:
    - {port: {{ int .Values.apiServer.port }}, protocol: TCP}
{{- end -}}
