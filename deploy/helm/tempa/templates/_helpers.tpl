{{/* Names. With the release name `tempa` the workloads are tempa-api, tempa-web, tempa-otel-collector and
tempa-clickhouse, the names Devleaps' own manifests use. */}}
{{- define "tempa.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 50 | trimSuffix "-" -}}
{{- else if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 50 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 50 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "tempa.name" -}}{{ include "tempa.fullname" .root }}-{{ .component }}{{- end -}}

{{/* Common labels. */}}
{{- define "tempa.labels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ include "tempa.tag" (dict "root" . "tag" "") | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end -}}

{{/* The selector of a component: `app: <fullname>-<component>` only, the label the NetworkPolicies and existing
manifests select on. A Deployment's selector cannot change, so it stays this one label. */}}
{{- define "tempa.selector" -}}
app: {{ include "tempa.name" . }}
{{- end -}}

{{- define "tempa.componentLabels" -}}
{{ include "tempa.labels" .root }}
{{ include "tempa.selector" . }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "tempa.tag" -}}{{ .tag | default .root.Chart.AppVersion }}{{- end -}}

{{- define "tempa.image" -}}
{{ .image.repository }}:{{ include "tempa.tag" (dict "root" .root "tag" .image.tag) }}
{{- end -}}

{{/* The public URL and host. */}}
{{- define "tempa.host" -}}
{{ required "host is required: the public host name, for example tempa.example.com" .Values.host }}
{{- end -}}

{{- define "tempa.publicUrl" -}}
{{- if .Values.publicUrl -}}{{ trimSuffix "/" .Values.publicUrl }}{{- else -}}https://{{ include "tempa.host" . }}{{- end -}}
{{- end -}}

{{/* Secret names: the chart's own (made from values or by an ExternalSecret) or the one you bring. Empty when
there is none. */}}
{{- define "tempa.secretName" -}}
{{- $s := index .root.Values.secrets .which -}}
{{- $es := index .root.Values.externalSecrets .which -}}
{{- if and .root.Values.externalSecrets.enabled (or $es.data $es.dataFrom) -}}
{{- include "tempa.fullname" .root }}-{{ .which -}}
{{- else if and .root.Values.secrets.create $s.values -}}
{{- include "tempa.fullname" .root }}-{{ .which -}}
{{- else -}}
{{- $s.existingSecret -}}
{{- end -}}
{{- end -}}

{{- define "tempa.collectorUrl" -}}
{{- if .Values.collector.enabled -}}http://{{ include "tempa.name" (dict "root" . "component" "otel-collector") }}:4318{{- end -}}
{{- end -}}

{{- define "tempa.clickhouseSecret" -}}
{{- .Values.clickhouse.auth.existingSecret | default (include "tempa.name" (dict "root" . "component" "clickhouse-users")) -}}
{{- end -}}

{{- define "tempa.clickhouseHttpUrl" -}}
{{- if .Values.clickhouse.bundled.enabled -}}http://{{ include "tempa.name" (dict "root" . "component" "clickhouse") }}:8123{{- else -}}{{ .Values.clickhouse.external.httpUrl }}{{- end -}}
{{- end -}}

{{- define "tempa.clickhouseNative" -}}
{{- if .Values.clickhouse.bundled.enabled -}}tcp://{{ include "tempa.name" (dict "root" . "component" "clickhouse") }}:9000{{- else -}}{{ .Values.clickhouse.external.nativeEndpoint }}{{- end -}}
{{- end -}}

{{- define "tempa.postgresSecret" -}}
{{- .Values.postgresql.bundled.existingSecret | default (include "tempa.name" (dict "root" . "component" "postgresql")) -}}
{{- end -}}

{{/* A password kept across upgrades: the value already in the Secret, else a new random one. `helm template`
cannot look the Secret up, so GitOps tools set an existing Secret instead. */}}
{{- define "tempa.keptPassword" -}}
{{- $existing := lookup "v1" "Secret" .root.Release.Namespace .secret -}}
{{- if and $existing (index ($existing.data | default dict) .key) -}}
{{- index $existing.data .key | b64dec -}}
{{- else -}}
{{- randAlphaNum 40 -}}
{{- end -}}
{{- end -}}

{{/* Settings that must hold together; each `fail` names the value to change. */}}
{{- define "tempa.validate" -}}
{{- $store := .Values.telemetry.store -}}
{{- $ch := or .Values.clickhouse.bundled.enabled .Values.clickhouse.external.httpUrl -}}
{{- if and (eq $store "clickhouse") (not $ch) -}}
{{- fail "telemetry.store=clickhouse needs clickhouse.bundled.enabled or clickhouse.external.httpUrl" -}}
{{- end -}}
{{- if and (has $store (list "clickhouse" "none")) (not .Values.collector.enabled) -}}
{{- fail (printf "telemetry.store=%s needs collector.enabled: tempa-api forwards telemetry to it" $store) -}}
{{- end -}}
{{- if and .Values.collector.enabled (ne $store "clickhouse") (not .Values.collector.config) -}}
{{- fail "collector.config is required unless telemetry.store=clickhouse: name the exporters to send to" -}}
{{- end -}}
{{- if and .Values.clickhouse.bundled.enabled .Values.clickhouse.external.httpUrl -}}
{{- fail "set clickhouse.bundled.enabled or clickhouse.external, not both" -}}
{{- end -}}
{{- if and .Values.clickhouse.bundled.enabled (ne $store "clickhouse") -}}
{{- fail "clickhouse.bundled.enabled is for telemetry.store=clickhouse" -}}
{{- end -}}
{{- if and .Values.clickhouse.external.httpUrl (not .Values.clickhouse.auth.existingSecret) -}}
{{- fail "clickhouse.external needs clickhouse.auth.existingSecret with the writer, reader and deleter passwords" -}}
{{- end -}}
{{- if and (eq .Values.migrate.mode "job") .Values.postgresql.bundled.enabled -}}
{{- fail "migrate.mode=job runs before the bundled Postgres exists; use migrate.mode=initContainer" -}}
{{- end -}}
{{- if and (eq .Values.migrate.mode "job") (or .Values.secrets.create .Values.externalSecrets.enabled) -}}
{{- fail "migrate.mode=job runs before the chart's own Secrets exist; use secrets.*.existingSecret or migrate.mode=initContainer" -}}
{{- end -}}
{{- if and .Values.externalSecrets.enabled (not .Values.externalSecrets.secretStoreRef.name) -}}
{{- fail "externalSecrets.enabled needs externalSecrets.secretStoreRef.name" -}}
{{- end -}}
{{- if and .Values.licence.existingSecret (or (hasKey .Values.api.env "TEMPA_LICENCE") (hasKey .Values.api.env "TEMPA_LICENCE_FILE")) -}}
{{- fail "licence.existingSecret sets TEMPA_LICENCE_FILE; remove TEMPA_LICENCE and TEMPA_LICENCE_FILE from api.env" -}}
{{- end -}}
{{- if and .Values.ingress.enabled .Values.traefikIngressRoute.enabled -}}
{{- fail "choose ingress.enabled or traefikIngressRoute.enabled, not both" -}}
{{- end -}}
{{- if not (include "tempa.secretName" (dict "root" . "which" "api")) -}}
{{- fail "tempa-api needs its Secret: secrets.api.existingSecret, secrets.create with secrets.api.values, or externalSecrets" -}}
{{- end -}}
{{- if not (include "tempa.secretName" (dict "root" . "which" "web")) -}}
{{- fail "tempa-web needs its Secret (TEMPA_WEB_SESSION_SECRET): secrets.web.existingSecret, secrets.create with secrets.web.values, or externalSecrets" -}}
{{- end -}}
{{- $_ := required "tenant.id is required, for example acme" .Values.tenant.id -}}
{{- $_ := include "tempa.host" . -}}
{{- end -}}

{{/* The environment tempa-api and the migrations share: what the chart derives (the URLs, the production host,
the tenant, the telemetry store and its connections) merged with `api.env`, whose value wins for a name both
set, so every name appears once. */}}
{{- define "tempa.apiEnv" -}}
{{- $url := include "tempa.publicUrl" . -}}
{{- $derived := dict
  "PYTHONDONTWRITEBYTECODE" "1"
  "TEMPA_PUBLIC_URL" $url
  "TEMPA_WEB_URL" $url
  "TEMPA_OTEL_ENDPOINT" (printf "%s/v1/otlp" $url)
  "TEMPA_PRODUCTION_HOSTS" (list (include "tempa.host" .) | toJson)
  "TEMPA_TENANT_ID" .Values.tenant.id
  "TEMPA_TELEMETRY_STORE" .Values.telemetry.store
  "TEMPA_OTEL_COLLECTOR_URL" (include "tempa.collectorUrl" .)
-}}
{{- with .Values.tenant.mode -}}
{{- $_ := set $derived "TEMPA_MODE" . -}}
{{- end -}}
{{- if eq .Values.telemetry.store "clickhouse" -}}
{{- $_ := set $derived "TEMPA_CLICKHOUSE_URL" (include "tempa.clickhouseHttpUrl" .) -}}
{{- $_ := set $derived "TEMPA_CLICKHOUSE_USER" .Values.clickhouse.auth.readerUser -}}
{{- $_ := set $derived "TEMPA_CLICKHOUSE_DATABASE" "tempa" -}}
{{- $_ := set $derived "TEMPA_CLICKHOUSE_WRITER_USER" .Values.clickhouse.auth.deleterUser -}}
{{- end -}}
{{- range $name, $value := merge (deepCopy .Values.api.env) $derived }}
- { name: {{ $name }}, value: {{ $value | toString | quote }} }
{{- end }}
{{- if eq .Values.telemetry.store "clickhouse" }}
- name: TEMPA_CLICKHOUSE_PASSWORD
  valueFrom: { secretKeyRef: { name: {{ include "tempa.clickhouseSecret" . }}, key: reader } }
- name: TEMPA_CLICKHOUSE_WRITER_PASSWORD
  valueFrom: { secretKeyRef: { name: {{ include "tempa.clickhouseSecret" . }}, key: deleter } }
{{- end }}
{{- end -}}

{{/* TEMPA_DATABASE_URL for the bundled Postgres, as the app role or the owner. */}}
{{- define "tempa.bundledDatabaseEnv" -}}
{{- $pg := include "tempa.name" (dict "root" .root "component" "postgresql") -}}
- name: TEMPA_DB_PASSWORD
  valueFrom: { secretKeyRef: { name: {{ include "tempa.postgresSecret" .root }}, key: {{ .role }}-password } }
- name: TEMPA_DATABASE_URL
  value: {{ printf "postgresql+psycopg://tempa_%s:$(TEMPA_DB_PASSWORD)@%s:5432/%s" .role $pg .root.Values.postgresql.bundled.database | quote }}
{{- end -}}

{{/* The migrations: `tempa-admin migrate` as the schema owner, with the environment tempa-api has (some
migrations read it), ending by granting the app role its rows. */}}
{{- define "tempa.migrateContainer" -}}
{{- $v := .root.Values -}}
image: {{ include "tempa.image" (dict "root" .root "image" $v.api.image) }}
imagePullPolicy: {{ $v.api.image.pullPolicy }}
command: ["tempa-admin", "migrate"]
securityContext:
  {{- toYaml $v.containerSecurityContext | nindent 2 }}
envFrom:
  - secretRef:
      name: {{ .apiSecret }}
  {{- if .migrateSecret }}
  - secretRef:
      name: {{ .migrateSecret }}
  {{- end }}
env:
  {{- include "tempa.apiEnv" .root | nindent 2 }}
  {{- if $v.migrate.appRole }}
  - { name: TEMPA_DB_APP_ROLE, value: {{ $v.migrate.appRole | quote }} }
  {{- end }}
  {{- if $v.postgresql.bundled.enabled }}
  {{- include "tempa.bundledDatabaseEnv" (dict "root" .root "role" "owner") | nindent 2 }}
  {{- end }}
  {{- with $v.migrate.extraEnv }}
  {{- toYaml . | nindent 2 }}
  {{- end }}
volumeMounts:
  - { name: tmp, mountPath: /tmp }
  {{- with $v.api.extraVolumeMounts }}
  {{- toYaml . | nindent 2 }}
  {{- end }}
resources:
  {{- toYaml $v.migrate.resources | nindent 2 }}
{{- end -}}

{{- define "tempa.ingressTls" -}}
{{- if .Values.ingress.tls.enabled -}}
tls:
  - hosts:
      - {{ include "tempa.host" . }}
    secretName: {{ .Values.ingress.tls.secretName }}
{{- end }}
{{- end -}}

{{- define "tempa.topologySpread" -}}
topologySpreadConstraints:
  - maxSkew: 1
    topologyKey: kubernetes.io/hostname
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        {{- include "tempa.selector" . | nindent 8 }}
{{- end -}}
