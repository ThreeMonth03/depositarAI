{{- define "shadow.check" -}}
{{- if ne (toJson .Values.prepared) "true" -}}
{{- fail "prepared must be true, once all volumes, Secrets and files that the values name are there. The command `install` makes them" -}}
{{- end -}}
{{- if eq .Release.Namespace "default" -}}
{{- fail "the site needs a namespace of its own, and not default" -}}
{{- end -}}
{{- if and .Values.onlyIndex (lookup "v1" "Service" .Release.Namespace "conversation-api") -}}
{{- fail "onlyIndex would remove the search API that runs here" -}}
{{- end -}}
{{- if not (kindIs "bool" .Values.route.enabled) -}}
{{- fail "route.enabled must be a boolean" -}}
{{- end -}}
{{- if and (not .Values.cutover.enabled) (empty .Values.storage.className) -}}
{{- fail "local storage class required" -}}
{{- end -}}
{{- if and .Values.storage.folder (or (not .Values.cutover.enabled) (ne .Values.storage.className "")) -}}
{{- fail "storage.folder requires cutover and an empty storage.className" -}}
{{- end -}}
{{- if or (not (kindIs "bool" .Values.rawQuestionEvents)) (not (kindIs "bool" .Values.sourceLogExpiryReady)) -}}
{{- fail "rawQuestionEvents and sourceLogExpiryReady must be booleans" -}}
{{- end -}}
{{- if and (or .Values.publicEntry.enabled .Values.rawQuestionEvents) (not .Values.sourceLogExpiryReady) -}}
{{- fail "set sourceLogExpiryReady=true once the machine deletes its old logs every day, as the privacy page promises: docs/guide/operations/visitor-data.md#set-up-the-deletion" -}}
{{- end -}}
{{- $operator := .Values.operator -}}
{{- if and (or .Values.publicEntry.enabled $operator.name $operator.email) (not (and $operator.name $operator.email)) -}}
{{- fail "set operator.name and operator.email: visitors must see who runs the site and where they can write to" -}}
{{- end -}}
{{- $country := .Values.countryCollector -}}
{{- $dnsLabel := "^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$" -}}
{{- if or $country.namespace $country.release $country.entrySettings -}}
{{- if or (not .Values.cutover.enabled) (not (regexMatch $dnsLabel $country.namespace)) (not (regexMatch $dnsLabel $country.release)) (not (regexMatch $dnsLabel $country.entrySettings)) -}}
{{- fail "countryCollector requires cutover, the observability namespace and release, and the entry ConfigMap" -}}
{{- end -}}
{{- end -}}
{{- if and (not .Values.publicEntry.enabled) (or .Values.route.enabled $country.namespace .Values.cutover.office.enabled .Values.cutover.office.precheck) -}}
{{- fail "the route, the office entry and countryCollector require publicEntry.enabled=true" -}}
{{- end -}}
{{- include "shadow.checkCutover" . }}
{{- include "shadow.checkModels" . }}
{{- range $key := ternary (list "uid" "gid") (list "uid" "gid" "bundle" "manifest" "embeddingManifest") .Values.onlyIndex -}}
  {{- $value := get $.Values.identity $key -}}
  {{- if has $key (list "uid" "gid") -}}
    {{- if or (not (regexMatch "^[1-9][0-9]{0,9}$" (toString $value))) (gt (int64 $value) 2147483647) -}}
      {{- fail "the workload UID and GID must be nonzero integers" -}}
    {{- end -}}
  {{- else if not (regexMatch "^[a-f0-9]{64}$" (toString $value)) -}}
    {{- fail (printf "a SHA-256 is required for identity.%s" $key) -}}
  {{- end -}}
{{- end -}}
{{- $reader := int64 (index (.Files.Get "workloads.yaml" | fromYaml) "resource-extractor").uid -}}
{{- if or (eq $reader (int64 .Values.identity.uid)) (eq $reader (int64 .Values.identity.gid)) -}}
{{- fail (printf "identity.uid and identity.gid can't be %d: only the Pod that opens files of strangers has this number" $reader) -}}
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
{{- if and .Values.route.enabled (or $c.office.enabled $c.office.precheck) -}}
{{- fail "the office profile requires route.enabled=false" -}}
{{- end -}}
{{- if or .Values.route.enabled (ne .Values.storage.className "") -}}
{{- fail "cutover requires pre-bound claims and no shadow route" -}}
{{- end -}}
{{- if and .Values.publicEntry.enabled (not (regexMatch "^https://[a-zA-Z0-9.-]+(:[0-9]+)?$" $c.publicOrigin)) -}}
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

{{/* The site file as text, also if the values have it as a table */}}
{{- define "shadow.site" -}}
{{- if kindIs "map" .Values.site }}{{ toJson .Values.site }}{{ else }}{{ .Values.site | default "" }}{{ end -}}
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
{{- $image := default (get $root.Values.images (default $name $c.imageKey)) $c.image -}}
{{- if not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" (toString $image)) -}}
{{- fail (printf "an immutable image reference is required for %s" $name) -}}
{{- end -}}
{{- $image -}}
{{- end -}}

{{- define "shadow.privateFiles" -}}
- name: private-files
  image: {{ include "shadow.image" . | quote }}
  imagePullPolicy: IfNotPresent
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

{{/* CPU in thousandths of a core, memory in MiB */}}
{{- define "shadow.amount" -}}
{{- $quantity := toString . -}}
{{- if hasSuffix "Gi" $quantity -}}
{{- mul 1024 (trimSuffix "Gi" $quantity | int) -}}
{{- else if regexMatch "(Mi|m)$" $quantity -}}
{{- regexReplaceAll "(Mi|m)$" $quantity "" -}}
{{- else -}}
{{- mul 1000 (int $quantity) -}}
{{- end -}}
{{- end -}}

{{- define "shadow.container" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- $c := .contract }}
{{- range $resource, $quantity := default dict (get $root.Values.limits $name) }}
{{- $_ := set $c $resource $quantity }}
{{- end }}
{{- $request := dict "cpu" ($c.cpuRequest | default $c.cpu) "memory" ($c.memoryRequest | default $c.memory) }}
{{- range $resource, $quantity := default dict (get $root.Values.requests $name) }}
{{- $_ := set $request $resource $quantity }}
{{- end }}
{{- range $resource, $quantity := $request }}
{{- $limit := toString (get $c $resource) }}
{{- if gt (include "shadow.amount" $quantity | int) (include "shadow.amount" $limit | int) }}
{{- fail (printf "requests.%s.%s is %s, but the limit is %s" $name $resource $quantity $limit) }}
{{- end }}
{{- end }}
- name: {{ $name }}
  image: {{ include "shadow.image" . | quote }}
  imagePullPolicy: IfNotPresent
  {{- if .sidecar }}
  restartPolicy: Always
  {{- end }}
  {{- with .preStopSeconds }}
  lifecycle:
    preStop:
      sleep:
        seconds: {{ . }}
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
    {{- if or $c.gpu $c.cards }}
    - {name: NVIDIA_DRIVER_CAPABILITIES, value: "compute,utility"}
    {{- with $c.cards }}
    - {name: NVIDIA_VISIBLE_DEVICES, value: {{ . | quote }}}
    {{- end }}
    {{- else }}
    - {name: NVIDIA_VISIBLE_DEVICES, value: "void"}
    {{- end }}
    {{- range $key, $value := $c.env }}
    - name: {{ $key }}
      value: {{ tpl $value $root | quote }}
    {{- end }}
  resources:
    requests:
      cpu: {{ $request.cpu | quote }}
      memory: {{ $request.memory }}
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
      {{- if and (eq $volume "catalogBundle") $root.Values.storage.bundle }}
      subPath: {{ $root.Values.storage.bundle }}
      {{- end }}
      readOnly: {{ not (hasPrefix "data-" $volume) }}
    {{- end }}
    {{- end }}
{{- end -}}

{{- define "shadow.input" -}}
{{- $name := required (printf "reference required for inputs.%s" .key) (get .root.Values.inputs .key) -}}
- name: {{ .key | kebabcase }}
  {{- if has .key (list "modelCache" "catalogBundle" "catalogDictionary" "catalogDownload") }}
  persistentVolumeClaim:
    claimName: {{ $name | quote }}
    readOnly: true
  {{- else if or (hasSuffix "Credentials" .key) (hasSuffix "TLS" .key) (eq .key "agents") }}
  secret:
    secretName: {{ $name | quote }}
    defaultMode: 288
  {{- else }}
  configMap:
    name: {{ $name | quote }}
  {{- end }}
{{- end -}}
