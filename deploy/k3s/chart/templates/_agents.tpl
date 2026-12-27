{{/*
Give the files of the agents and the keys of their services to the search API,
and the settings file to the website. Without agents, both stay as they are.
Without an answer model only search steps run, so the website names no agent.
*/}}
{{- define "depositarai.placeAgents" -}}
{{- if .Values.inputs.agents -}}
{{- $api := get .contracts "conversation-api" -}}
{{- $file := "/run/agents/extensions.json" -}}
{{- $_ := set $api.env "SEARCH_API_EXTENSIONS_FILE" $file -}}
{{- $_ := set $api.mounts "agents" "/run/agents" -}}
{{- if .Values.models.answer -}}
{{- $web := get .contracts "web" -}}
{{- $_ := set $web.env "WEB_EXTENSIONS_FILE" $file -}}
{{- $_ := set $web.mounts "agents" (dict "extensions.json" $file) -}}
{{- end -}}
{{- $keys := dict -}}
{{- range $name, $service := .Values.agents.services -}}
{{- if $service.keySecret -}}
{{- $_ := set $keys $name (printf "/run/secrets/%s_service_key" $name) -}}
{{- end -}}
{{- end -}}
{{- if $keys -}}
{{- $_ := set $api "privateInputs" (append $api.privateInputs "serviceKeys") -}}
{{- $_ := set $api.mounts "serviceKeys" $keys -}}
{{- end -}}
{{- end -}}
{{- end -}}
