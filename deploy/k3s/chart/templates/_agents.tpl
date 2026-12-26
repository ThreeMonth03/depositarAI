{{/*
Give the files of the agents and the keys of their services to the search API,
and the settings file to the website. Without agents, both stay as they are.
*/}}
{{- define "depositarai.placeAgents" -}}
{{- if .Values.inputs.agents -}}
{{- $api := get .contracts "conversation-api" -}}
{{- $web := get .contracts "web" -}}
{{- $file := "/run/agents/extensions.json" -}}
{{- $_ := set $api.env "SEARCH_API_EXTENSIONS_FILE" $file -}}
{{- $_ := set $web.env "WEB_EXTENSIONS_FILE" $file -}}
{{- $_ := set $api.mounts "agents" "/run/agents" -}}
{{- $_ := set $web.mounts "agents" (dict "extensions.json" $file) -}}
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
