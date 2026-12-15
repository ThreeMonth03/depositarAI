{{- define "shadow.check" -}}
{{- if or (not (kindIs "bool" .Values.prepared)) (not .Values.prepared) (ne .Release.Namespace "depositarai-shadow") -}}
{{- fail "the prepared release requires its dedicated shadow namespace" -}}
{{- end -}}
{{- if not (kindIs "bool" .Values.cpuOnly) -}}
{{- fail "cpuOnly must be a boolean" -}}
{{- end -}}
{{- if and (not .Values.cpuOnly) (empty .Values.storage.className) -}}
{{- fail "local storage class required" -}}
{{- end -}}
{{- if and .Values.cpuOnly (ne .Values.storage.className "") -}}
{{- fail "CPU shadow requires pre-bound claims with an empty storage class" -}}
{{- end -}}
{{- if not (kindIs "bool" .Values.route.enabled) -}}
{{- fail "route.enabled must be a boolean" -}}
{{- end -}}
{{- if or (not (kindIs "bool" .Values.indexOnly)) (and .Values.indexOnly (or (not .Values.cpuOnly) .Values.route.enabled)) -}}
{{- fail "indexOnly requires the CPU rehearsal with its route disabled" -}}
{{- end -}}
{{- if or (not (kindIs "bool" .Values.catalogStaging.enabled)) (and .Values.catalogStaging.enabled (not .Values.indexOnly)) -}}
{{- fail "catalogStaging requires the isolated indexOnly rehearsal" -}}
{{- end -}}
{{- if or (not (kindIs "bool" .Values.rawQuestionEvents)) (not (kindIs "bool" .Values.sourceLogExpiryReady)) -}}
{{- fail "rawQuestionEvents and sourceLogExpiryReady must be booleans" -}}
{{- end -}}
{{- if and .Values.rawQuestionEvents (not .Values.sourceLogExpiryReady) -}}
{{- fail "rawQuestionEvents requires verified node source log expiry" -}}
{{- end -}}
{{- range $key, $value := .Values.identity -}}
  {{- if eq $key "embeddingManifest" -}}
    {{- continue -}}
  {{- end -}}
  {{- if has $key (list "uid" "gid") -}}
    {{- if or (not (regexMatch "^[1-9][0-9]{0,9}$" (toString $value))) (gt (int64 $value) 2147483647) -}}
      {{- fail "the workload UID and GID must be nonzero integers" -}}
    {{- end -}}
  {{- else if not (regexMatch "^[a-f0-9]{64}$" (toString $value)) -}}
    {{- fail (printf "a SHA-256 is required for identity.%s" $key) -}}
  {{- end -}}
{{- end -}}
{{- if and (not .Values.cpuOnly) (not (regexMatch "^[a-f0-9]{64}$" (toString .Values.identity.embeddingManifest))) -}}
{{- fail "a SHA-256 is required for identity.embeddingManifest" -}}
{{- end -}}
{{- end -}}

{{- define "shadow.selector" -}}
app.kubernetes.io/name: depositarai-shadow
app.kubernetes.io/component: {{ . }}
{{- end -}}

{{- define "shadow.probe" -}}
{{- $c := . -}}
{{- if $c.exec }}
exec:
  command: {{ $c.exec | toJson }}
{{- else }}
httpGet:
  path: {{ $c.http }}
  port: {{ $c.port }}
  {{- with $c.probeHost }}
  httpHeaders:
    - name: Host
      value: {{ . | quote }}
  {{- end }}
{{- end }}
periodSeconds: 10
timeoutSeconds: 5
{{- end -}}

{{- define "shadow.container" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- $c := .contract -}}
{{- $imageKey := ternary "web" $name (eq $name "fixture-search") -}}
{{- $image := default (get $root.Values.images $imageKey) $c.image -}}
{{- if and $root.Values.cpuOnly (hasKey $root.Values.images $imageKey) -}}
{{- $image = get $root.Values.images $imageKey -}}
{{- end -}}
{{- if not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" (toString $image)) -}}
{{- fail (printf "an immutable image reference is required for %s" $name) -}}
{{- end }}
- name: {{ $name }}
  image: {{ $image | quote }}
  imagePullPolicy: Never
  {{- if .sidecar }}
  restartPolicy: Always
  {{- end }}
  {{- with $c.command }}
  command: {{ . | toJson }}
  {{- end }}
  {{- with $c.args }}
  args: {{ . | toJson }}
  {{- end }}
  {{- if $c.port }}
  ports:
    - {name: service, containerPort: {{ $c.port }}}
  {{- end }}
  env:
    {{- if $c.gpu }}
    - {name: NVIDIA_DRIVER_CAPABILITIES, value: "compute,utility"}
    {{- else }}
    - {name: NVIDIA_VISIBLE_DEVICES, value: "void"}
    {{- end }}
    {{- range $key, $value := $c.env }}
    - name: {{ $key }}
      value: {{ tpl $value $root | quote }}
    {{- end }}
  resources:
    requests:
      cpu: {{ $c.cpu | quote }}
      memory: {{ $c.memory }}
      {{- if $c.gpu }}
      nvidia.com/gpu: {{ $c.gpu }}
      {{- end }}
    limits:
      cpu: {{ $c.cpu | quote }}
      memory: {{ $c.memory }}
      {{- if $c.gpu }}
      nvidia.com/gpu: {{ $c.gpu }}
      {{- end }}
  securityContext:
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    capabilities: {drop: [ALL]}
  startupProbe:
    failureThreshold: 60
    {{- include "shadow.probe" $c | nindent 4 }}
  readinessProbe:
    failureThreshold: 3
    {{- include "shadow.probe" $c | nindent 4 }}
  volumeMounts:
    - {name: tmp-{{ $name }}, mountPath: /tmp}
    {{- range $volume, $scratch := $c.scratch }}
    - name: {{ $volume }}
      mountPath: {{ index $scratch 1 }}
    {{- end }}
    {{- range $volume, $mount := $c.mounts }}
    {{- if kindIs "map" $mount }}
    {{- range $key, $target := $mount }}
    - name: {{ $volume | kebabcase }}
      mountPath: {{ $target }}
      subPath: {{ $key }}
      readOnly: true
    {{- end }}
    {{- else }}
    - name: {{ $volume | kebabcase }}
      mountPath: {{ tpl $mount $root | quote }}
      readOnly: {{ not (hasPrefix "data-" $volume) }}
    {{- end }}
    {{- end }}
{{- end -}}

{{- define "shadow.input" -}}
{{- $name := required (printf "reference required for inputs.%s" .key) (get .root.Values.inputs .key) -}}
- name: {{ .key | kebabcase }}
  {{- if has .key (list "modelCache" "catalogBundle" "catalogDictionary") }}
  persistentVolumeClaim:
    claimName: {{ $name | quote }}
    readOnly: true
  {{- else if or (hasSuffix "Credentials" .key) (hasSuffix "TLS" .key) }}
  secret:
    secretName: {{ $name | quote }}
    defaultMode: 288
  {{- else }}
  configMap:
    name: {{ $name | quote }}
  {{- end }}
{{- end -}}
