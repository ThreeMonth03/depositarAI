{{- define "observability.name" -}}
{{- printf "%s-obs" (.Release.Name | trunc 43 | trimSuffix "-") -}}
{{- end -}}

{{- define "observability.selector" -}}
app.kubernetes.io/name: depositarai-observability
app.kubernetes.io/instance: {{ . -}}
{{- end -}}

{{- define "observability.check" -}}
{{- if not (kindIs "bool" .Values.collectLogs) -}}
  {{- fail "collectLogs must be a boolean" -}}
{{- end -}}
{{- if and (not .Values.collectLogs) .Values.grafana.alertRulesConfigMap -}}
  {{- fail "the provisioned Grafana alerts require log collection" -}}
{{- end -}}
{{- if not .Values.grafana.credentialsSecret -}}
  {{- fail "an existing Grafana credentials secret is required" -}}
{{- end -}}
{{- range $image := .Values.images -}}
  {{- if not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" (toString $image)) -}}
    {{- fail "observability images require immutable references" -}}
  {{- end -}}
{{- end -}}
{{- if .Values.collectLogs -}}
{{- if not (regexMatch "^[a-f0-9]{64}$" (toString .Values.geoip.sha256)) -}}
  {{- fail "geoip.sha256 must be a SHA-256 digest" -}}
{{- end -}}
{{- if not (regexMatch "^[0-9]{4}-(0[1-9]|1[0-2])$" (toString .Values.geoip.edition)) -}}
  {{- fail "geoip.edition must be a year and month" -}}
{{- end -}}
{{- end -}}
{{- $layers := dict "metrics" .Values.metrics "grafana" .Values.grafana -}}
{{- if .Values.collectLogs -}}
  {{- $_ := set $layers "qa" .Values.qa -}}
  {{- $_ := set $layers "access" .Values.access -}}
{{- end -}}
{{- range $layer, $config := $layers -}}
  {{- if or (not (regexMatch "^[1-9][0-9]{0,3}$" (toString $config.quotaGiB))) (lt (int $config.quotaGiB) 2) -}}
    {{- fail (printf "%s.quotaGiB must be an integer from 2 to 9999" $layer) -}}
  {{- end -}}
  {{- if eq $layer "grafana" -}}
    {{- continue -}}
  {{- end -}}
  {{- if not (regexMatch "^(0|[1-9][0-9]{0,4})$" (toString $config.retentionDays)) -}}
    {{- fail (printf "%s.retentionDays must be an integer" $layer) -}}
  {{- end -}}
  {{- if ne $layer "metrics" -}}
    {{- $rate := float64 $config.ingestionMiBPerSecond -}}
    {{- $daily := mulf $rate 86400 -}}
    {{- $reserve := mulf (float64 $config.quotaGiB) 1024 0.4 -}}
    {{- if or (lt (int $config.retentionDays) 1) (le $rate 0.0) (gt $daily $reserve) -}}
      {{- fail (printf "%s requires at least one day of retention and a daily ingestion budget under 40 percent of its volume" $layer) -}}
    {{- end -}}
  {{- end -}}
{{- end -}}
{{- end -}}

{{- define "observability.security" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities: {drop: [ALL]}
{{- end -}}
