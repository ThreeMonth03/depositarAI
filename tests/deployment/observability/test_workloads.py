"""The Pods, disks and access tokens of the monitoring chart."""

import os
import re
import shutil
import tempfile
from pathlib import Path

import yaml

from depositarai.operations.shared import kubernetes_yaml
from tests.support.handbook import commands_under

from .chart import (
    CHART,
    KUBECONFORM,
    RenderedChart,
    assert_restricted,
    command,
    render,
)
from .mounts import workload


class WorkloadTests(RenderedChart):
    def test_stable_group_policy_covers_all_monitoring_pods(self):
        for version in ("1.35.0", "v1.36.7+k3s1"):
            result = render(
                "--set",
                "productNamespace=fixture-product,"
                "productHealth.secretNames={fixture-tls}",
                namespace="fixture-observability",
                kube_version=version,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            for item in kubernetes_yaml.objects(result.stdout):
                if item["kind"] in {"Deployment", "StatefulSet"}:
                    pod = item["spec"]["template"]["spec"]
                    self.assertEqual(
                        pod["securityContext"]["supplementalGroupsPolicy"],
                        "Strict",
                    )

    def test_grafana_keeps_external_tasks_disabled(self):
        _, grafana = workload(self.items, "grafana")
        env = {item["name"]: item.get("value") for item in grafana["env"]}
        for setting in (
            "GF_ANALYTICS_REPORTING_ENABLED",
            "GF_ANALYTICS_CHECK_FOR_UPDATES",
            "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES",
            "GF_PLUGINS_PLUGIN_ADMIN_ENABLED",
            "GF_NEWS_NEWS_FEED_ENABLED",
        ):
            self.assertEqual(env[setting], "false", setting)
        for setting in (
            "GF_PLUGINS_PREINSTALL_DISABLED",
            "GF_PLUGINS_PUBLIC_KEY_RETRIEVAL_DISABLED",
            "GF_SECURITY_DISABLE_GRAVATAR",
        ):
            self.assertEqual(env[setting], "true", setting)

    def test_only_the_collector_mounts_its_projected_token(self):
        pod, collector = workload(self.items, "alloy")
        [identity] = [
            volume
            for volume in pod["volumes"]
            if any(
                "serviceAccountToken" in source
                for source in volume.get("projected", {}).get("sources", [])
            )
        ]
        self.assertEqual(
            identity["projected"]["sources"],
            [
                {
                    "serviceAccountToken": {
                        "path": "token",
                        "expirationSeconds": 3600,
                    }
                },
                {
                    "configMap": {
                        "name": "kube-root-ca.crt",
                        "items": [{"key": "ca.crt", "path": "ca.crt"}],
                    }
                },
                {
                    "downwardAPI": {
                        "items": [
                            {
                                "path": "namespace",
                                "fieldRef": {
                                    "fieldPath": "metadata.namespace"
                                },
                            }
                        ]
                    }
                },
            ],
        )
        mount = {
            "name": identity["name"],
            "mountPath": "/var/run/secrets/kubernetes.io/serviceaccount",
            "readOnly": True,
        }
        self.assertIn(mount, collector["volumeMounts"])
        for init in pod.get("initContainers", []):
            self.assertNotIn(
                identity["name"], {m["name"] for m in init["volumeMounts"]}
            )
        for account in self.items:
            if account["kind"] == "ServiceAccount":
                self.assertIs(account["automountServiceAccountToken"], False)

    def test_workloads_disable_automatic_tokens(self):
        for role, path in (
            ("alloy", "/-/ready"),
            ("metrics", "/-/ready"),
            ("qa", "/ready"),
            ("access", "/ready"),
            ("grafana", "/api/health"),
        ):
            with self.subTest(role=role):
                pod, container = workload(self.items, role)
                assert_restricted(self, pod)
                self.assertIs(pod["automountServiceAccountToken"], False)
                self.assertEqual(
                    container["readinessProbe"],
                    {
                        "httpGet": {"path": path, "port": "http"},
                        "periodSeconds": 10,
                    },
                )

    def test_strict_vendored_schemas(self):
        schema = CHART / "schemas/{{.ResourceKind}}{{.KindSuffix}}.json"
        result = command(
            KUBECONFORM,
            "-strict",
            "-summary",
            "-schema-location",
            str(schema),
            input=self.manifest,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped: 0", result.stdout)

    def test_local_volumes_match_the_four_monitoring_claims(self):
        # The guide of this chart gives the four sizes for the page's commands.
        (sizes,) = re.findall(
            r"`(metrics=\S+ qa=\S+ access=\S+ grafana=\S+)`",
            (CHART / "README.md").read_text(),
        )
        page = commands_under(
            "monitoring.md", "3. Give each program a disk of its own"
        )
        # Kubernetes prints its node, or gets a volume.
        stand_ins = Path(__file__).with_name("fixtures") / "one_node.sh"
        result = command(
            "bash",
            "-c",
            f"source {stand_ins}\n"
            + page.replace("metrics=4 grafana=2", sizes),
            env={
                **os.environ,
                "OBS_RELEASE": "fixture",
                "OBS_NAMESPACE": "monitoring",
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        volumes = {
            row["spec"]["claimRef"]["name"]: row["spec"]
            for row in yaml.safe_load_all(result.stdout)
        }
        self.assertEqual(len(volumes), 4)
        for item in self.items:
            if item["kind"] != "StatefulSet":
                continue
            (claim,) = item["spec"]["volumeClaimTemplates"]
            name = item["metadata"]["name"]
            volume = volumes[f"data-{name}-0"]
            self.assertEqual(
                volume["capacity"], claim["spec"]["resources"]["requests"]
            )
            self.assertEqual(
                volume["storageClassName"], claim["spec"]["storageClassName"]
            )
            self.assertEqual(volume["claimRef"]["namespace"], "monitoring")

    def test_layers_retention_pins_and_volume_caps(self):
        claims = {}
        for item in self.items:
            if item["kind"] != "StatefulSet":
                continue
            state = item["spec"]
            role = state["template"]["metadata"]["labels"][
                "app.kubernetes.io/component"
            ]
            claim = state["volumeClaimTemplates"][0]["spec"]
            claims[role] = claim["resources"]["requests"]["storage"]
            self.assertEqual(
                state["persistentVolumeClaimRetentionPolicy"],
                {"whenDeleted": "Retain", "whenScaled": "Retain"},
            )
            args = state["template"]["spec"]["initContainers"][0]["args"]
            self.assertEqual(args[2] + "Gi", claims[role])
        self.assertEqual(
            claims,
            {
                "metrics": "16Gi",
                "qa": "24Gi",
                "access": "16Gi",
                "grafana": "2Gi",
            },
        )
        self.assertIn("imagePullPolicy: Never", self.manifest)

    def test_optional_offline_configuration_validators(self):
        environ = {**os.environ, "PRODUCT_NAMESPACE": "fixture-product"}
        countries = self.with_countries()["config.alloy"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = self.files | {"countries.alloy": countries}
            for name, content in files.items():
                (root / name).write_text(content, encoding="utf-8")
            tools = (
                ("promtool", "check", "config", str(root / "prometheus.yaml")),
                ("alloy", "validate", str(root / "config.alloy")),
                ("alloy", "validate", str(root / "countries.alloy")),
                ("loki", "-verify-config", f"-config.file={root / 'qa.yaml'}"),
                (
                    "loki",
                    "-verify-config",
                    f"-config.file={root / 'access.yaml'}",
                ),
            )
            for tool, *argv in tools:
                executable = shutil.which(tool)
                if executable:
                    with self.subTest(validator=tool, argv=argv):
                        result = command(executable, *argv, env=environ)
                        self.assertEqual(
                            result.returncode, 0, result.stderr + result.stdout
                        )
