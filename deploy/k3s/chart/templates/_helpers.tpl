{{- define "shadow.check" -}}
{{- $stage := .Values.catalogStaging -}}
{{- $bootstrap := and $stage.enabled (kindIs "bool" $stage.bootstrap) $stage.bootstrap -}}
{{- $isolated := regexMatch "^depositarai-bootstrap-[a-z0-9]{1,16}$" .Release.Namespace -}}
{{- if or (not (kindIs "bool" .Values.prepared)) (not .Values.prepared) (not (or (eq .Release.Namespace "depositarai-shadow") (and $bootstrap $isolated))) -}}
{{- fail "the prepared release requires its dedicated shadow namespace" -}}
{{- end -}}
{{- if and $bootstrap (not $isolated) (lookup "v1" "Service" .Release.Namespace "conversation-api") -}}
{{- fail "the recovery namespace already has an API Service; use an isolated bootstrap namespace" -}}
{{- end -}}
{{- if not (kindIs "bool" .Values.cpuOnly) -}}
{{- fail "cpuOnly must be a boolean" -}}
{{- end -}}
{{- if and (not .Values.cpuOnly) (not .Values.cutover.enabled) (empty .Values.storage.className) -}}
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
{{- if or (not (kindIs "bool" $stage.enabled)) (and $stage.enabled (not .Values.indexOnly)) -}}
{{- fail "catalogStaging requires the isolated indexOnly rehearsal" -}}
{{- end -}}
{{- if or (not (kindIs "bool" .Values.rawQuestionEvents)) (not (kindIs "bool" .Values.sourceLogExpiryReady)) -}}
{{- fail "rawQuestionEvents and sourceLogExpiryReady must be booleans" -}}
{{- end -}}
{{- if and .Values.rawQuestionEvents (not .Values.sourceLogExpiryReady) -}}
{{- fail "rawQuestionEvents requires verified node source log expiry" -}}
{{- end -}}
{{- $country := .Values.countryCollector -}}
{{- $dnsLabel := "^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$" -}}
{{- if or $country.namespace $country.release $country.entrySettings -}}
{{- if or (not .Values.cutover.enabled) (not (regexMatch $dnsLabel $country.namespace)) (not (regexMatch $dnsLabel $country.release)) (not (regexMatch $dnsLabel $country.entrySettings)) -}}
{{- fail "countryCollector requires cutover, the observability namespace and release, and the entry ConfigMap" -}}
{{- end -}}
{{- end -}}
{{- include "shadow.checkCutover" . }}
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

{{- define "shadow.checkCutover" -}}
{{- $c := .Values.cutover -}}
{{- range list $c.enabled $c.gpuEnabled $c.redisEnabled $c.office.enabled $c.office.precheck -}}
{{- if not (kindIs "bool" .) -}}
{{- fail "cutover switches must be booleans" -}}
{{- end -}}
{{- end -}}
{{- if and (not $c.enabled) (or $c.gpuEnabled $c.redisEnabled $c.office.enabled $c.office.precheck) -}}
{{- fail "cutover switches require the cutover profile" -}}
{{- end -}}
{{- if and $c.refreshSlot (or (not $c.enabled) (not (regexMatch "^(seed|[a-f0-9]{16})$" (toString $c.refreshSlot)))) -}}
{{- fail "cutover.refreshSlot requires cutover and a valid catalog slot" -}}
{{- end -}}
{{- if $c.enabled -}}
{{- if or .Values.cpuOnly .Values.indexOnly .Values.route.enabled (ne .Values.storage.className "") -}}
{{- fail "cutover requires pre-bound claims and no shadow route" -}}
{{- end -}}
{{- if not (regexMatch "^https://[a-zA-Z0-9.-]+(:[0-9]+)?$" $c.publicOrigin) -}}
{{- fail "cutover requires its HTTPS public origin" -}}
{{- end -}}
{{- if not (regexMatch "^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$" $c.nodeName) -}}
{{- fail "cutover requires the approved node name" -}}
{{- end -}}
{{- if and $c.office.precheck $c.office.enabled -}}
{{- fail "office precheck and production entry are mutually exclusive" -}}
{{- end -}}
{{- if $c.office.enabled -}}
{{- if or (not $c.redisEnabled) (not $c.gpuEnabled) -}}
{{- fail "office entry requires GPU and state workloads enabled" -}}
{{- end -}}
{{- $ipv4 := "([1-9][0-9]?|1[0-9]{2}|2[0-4][0-9]|25[0-5]|0)" -}}
{{- $ipv4 = printf "%s(\\.%s){3}" $ipv4 $ipv4 -}}
{{- if or (eq $c.office.bindAddress "0.0.0.0") (not (regexMatch (printf "^%s$" $ipv4) $c.office.bindAddress)) (not (regexMatch (printf "^%s/32$" $ipv4) $c.office.vmCIDR)) -}}
{{- fail "office entry requires an explicit bind address and a single VM peer" -}}
{{- end -}}
{{- if or (not (regexMatch "^[1-9][0-9]{0,4}$" (toString $c.office.bindPort))) (gt (int $c.office.bindPort) 65535) -}}
{{- fail "office entry requires a valid bind port" -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "shadow.selector" -}}
app.kubernetes.io/name: depositarai-shadow
app.kubernetes.io/component: {{ . }}
{{- end -}}

{{- define "shadow.conversationContract" -}}19{{- end -}}

{{- define "shadow.checkConversationUpgrade" -}}
{{- if and .Release.IsUpgrade (not .Values.cpuOnly) -}}
{{- $contract := include "shadow.conversationContract" . -}}
{{- range $kind := list "Deployment" "Pod" -}}
  {{- $version := ternary "apps/v1" "v1" (eq $kind "Deployment") -}}
  {{- range (lookup $version $kind $.Release.Namespace "").items -}}
    {{- $labels := .metadata.labels | default dict -}}
    {{- $component := get $labels "app.kubernetes.io/component" -}}
    {{- if and (eq (get $labels "app.kubernetes.io/name") "depositarai-shadow")
        (has $component (list "conversation-api" "web")) -}}
      {{- $metadata := ternary (dig "spec" "template" "metadata" (dict) .) .metadata (eq $kind "Deployment") -}}
      {{- if and (ne (dig "annotations" "io.depositar.ai.conversation.version" "" $metadata) $contract)
          (or (eq $kind "Pod") (ne (int (dig "spec" "replicas" 1 .)) 0)) -}}
        {{- fail (printf "drain incompatible conversation workload before upgrade: %s %s" $kind .metadata.name) -}}
      {{- end -}}
    {{- end -}}
  {{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "shadow.probe" -}}
{{- $c := . -}}
{{- if $c.exec }}
exec:
  command: {{ $c.exec | toJson }}
{{- else if $c.tcp }}
tcpSocket:
  port: {{ $c.port }}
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

{{- define "shadow.image" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- $c := .contract -}}
{{- $imageKey := ternary "web" $name (eq $name "fixture-search") -}}
{{- $image := default (get $root.Values.images (default $imageKey $c.imageKey)) $c.image -}}
{{- if and $root.Values.cpuOnly (hasKey $root.Values.images $imageKey) -}}
{{- $image = get $root.Values.images $imageKey -}}
{{- end -}}
{{- if not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" (toString $image)) -}}
{{- fail (printf "an immutable image reference is required for %s" $name) -}}
{{- end -}}
{{- $image -}}
{{- end -}}

{{- define "shadow.privateFiles" -}}
- name: private-files
  image: {{ include "shadow.image" . | quote }}
  imagePullPolicy: Never
  command: [/bin/sh, -ec]
  {{- if .trace }}
  args:
    - |
      install -m 0400 -- /projected/* /private-files/
      install -d -m 0700 /private-files/site-notice
      chmod 00700 /private-files/site-notice
      install -m 0600 -- /trace-notice/* /private-files/site-notice/
  {{- else }}
  args: ["install -m 0400 -- /projected/* /private-files/"]
  {{- end }}
  env:
    - {name: NVIDIA_VISIBLE_DEVICES, value: "void"}
  resources:
    requests: {cpu: 25m, memory: 16Mi}
    limits: {cpu: 25m, memory: 16Mi}
  securityContext:
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    capabilities: {drop: [ALL]}
  volumeMounts:
    - {name: private-files, mountPath: /private-files}
    {{- if .trace }}
    - {name: trace-notice, mountPath: /trace-notice, readOnly: true}
    {{- end }}
    {{- range $volume := .contract.privateInputs }}
    {{- range $key, $target := get $.contract.mounts $volume }}
    - name: {{ $volume | kebabcase }}
      mountPath: /projected/{{ base $target }}
      subPath: {{ $key }}
      readOnly: true
    {{- end }}
    {{- end }}
{{- end -}}

{{- define "shadow.container" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- $c := .contract }}
- name: {{ $name }}
  image: {{ include "shadow.image" . | quote }}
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
    - name: service
      containerPort: {{ $c.port }}
      {{- with $c.hostPort }}
      hostPort: {{ . }}
      hostIP: {{ $root.Values.cutover.office.bindAddress | quote }}
      {{- end }}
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
      cpu: {{ default $c.cpu $c.cpuRequest | quote }}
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
    {{- if .trace }}
    - name: search-traces
      mountPath: {{ $root.Values.trace.directory | quote }}
      subPath: records
    - {name: private-files, mountPath: /site-notice, subPath: site-notice, readOnly: true}
    {{- end }}
    {{- range $volume, $scratch := $c.scratch }}
    - name: {{ $volume }}
      mountPath: {{ index $scratch 1 }}
    {{- end }}
    {{- range $volume, $mount := $c.mounts }}
    {{- if kindIs "map" $mount }}
    {{- range $key, $target := $mount }}
    {{- if has $volume (default (list) $c.privateInputs) }}
    - name: private-files
      mountPath: {{ $target }}
      subPath: {{ base $target }}
    {{- else }}
    - name: {{ $volume | kebabcase }}
      mountPath: {{ $target }}
      subPath: {{ $key }}
    {{- end }}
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
