# Kubernetes schemas

You need these files only when the chart of the monitoring gets another version of Kubernetes. Its
tests compare the chart with them. The chart of the site has [schemas of its
own](../../../k3s/schemas/README.md).

Vendored standalone strict Kubernetes 1.34.0 schemas from `yannh/kubernetes-json-schema` at
`8f3a9bddccbbf525cf0ec3580f752659011e1fa8`. Update the chart's Kubernetes version range and the
schemas together.
