# shellcheck shell=bash
# Revision 7 runs, revision 6 came before, a monitoring Pod uses a tag, and a
# program that is turned off now names its image without the registry. One Pod
# knows its image only by the ID, and one image has no name at all.
helm() { echo "image: example.org/site/api@sha256:revision-${*: -1}"; }
kubectl() {
  echo '{"items": [{"image": "grafana/loki:3.0", "imageID": "x@sha256:pod"},
    {"image": "example/off:v2"},
    {"image": "example/moved:v1", "imageID": "sha256:moved7777777"}]}'
}
sudo() {
  [[ "$*" == "k3s crictl images --output json" ]] || return 1
  jq -n '{images: [
    ["runs11111111", "revision-7"],
    ["before222222", "revision-6"],
    ["pod333333333", "pod", "docker.io/grafana/loki:3.0"],
    ["off333333333", "off", "docker.io/example/off:v2"],
    ["pinned444444", "none", "docker.io/pause"],
    ["oldest5555555", "revision-5"],
    ["tagged6666666", "gone", "docker.io/example/tool:v1"],
    ["moved7777777", "gone", "docker.io/example/moved:v2"],
    ["nameless88888"]
    | {
        id: "sha256:\(.[0])", size: "1500000000",
        pinned: (.[2] == "docker.io/pause"),
        repoDigests: [.[1] // empty | "example.org/site/api@sha256:\(.)"],
        repoTags: .[2:]
      }
  ]}'
}
