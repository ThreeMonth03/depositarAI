# Turn the images of a release into a Pod that downloads those that the site
# runs. Every container only exits.
{
  apiVersion: "v1",
  kind: "Pod",
  metadata: {name: "image-pull"},
  spec: {
    restartPolicy: "Never",
    automountServiceAccountToken: false,
    securityContext: {
      runAsNonRoot: true,
      runAsUser: 65534,
      supplementalGroupsPolicy: "Strict",
      seccompProfile: {type: "RuntimeDefault"}
    },
    containers: [
      .images | to_entries[]
      | select(.value as $image | $release | contains($image)) | {
        name: .key,
        image: .value,
        imagePullPolicy: "IfNotPresent",
        command: ["true"],
        workingDir: "/",
        securityContext: {
          allowPrivilegeEscalation: false,
          readOnlyRootFilesystem: true,
          capabilities: {drop: ["ALL"]}
        }
      }
    ]
  }
}
