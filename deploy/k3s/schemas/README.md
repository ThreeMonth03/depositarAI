# Kubernetes schemas

You need these files only when you [update k3s](../../../docs/guide/operations/k3s-update.md). The
tests compare the chart of the site with them. The chart of the monitoring has [older schemas of its
own](../../charts/observability/schemas/README.md).

These standalone strict schemas are for Kubernetes v1.36.0. They come from
`yannh/kubernetes-json-schema` at `7fca119d49e7885cffbf34a388944091d3548c6a`,
under `v1.36.0-standalone-strict`. The chart targets the corresponding k3s minor.
Update the chart version range, the render version and these schemas together.
