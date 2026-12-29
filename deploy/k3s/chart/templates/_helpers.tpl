{{- define "depositarai.check" -}}
{{- if ne (toJson .Values.prepared) "true" -}}
{{- $_ := set $.faults (cat
    "prepared must be true, once all volumes, Secrets and files"
    "that the values name are there. The command `install` makes"
    "them, and `install --check` renders a new site without them") true -}}
{{- end -}}
{{- if eq .Release.Namespace "default" -}}
{{- $_ := set $.faults
    "the site needs a namespace of its own, and not default" true -}}
{{- end -}}
{{- if and .Values.onlyIndex (lookup "v1" "Service" .Release.Namespace "conversation-api") -}}
{{- $_ := set $.faults
    "onlyIndex would remove the search API that runs here" true -}}
{{- end -}}
{{- if or (not (kindIs "bool" .Values.rawQuestionEvents)) (not (kindIs "bool" .Values.logCleanupConfirmed)) -}}
{{- $_ := set $.faults
    "rawQuestionEvents and logCleanupConfirmed must be booleans" true -}}
{{- end -}}
{{- if and (or .Values.publicEntry.enabled .Values.rawQuestionEvents) (not .Values.logCleanupConfirmed) -}}
{{- $_ := set $.faults (cat
    "set logCleanupConfirmed=true once the machine deletes its old"
    "logs every day, as the privacy page promises:"
    "docs/guide/operations/visitor-data.md#set-up-the-deletion") true -}}
{{- end -}}
{{- $operator := .Values.operator -}}
{{- if and (or .Values.publicEntry.enabled $operator.name $operator.email) (not (and $operator.name $operator.email)) -}}
{{- $_ := set $.faults (cat
    "set operator.name and operator.email: visitors must see who"
    "runs the site and where they can write to") true -}}
{{- end -}}
{{- $country := .Values.countryCollector -}}
{{- $dnsLabel := "^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$" -}}
{{- if or $country.namespace $country.release $country.entrySettings -}}
{{- if or (not (regexMatch $dnsLabel $country.namespace)) (not (regexMatch $dnsLabel $country.release)) (not (regexMatch $dnsLabel $country.entrySettings)) -}}
{{- $_ := set $.faults (cat
    "countryCollector requires the observability namespace and"
    "release, and the entry ConfigMap") true -}}
{{- end -}}
{{- if eq true .Values.entryPolicy.observability_access -}}
{{- $_ := set $.faults (cat
    "countryCollector works only without"
    "entryPolicy.observability_access. Turn one of them off") true -}}
{{- end -}}
{{- end -}}
{{- if and (not .Values.publicEntry.enabled) (or $country.namespace .Values.entry.proxy.enabled .Values.entry.proxy.precheck) -}}
{{- $_ := set $.faults (cat
    "the machine in front and countryCollector require"
    "publicEntry.enabled=true") true -}}
{{- end -}}
{{- include "depositarai.checkEntry" . }}
{{- include "depositarai.checkModels" . }}
{{- range $key := ternary (list "uid" "gid") (list "uid" "gid" "bundle" "manifest" "embeddingManifest") .Values.onlyIndex -}}
  {{- $value := get $.Values.identity $key -}}
  {{- if has $key (list "uid" "gid") -}}
    {{- if or (not (regexMatch "^[1-9][0-9]{0,9}$" (toString $value))) (gt (int64 $value) 2147483647) -}}
      {{- $_ := set $.faults
          "the workload UID and GID must be nonzero integers" true -}}
    {{- end -}}
  {{- else if not (regexMatch "^[a-f0-9]{64}$" (toString $value)) -}}
    {{- $_ := set $.faults (printf
        "a SHA-256 is required for identity.%s" $key) true -}}
  {{- end -}}
{{- end -}}
{{- $reader := int64 (index (.Files.Get "workloads.yaml" | fromYaml) "resource-extractor").uid -}}
{{- if or (eq $reader (int64 .Values.identity.uid)) (eq $reader (int64 .Values.identity.gid)) -}}
{{- $_ := set $.faults (printf (cat
    "identity.uid and identity.gid can't be %d: only the Pod that"
    "opens files of strangers has this number") $reader) true -}}
{{- end -}}
{{- end -}}

{{- define "depositarai.checkEntry" -}}
{{- $slot := (.Values.refresh | default dict).slot -}}
{{- if and $slot
    (not (regexMatch "^(first|seed|[a-f0-9]{16})$" (toString $slot))) -}}
{{- $_ := set $.faults "refresh.slot must be the first copy or a 16-digit hexadecimal slot" true -}}
{{- end -}}
{{- if and (has $slot (list "first" "seed")) (ne $slot (include "depositarai.firstSlot" .)) -}}
{{- $_ := set $.faults "refresh.slot and refresh.firstSlot must agree for the first copy" true -}}
{{- end -}}
{{- if and .Values.publicEntry.enabled (not (regexMatch "^https://[a-zA-Z0-9.-]+(:[0-9]+)?$" .Values.entry.origin)) -}}
{{- $_ := set $.faults
    "entry.origin must be the https:// address of the site" true -}}
{{- end -}}
{{- if not (regexMatch "^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$" .Values.placement.nodeName) -}}
{{- $_ := set $.faults
    "placement.nodeName must be the name of the node" true -}}
{{- end -}}
{{- if and $.Values.entry.proxy.precheck $.Values.entry.proxy.enabled -}}
{{- $_ := set $.faults
    "entry.proxy: precheck and enabled can't both be true" true -}}
{{- end -}}
{{- if $.Values.entry.proxy.enabled -}}
{{- $ipv4 := include "depositarai.ipv4" . -}}
{{- $bind := $.Values.entry.proxy.bindAddress -}}
{{- $valid := regexMatch (printf "^%s$" $ipv4) $bind -}}
{{- if or (eq $bind "0.0.0.0") (not $valid) -}}
{{- $_ := set $.faults (cat
    "entry.proxy.bindAddress needs an IPv4 address other than"
    "0.0.0.0") true -}}
{{- end -}}
{{- if not (regexMatch (printf "^%s/32$" $ipv4) $.Values.entry.proxy.frontMachineCIDR) -}}
{{- $_ := set $.faults
    "entry.proxy.frontMachineCIDR must be one IPv4 address with /32" true -}}
{{- end -}}
{{- if or (not (regexMatch "^[1-9][0-9]{0,4}$" (toString $.Values.entry.proxy.bindPort))) (gt (int $.Values.entry.proxy.bindPort) 65535) -}}
{{- $_ := set $.faults "entry.proxy.bindPort must be a port from 1 to 65535" true -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* The site file as text. A table may leave out what CKAN has by default. */}}
{{- define "depositarai.site" -}}
{{- if kindIs "map" .Values.site -}}
{{- merge (deepCopy .Values.site) (dict "filter" "" "types" list "fields" dict) | toJson -}}
{{- else -}}
{{- .Values.site | default "" -}}
{{- end -}}
{{- end -}}

{{/* Like Site.settings(), leave the page title to the website. */}}
{{- define "depositarai.source" -}}
{{- $text := include "depositarai.site" . -}}
{{- $site := fromJson $text -}}
{{- if hasKey $site "title" -}}
{{- omit $site "title" | toJson -}}
{{- else -}}
{{- $text -}}
{{- end -}}
{{- end -}}

{{- define "depositarai.name" -}}
{{- default .Chart.Name .Values.nameOverride -}}
{{- end -}}

{{- define "depositarai.selector" -}}
app.kubernetes.io/name: {{ include "depositarai.name" .root }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "depositarai.probe" -}}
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

{{- define "depositarai.image" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- $c := .contract -}}
{{- $image := default (get $root.Values.images (default $name $c.imageKey)) $c.image -}}
{{- if not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" (toString $image)) -}}
{{- fail (printf "an immutable image reference is required for %s" $name) -}}
{{- end -}}
image: {{ $image | quote }}
imagePullPolicy: IfNotPresent
{{- end -}}

{{- define "depositarai.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities: {drop: [ALL]}
{{- end -}}

{{- define "depositarai.privateFiles" -}}
- name: private-files
  {{- include "depositarai.image" . | nindent 2 }}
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
  {{- include "depositarai.containerSecurity" . | nindent 2 }}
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
{{- define "depositarai.amount" -}}
{{- $quantity := toString . -}}
{{- if hasSuffix "Gi" $quantity -}}
{{- mul 1024 (trimSuffix "Gi" $quantity | int) -}}
{{- else if regexMatch "(Mi|m)$" $quantity -}}
{{- regexReplaceAll "(Mi|m)$" $quantity "" -}}
{{- else -}}
{{- mul 1000 (int $quantity) -}}
{{- end -}}
{{- end -}}

{{- define "depositarai.resources" -}}
{{- $root := .root -}}
{{- $name := ternary "frontMachineListener" .name (eq .name "office-origin") -}}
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
{{- if gt (include "depositarai.amount" $quantity | int) (include "depositarai.amount" $limit | int) }}
{{- $_ := set $.faults (printf
    "requests.%s.%s is too high. Lower it to the limit or below."
    $name $resource) true -}}
{{- end }}
{{- end }}
{{- $_ := set $c "requests" $request -}}
{{- end -}}

{{- define "depositarai.container" -}}
{{- $root := .root -}}
{{- $name := .name -}}
{{- $c := .contract }}
- name: {{ $name }}
  {{- include "depositarai.image" . | nindent 2 }}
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
      hostIP: {{ $root.Values.entry.proxy.bindAddress | quote }}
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
    {{- if $c.threadsAsLimit }}
    - name: OMP_NUM_THREADS
      valueFrom: {resourceFieldRef: {resource: limits.cpu}}
    {{- end }}
  resources:
    requests:
      cpu: {{ $c.requests.cpu | quote }}
      memory: {{ $c.requests.memory }}
      {{- if $c.gpu }}
      nvidia.com/gpu: {{ $c.gpu }}
      {{- end }}
    limits:
      cpu: {{ $c.cpu | quote }}
      memory: {{ $c.memory }}
      {{- if $c.gpu }}
      nvidia.com/gpu: {{ $c.gpu }}
      {{- end }}
  {{- include "depositarai.containerSecurity" . | nindent 2 }}
  startupProbe:
    failureThreshold: 60
    {{- include "depositarai.probe" $c | nindent 4 }}
  readinessProbe:
    failureThreshold: 3
    {{- include "depositarai.probe" $c | nindent 4 }}
  volumeMounts:
    - {name: tmp-{{ $name }}, mountPath: /tmp}
    {{- if .trace }}
    - name: search-traces
      mountPath: {{ $root.Values.sharedSearches.directory | quote }}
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

{{- define "depositarai.input" -}}
{{- $key := ternary "withdrawals" .key (eq .key "eligibility") -}}
{{- $name := required (printf "reference required for inputs.%s" $key) (get .root.Values.inputs $key) -}}
- name: {{ .key | kebabcase }}
  {{- if has .key (list "modelCache" "catalogBundle" "catalogDictionary" "catalogDownload" "foundFacts") }}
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

{{- define "depositarai.firstSlot" -}}
{{- $refresh := .Values.refresh | default dict -}}
{{- default (ternary "seed" "first" (eq $refresh.slot "seed")) $refresh.firstSlot -}}
{{- end -}}
