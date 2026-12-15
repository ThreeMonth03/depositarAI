"""Exercise phase-2 access decisions with synthetic RBAC inventories."""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from search.operations.deployment import k3s_access as access


CONTROLLER = "persistent-volume-binder"
BOOTSTRAP = f"system:controller:{CONTROLLER}"
HELM = "helm-fixture"
CHART_REF = {
    "kind": "HelmChart",
    "apiVersion": "helm.cattle.io/v1",
    "uid": "chart-uid",
    "name": "fixture",
}
WRITE_PODS = {"apiGroups": [""], "resources": ["pods"], "verbs": ["create"]}


def account(name, namespace=access.SYSTEM):
    return {"kind": "ServiceAccount", "name": name, "namespace": namespace}


def binding(name, role, *subjects, namespace=None, bootstrap=False):
    meta = {"name": name}
    if namespace:
        meta["namespace"] = namespace
    if bootstrap:
        meta["labels"] = {"kubernetes.io/bootstrapping": "rbac-defaults"}
    return {
        "kind": "RoleBinding" if namespace else "ClusterRoleBinding",
        "metadata": meta,
        "roleRef": {"kind": "ClusterRole", "name": role},
        "subjects": list(subjects),
    }


def pod(name, phase):
    return {
        "metadata": {"namespace": access.SYSTEM},
        "spec": {"serviceAccountName": name},
        "status": {"phase": phase},
    }


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.inventory = {
            "nodes": [{"metadata": {"name": "fixture-node"}}],
            "pods": [],
            "clusterroles": [
                {
                    "kind": "ClusterRole",
                    "metadata": {"name": name},
                    "rules": [WRITE_PODS],
                }
                for name in (BOOTSTRAP, "writers")
            ],
            "roles": [],
            "clusterrolebindings": [
                binding(
                    BOOTSTRAP, BOOTSTRAP, account(CONTROLLER), bootstrap=True
                ),
                binding(
                    "writers",
                    "writers",
                    account(HELM),
                    {"kind": "User", "name": "k3s-cloud-controller-manager"},
                    {"kind": "Group", "name": "system:masters"},
                ),
            ],
            "rolebindings": [],
            "serviceaccounts": [
                {
                    "metadata": {
                        "name": HELM,
                        "namespace": access.SYSTEM,
                        "ownerReferences": [CHART_REF],
                    }
                }
            ],
            "helm": [
                {
                    "kind": "HelmChart",
                    "metadata": {
                        "name": "fixture",
                        "uid": "chart-uid",
                        "namespace": access.SYSTEM,
                    },
                },
                {
                    "kind": "Job",
                    "metadata": {
                        "namespace": access.SYSTEM,
                        "ownerReferences": [CHART_REF],
                    },
                    "spec": {
                        "template": {"spec": {"serviceAccountName": HELM}}
                    },
                },
            ],
            "tokens": [],
        }

    def untrusted(self):
        return {
            item["name"] for item in access.audit(self.inventory)["untrusted"]
        }

    def test_matching_allowlist_passes(self):
        report = access.audit(self.inventory)
        self.assertEqual(4, report["subjects_checked"])
        self.assertEqual([], report["untrusted"])

    def test_cutover_checks_product_namespace_writers(self):
        self.inventory["rolebindings"] = [
            binding(
                "extra", "writers", account("other"), namespace=access.PRODUCT
            ),
        ]
        self.assertEqual(set(), self.untrusted())
        report = access.audit(self.inventory, cutover=True)
        self.assertEqual(
            ["other"], [item["name"] for item in report["untrusted"]]
        )

    def test_every_untrusted_subject_is_reported(self):
        subjects = [account("other"), {"kind": "Group", "name": "team"}]
        self.inventory["rolebindings"] = [
            binding("extra", "writers", *subjects, namespace=access.PLUGIN),
            binding(
                "unknown",
                "missing",
                account("unknown"),
                namespace=access.PLUGIN,
            ),
        ]
        self.assertEqual({"other", "team"}, self.untrusted())
        self.assertEqual(
            [{"namespace": access.PLUGIN, "binding": "unknown"}],
            access.audit(self.inventory)["unresolved_bindings"],
        )

    def test_bootstrap_controller_loses_trust_with_extra_grant_or_pod(self):
        self.inventory["rolebindings"] = [
            binding(
                "extra",
                "writers",
                {
                    "kind": "User",
                    "name": f"system:serviceaccount:kube-system:{CONTROLLER}",
                },
                namespace="other",
            )
        ]
        self.assertEqual({CONTROLLER}, self.untrusted())
        self.inventory["rolebindings"] = []
        self.inventory["pods"] = [pod(CONTROLLER, "Running")]
        self.assertEqual({CONTROLLER}, self.untrusted())
        self.inventory["pods"] = []
        self.inventory["clusterrolebindings"][0]["metadata"].pop("labels")
        self.assertEqual({CONTROLLER}, self.untrusted())

    def test_helm_requires_no_pod_token_or_unverified_origin(self):
        for phase in ("Running", "Pending", "Succeeded", "Failed", "Unknown"):
            with self.subTest(phase=phase):
                self.inventory["pods"] = [pod(HELM, phase)]
                self.assertEqual({HELM}, self.untrusted())
        self.inventory["pods"] = []
        self.inventory["tokens"] = [
            {
                "type": "kubernetes.io/service-account-token",
                "metadata": {
                    "annotations": {"kubernetes.io/service-account.name": HELM}
                },
            }
        ]
        self.assertEqual({HELM}, self.untrusted())
        self.inventory["tokens"] = []
        self.inventory["helm"][0]["metadata"]["uid"] = "different-uid"
        self.assertEqual({HELM}, self.untrusted())

    def test_helm_can_reference_a_missing_or_non_token_secret(self):
        self.inventory["serviceaccounts"][0]["secrets"] = [
            {"name": "fixture-secret"}
        ]
        self.assertEqual(set(), self.untrusted())
        self.inventory["tokens"] = [
            {
                "type": "Opaque",
                "metadata": {
                    "name": "fixture-secret",
                    "annotations": {
                        "kubernetes.io/service-account.name": HELM
                    },
                },
            }
        ]
        self.assertEqual(set(), self.untrusted())

    def test_node_status_requires_cluster_scope_and_registered_name(self):
        for verb in ("patch", "update", "*"):
            for cluster_wide, names, expected in (
                (True, [], True),
                (True, ["fixture"], True),
                (True, ["another-node"], False),
                (False, ["fixture"], False),
            ):
                with self.subTest(
                    verb=verb, cluster_wide=cluster_wide, names=names
                ):
                    rule = {
                        "apiGroups": [""],
                        "resources": ["nodes/status"],
                        "verbs": [verb],
                        "resourceNames": names,
                    }
                    self.assertEqual(
                        expected,
                        access.protected_write(
                            rule, cluster_wide, {"fixture"}
                        ),
                    )

    def test_write_detection_includes_subresources_and_cluster_scope(self):
        cases = [
            ("apps", "deployments/scale", "update", False, True),
            ("", "pods/binding", "create", False, True),
            ("", "serviceaccounts/token", "create", False, True),
            ("", "nodes", "patch", True, True),
            ("", "*/status", "update", True, True),
            ("", "nodes/*", "patch", True, False),
            ("", "nodes", "patch", False, False),
            ("node.k8s.io", "runtimeclasses", "delete", True, True),
            ("*", "*", "*", False, True),
            ("", "pods", "list", True, False),
        ]
        for group, kind, verb, cluster_wide, expected in cases:
            with self.subTest(kind=kind, verb=verb, cluster_wide=cluster_wide):
                rule = {
                    "apiGroups": [group],
                    "resources": [kind],
                    "verbs": [verb],
                }
                self.assertEqual(
                    expected,
                    access.protected_write(rule, cluster_wide, {"fixture"}),
                )

    def test_cli_denies_untrusted_and_incomplete_evidence(self):
        self.inventory["clusterrolebindings"].append(
            binding("other", "writers", account("untrusted"))
        )
        with TemporaryDirectory() as directory:
            for name, items in self.inventory.items():
                file = Path(directory) / f"{name}.json"
                file.write_text(json.dumps({"items": items}))
                file.chmod(0o600)
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(1, access.main([directory]))
            self.assertEqual(
                "untrusted",
                json.loads(output.getvalue())["untrusted"][0]["name"],
            )
            (Path(directory) / "tokens.json").unlink()
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(1, access.main([directory]))
            self.assertEqual(
                "access_unavailable", json.loads(output.getvalue())["code"]
            )
