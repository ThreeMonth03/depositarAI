{{/* Refuse settings in "models" that can't work together. */}}
{{- define "depositarai.checkModels" -}}
{{- $models := .Values.models -}}
{{- if not $models.answer -}}
{{- if or $models.scope.address $models.question $models.summary .Values.agents.services -}}
{{- $_ := set $.faults (cat
    "With models.answer: null, leave out models.scope.address,"
    "models.question, models.summary and the services of agents") true -}}
{{- end -}}
{{- end -}}
{{- range $role := list "answer" "scope" "question" "summary" -}}
{{- if include "depositarai.unusedModel" (dict "role" $role "models" $models) -}}
{{- continue -}}
{{- end -}}
{{- with $model := get $models $role -}}
{{- if eq $model.api "openai" -}}
{{- range $name := list "address" "model" "provider" -}}
{{- if not (get $model $name) -}}
{{- $_ := set $.faults (printf (cat
    "models.%s: api openai needs address, model and provider, but"
    "%s is empty") $role $name) true -}}
{{- end -}}
{{- end -}}
{{- else -}}
{{- if $model.model -}}
{{- $_ := set $.faults (printf (cat
    "models.%s.model works only with api: openai. For a model on your own"
    "Ollama, set models.%s to"
    "{api: openai, address: <address>/v1, model: <name>, provider: own}."
    "<address> is the address of Ollama without /v1.") $role $role) true -}}
{{- end -}}
{{- range $name := list "effort" "temperature" "keySecret" "provider" -}}
{{- if get $model $name -}}
{{- $_ := set $.faults (printf (cat
    "models.%s.%s works only with api openai, because Ollama runs"
    "our own model") $role $name) true -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $named := "" -}}
{{- $counted := "" -}}
{{- range $role, $model := $models -}}
{{- if include "depositarai.unusedModel" (dict "role" $role "models" $models) -}}
{{- continue -}}
{{- end -}}
{{- $device := toString (get $model "device") -}}
{{- if and (eq $role "reranker") (not $model.enabled) -}}
{{- continue -}}
{{- else if get $model "use" -}}
{{- range $name, $value := omit $model "use" -}}
{{- /* A card number of zero is set too. */ -}}
{{- if and (toString $value) (or (ne $name "api") (ne $value "ollama")) -}}
{{- $_ := set $.faults (printf
    "models.%s uses the answer model, so leave out %s" $role $name) true -}}
{{- end -}}
{{- end -}}
{{- else if $model.address -}}
{{- if $device -}}
{{- $_ := set $.faults (printf (cat
    "models.%s has an address and a device, but the chart starts no"
    "model that has an address") $role) true -}}
{{- end -}}
{{- if regexMatch "/chat/completions/?$" $model.address -}}
{{- $_ := set $.faults (printf
    "models.%s.address: leave out /chat/completions at the end" $role) true -}}
{{- end -}}
{{- $near := include "depositarai.nearAddress" $model.address -}}
{{- if and (hasPrefix "http://" $model.address) (not $near) -}}
{{- $_ := set $.faults (printf (cat
    "models.%s.address needs https://, or the private IP address or"
    "<service>.<namespace>.svc of a service that you run yourself")
    $role) true -}}
{{- end -}}
{{- if and (ne $model.api "openai") (not $near) -}}
{{- $_ := set $.faults (printf (cat
    "models.%s.address must be a private IP address or"
    "<service>.<namespace>.svc, because this service asks nobody"
    "for a key") $role) true -}}
{{- end -}}
{{- if and (eq (get $model "provider") "own") (not $near) -}}
{{- $_ := set $.faults (printf (cat
    "models.%s.provider can't be own, because its address isn't a"
    "private IP address or <service>.<namespace>.svc. Name who runs"
    "the service") $role) true -}}
{{- end -}}
{{- else if and $device (ne $device "cpu") -}}
{{- $named = $role -}}
{{- $cards := splitList "," $device -}}
{{- if and (eq $role "reranker") (ne (len $cards) (len (uniq $cards))) -}}
{{- $_ := set $.faults (cat
    "models.reranker.device must name one card, or two different cards,"
    "both by number or both by UUID.") true -}}
{{- end -}}
{{- else if and (not $device) (not (has $role (list "embedding" "summary"))) -}}
{{- $counted = $role -}}
{{- end -}}
{{- end -}}
{{- if and $named $counted -}}
{{- $_ := set $.faults (printf (cat
    "models.%s.device names cards, so models.%s.device can't be"
    "empty: Kubernetes would choose a card for it and doesn't know"
    "which ones are named") $named $counted) true -}}
{{- end -}}
{{- end -}}

{{- define "depositarai.ipv4" -}}
{{- $octet := "([1-9][0-9]?|1[0-9]{2}|2[0-4][0-9]|25[0-5]|0)" -}}
{{- printf "%s(\\.%s){3}" $octet $octet -}}
{{- end -}}

{{/* "IPv4" for a private IPv4 address, the namespace for a Service, else nothing */}}
{{- define "depositarai.nearAddress" -}}
{{- $host := regexReplaceAll ":[0-9]+$" (get (urlParse .) "host") "" -}}
{{- if regexMatch "^[0-9.]+$" $host -}}
{{- $ipv4 := include "depositarai.ipv4" . -}}
{{- if not (regexMatch (printf "^%s$" $ipv4) $host) -}}
{{- fail "a numeric model or agent address must be a valid IPv4 address" -}}
{{- end -}}
{{- if regexMatch "^(10|172\\.(1[6-9]|2[0-9]|3[01])|192\\.168)\\." $host -}}
IPv4
{{- end -}}
{{- else if regexMatch "^[a-z0-9-]+\\.[a-z0-9-]+\\.svc(\\.cluster\\.local)?$" $host -}}
{{- index (splitList "." $host) 1 -}}
{{- end -}}
{{- end -}}

{{/* The workloads and their network rules must omit the same services. */}}
{{- define "depositarai.unusedModel" -}}
{{- if or (not (get .models .role))
          (and (not .models.answer) (ne .role "embedding"))
          (and (eq .role "summary") (not .models.reranker.enabled)) -}}
unused
{{- end -}}
{{- end -}}

{{/*
Change the contracts of the containers and the list of Pods as "models" says.
Without a setting, both stay as they are.
*/}}
{{- define "depositarai.placeModels" -}}
{{- $groups := .groups -}}
{{- $contracts := .contracts -}}
{{- $api := get $contracts "conversation-api" -}}
{{- $web := get $contracts "web" -}}
{{- $containers := dict "answer" "answer-model" "scope" "scope-model" "question" "question-model" "reranker" "reranker" "embedding" "filtered-embedding" -}}
{{- if not .models.question -}}
{{- $_ := unset $groups "question-model" -}}
{{- end -}}
{{- /* Helm removes a default key when the operator supplies null. */ -}}
{{- if not .models.answer -}}
{{- range $role := list "answer" "scope" "reranker" -}}
{{- $_ := unset $groups (get $containers $role) -}}
{{- end -}}
{{- $_ := set $api.env "SEARCH_API_LITERAL_SEARCH" "1" -}}
{{- $_ := set $api.env "SEARCH_API_RERANK_ENABLED" "0" -}}
{{- $_ := set $web.env "WEB_LITERAL_SEARCH" "1" -}}
{{- $_ := set $web.env "WEB_AI_SUMMARY" "0" -}}
{{- $_ := unset $web.env "WEB_ANSWER_PROVIDER" -}}
{{- $_ := unset $web.env "WEB_SCOPE_PROVIDER" -}}
{{- end -}}
{{- range $role, $model := .models -}}
{{- if include "depositarai.unusedModel" (dict "role" $role "models" $.models) -}}
{{- continue -}}
{{- end -}}
{{- $container := get $containers $role -}}
{{- $contract := get $contracts $container -}}
{{- $device := toString (get $model "device") -}}
{{- if and (eq $role "reranker") (not $model.enabled) -}}
{{- $_ := unset $groups $container -}}
{{- $_ := set $api.env "SEARCH_API_RERANK_ENABLED" "0" -}}
{{- continue -}}
{{- else if or $model.address (get $model "use") -}}
{{- $_ := unset $groups $container -}}
{{- else if $device -}}
{{- $_ := set $contract "recreate" (or (hasKey $contract "gpu") (ne $device "cpu")) -}}
{{- $_ := unset $contract "gpu" -}}
{{- if ne $device "cpu" -}}
{{- $_ := set $contract "cards" $device -}}
{{- $_ := unset $contract.env "CUDA_VISIBLE_DEVICES" -}}
{{- if and (eq $role "reranker") (contains "," $device) -}}
{{- $_ := set $groups "reranker-2" (list $container) -}}
{{- $_ := set $api.env "SEARCH_API_RERANKER_COPIES" "2" -}}
{{- end -}}
{{- else if eq $role "reranker" -}}
{{- $_ := set $contract "threadsAsLimit" true -}}
{{- $_ := set $contract "memoryRequest" "6Gi" -}}
{{- range $program := list $contract $api -}}
{{- $_ := set $program.env "RERANKER_DEVICE" $device -}}
{{- end -}}
{{- else if ne $role "embedding" -}}
{{- $_ := set $api.env (printf "SEARCH_API_%s_CPU" (upper $role)) "1" -}}
{{- end -}}
{{- end -}}
{{- /* models.scope.use: answer → SEARCH_API_SCOPE_USE → checked_by_answer_model → _ask_answer_model */ -}}
{{- range $name := list "use" "api" "address" "model" "effort" "temperature" -}}
{{- $value := get $model $name -}}
{{- /* The API of the question model says that there is one. */ -}}
{{- if and $value (or (ne $name "api") (ne $value "ollama") (eq $role "question")) -}}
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
