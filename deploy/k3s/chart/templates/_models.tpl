{{/* Refuse settings in "models" that can't work together. */}}
{{- define "shadow.checkModels" -}}
{{- $models := .Values.models -}}
{{- range $role := list "answer" "scope" "summary" -}}
{{- with $model := get $models $role -}}
{{- if eq $model.api "openai" -}}
{{- range $name := list "address" "model" "provider" -}}
{{- if not (get $model $name) -}}
{{- fail (printf "models.%s: api openai needs address, model and provider, but %s is empty" $role $name) -}}
{{- end -}}
{{- end -}}
{{- else -}}
{{- range $name := list "model" "effort" "keySecret" "provider" -}}
{{- if get $model $name -}}
{{- fail (printf "models.%s.%s works only with api openai, because Ollama runs our own model" $role $name) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $named := "" -}}
{{- $counted := "" -}}
{{- range $role, $model := $models -}}
{{- $device := toString (get $model "device") -}}
{{- if and (eq $role "reranker") (not $model.enabled) -}}
{{- if or $model.address $device -}}
{{- fail "models.reranker is off, so it can't have an address or a device" -}}
{{- end -}}
{{- else if get $model "use" -}}
{{- range $name, $value := omit $model "use" -}}
{{- if and $value (or (ne $name "api") (ne $value "ollama")) -}}
{{- fail (printf "models.%s uses the answer model, so leave out %s" $role $name) -}}
{{- end -}}
{{- end -}}
{{- else if $model.address -}}
{{- if $device -}}
{{- fail (printf "models.%s has an address and a device, but the chart starts no model that has an address" $role) -}}
{{- end -}}
{{- $near := include "shadow.nearAddress" $model.address -}}
{{- if and (hasPrefix "http://" $model.address) (not $near) -}}
{{- fail (printf "models.%s.address needs https://, or the private IP address or <service>.<namespace>.svc of a service that you run yourself" $role) -}}
{{- end -}}
{{- if and (ne $model.api "openai") (not $near) -}}
{{- fail (printf "models.%s.address must be a private IP address or <service>.<namespace>.svc, because this service asks nobody for a key" $role) -}}
{{- end -}}
{{- if and (eq (get $model "provider") "own") (not $near) -}}
{{- fail (printf "models.%s.provider can't be own, because its address isn't a private IP address or <service>.<namespace>.svc. Name who runs the service" $role) -}}
{{- end -}}
{{- else if and (eq $role "reranker") (contains "," $device) -}}
{{- fail (printf "models.reranker.device can't be %s, because the reranker runs on exactly one card" $device) -}}
{{- else if and $device (ne $device "cpu") -}}
{{- $named = $role -}}
{{- else if and (not $device) (ne $role "embedding") -}}
{{- $counted = $role -}}
{{- end -}}
{{- end -}}
{{- if and $named $counted -}}
{{- fail (printf "models.%s.device names cards, so models.%s.device can't be empty: Kubernetes would choose a card for it and doesn't know which ones are named" $named $counted) -}}
{{- end -}}
{{- end -}}

{{/* "IPv4" for a private IPv4 address, the namespace for a Service, else nothing */}}
{{- define "shadow.nearAddress" -}}
{{- $host := regexReplaceAll ":[0-9]+$" (get (urlParse .) "host") "" -}}
{{- if regexMatch "^(10(\\.[0-9]{1,3}){3}|172\\.(1[6-9]|2[0-9]|3[01])(\\.[0-9]{1,3}){2}|192\\.168(\\.[0-9]{1,3}){2})$" $host -}}
IPv4
{{- else if regexMatch "^[a-z0-9-]+\\.[a-z0-9-]+\\.svc(\\.cluster\\.local)?$" $host -}}
{{- index (splitList "." $host) 1 -}}
{{- end -}}
{{- end -}}

{{/*
Change the contracts of the containers and the list of Pods as "models" says.
Without a setting, both stay as they are.
*/}}
{{- define "shadow.placeModels" -}}
{{- $groups := .groups -}}
{{- $contracts := .contracts -}}
{{- $api := get $contracts "conversation-api" -}}
{{- $web := get $contracts "web" -}}
{{- $containers := dict "answer" "answer-model" "scope" "scope-model" "reranker" "reranker" "embedding" "filtered-embedding" -}}
{{- range $role, $model := .models -}}
{{- $container := get $containers $role -}}
{{- $contract := get $contracts $container -}}
{{- $device := toString (get $model "device") -}}
{{- if and (eq $role "reranker") (not $model.enabled) -}}
{{- $_ := unset $groups $container -}}
{{- $_ := set $api.env "SEARCH_API_RERANK_ENABLED" "0" -}}
{{- else if or $model.address (get $model "use") -}}
{{- $_ := unset $groups $container -}}
{{- else if $device -}}
{{- $_ := set $contract "recreate" (or (hasKey $contract "gpu") (ne $device "cpu")) -}}
{{- $_ := unset $contract "gpu" -}}
{{- if ne $device "cpu" -}}
{{- $_ := set $contract "cards" $device -}}
{{- $_ := unset $contract.env "CUDA_VISIBLE_DEVICES" -}}
{{- else if eq $role "reranker" -}}
{{- $_ := set $contract "threadsAsLimit" true -}}
{{- range $program := list $contract $api -}}
{{- $_ := set $program.env "RERANKER_DEVICE" $device -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- range $name := list "use" "api" "address" "model" "effort" -}}
{{- $value := get $model $name -}}
{{- if and $value (or (ne $name "api") (ne $value "ollama")) -}}
{{- $_ := set $api.env (printf "SEARCH_API_%s_%s" (upper $role) (upper $name)) $value -}}
{{- end -}}
{{- end -}}
{{- if eq $role "summary" -}}
{{- $_ := set $web.env "WEB_SUMMARY_PROVIDER" "{{ .Values.models.summary.provider }}" -}}
{{- end -}}
{{- if get $model "use" -}}
{{- $_ := set $web.env "WEB_SCOPE_PROVIDER" $web.env.WEB_ANSWER_PROVIDER -}}
{{- end -}}
{{- if $model.keySecret -}}
{{- $volume := printf "%sModelKey" $role -}}
{{- $_ := set $api "privateInputs" (append $api.privateInputs $volume) -}}
{{- $_ := set $api.mounts $volume (dict "key" (printf "/run/secrets/%s_model_key" $role)) -}}
{{- end -}}
{{- end -}}
{{- end -}}
