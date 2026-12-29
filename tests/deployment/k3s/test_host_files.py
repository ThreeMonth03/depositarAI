"""Files for the machine itself: the front proxy, k3s and kubelet."""

import shlex
from copy import deepcopy

import yaml

from depositarai.limits import LIMITS
from tests.deployment.k3s.chart.render import (
    DEPLOY,
    RenderedChart,
)
from tests.support.handbook import commands_under


class HostFileTests(RenderedChart):
    def test_front_proxy_runs_outside_the_chart(self):
        external = DEPLOY / "edge-tls"
        for name in (
            "vm.compose.json",
            "vm.ssh-reverse.compose.yaml",
        ):
            # Compose-specific tags are irrelevant to the service inventory.
            document = yaml.compose((external / name).read_text())
            fields = {key.value: value for key, value in document.value}
            self.assertEqual(
                {"edge"}, {key.value for key, _ in fields["services"].value}
            )
            self.assertNotIn("edge", self.containers)

    def test_log_drop_in_preserves_kubelet_arguments(self):
        block = commands_under(
            "open-to-visitors.md", "Limit the logs of the machine", block=2
        ).split("<<'YAML'\n", 1)[1]
        drop_in = yaml.safe_load(block.split("    YAML", 1)[0])
        host = yaml.safe_load(
            (DEPLOY / "k3s/host/k3s-config.yaml").read_text()
        )
        host["kubelet-arg"].append("seccomp-default=true")
        merged = deepcopy(host)
        # k3s replaces a setting unless the later key ends in '+'.
        for key, value in drop_in.items():
            if key.endswith("+"):
                merged[key[:-1]] += value
            else:
                merged[key] = value
        host["kubelet-arg"].extend(
            [
                f"container-log-max-size={LIMITS['logFileMebibytes']}Mi",
                f"container-log-max-files={LIMITS['logFiles']}",
            ]
        )
        self.assertEqual(merged, host)

    def test_new_clusters_encrypt_secrets(self):
        host = yaml.safe_load(
            (DEPLOY / "k3s/host/k3s-config.yaml").read_text()
        )
        install = commands_under("install.md", "Install Kubernetes")
        self.assertIs(host.get("secrets-encryption"), True)
        self.assertIn("--secrets-encryption", shlex.split(install))
