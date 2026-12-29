"""The user of the refresh gets the rights that it uses, and no more."""

import itertools
import subprocess
from pathlib import Path

from depositarai.operations.shared import kubernetes_yaml
from tests.support.handbook import commands_under

from .render import (
    NAMESPACE,
    OnlyIndexChart,
    RenderedChart,
    helm,
)

# Each verb is one kubectl call of the refresh, the hourly check or the notice.
REFRESH_RIGHTS = {
    "ClusterRole": {"nodes": {"list"}, "pods": {"list"}},
    "Role": {
        "endpointslices.discovery.k8s.io": {"list"},
        "deployments.apps": {
            "get",
            "list",
            "watch",
            "create",
            "patch",
            "delete",
        },
        "configmaps": {"create", "delete"},
        "secrets": {"create", "delete"},
        "services/conversation-api": {"get", "patch"},
        "configmaps/test-withdrawals": {"get", "patch"},
        "configmaps/test-notice": {"get", "patch"},
    },
}


def rights(role):
    """Return the verbs of a Role for each resource, or each named object."""
    found = {}
    for rule in role["rules"]:
        for group, resource, name in itertools.product(
            rule["apiGroups"],
            rule["resources"],
            rule.get("resourceNames", [None]),
        ):
            key = f"{resource}.{group}" if group else resource
            key = f"{key}/{name}" if name else key
            found.setdefault(key, set()).update(rule["verbs"])
    return found


DENIED = [
    "create secrets --all-namespaces",
    "get configmaps",
    "get secrets",
    "patch configmaps",
    "patch secrets",
]


def refresh_questions(missing=""):
    commands = commands_under(
        "nightly-refresh.md", "Rights in the cluster", block=2
    )
    fake = Path(__file__).parents[1] / "fixtures/rights_questions.sh"
    names = (
        "SITE_NAMESPACE=2027 REFRESH_KUBECONFIG=fixture "
        "list_name=test-withdrawals notice_name=test-notice\n"
    )
    return subprocess.run(
        [
            *("bash", "-c", fake.read_text() + names + commands),
            *("rights", missing, *DENIED),
        ],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )


class RefreshRightsTests(RenderedChart):
    def test_refresh_user_gets_exactly_the_rights_it_uses(self):
        self.assertNotIn("rbac.authorization.k8s.io", self.render)
        self.assertEqual(self.render, helm("--set", "refresh=null").stdout)
        result = helm("--set-string", "refresh.user=fixture-refresh")
        self.assertEqual(0, result.returncode, result.stderr)
        objects = list(kubernetes_yaml.objects(result.stdout))
        added = [item for item in objects if item not in self.objects]
        self.assertEqual(
            self.objects, [item for item in objects if item in self.objects]
        )
        roles = {item["kind"]: item for item in added}
        self.assertEqual(4, len(added))
        for kind, metadata in (
            ("ClusterRole", {"name": "shadow-refresh-capacity-reader"}),
            ("Role", {"name": "shadow-refresh", "namespace": NAMESPACE}),
        ):
            name = metadata["name"]
            role, binding = roles[kind], roles[kind + "Binding"]
            self.assertEqual(metadata, role["metadata"])
            self.assertEqual(REFRESH_RIGHTS[kind], rights(role))
            self.assertEqual(metadata, binding["metadata"])
            group = "rbac.authorization.k8s.io"
            self.assertEqual(
                {"apiGroup": group, "kind": kind, "name": name},
                binding["roleRef"],
            )
            self.assertEqual(
                [
                    {
                        "apiGroup": group,
                        "kind": "User",
                        "name": "fixture-refresh",
                    }
                ],
                binding["subjects"],
            )

        self.check_refresh_questions(roles)

    def check_refresh_questions(self, roles):
        grants = []
        for kind in REFRESH_RIGHTS:
            for resource, verbs in rights(roles[kind]).items():
                resource = resource.replace("services/", "service/")
                resource = resource.replace("configmaps/", "configmap/")
                if resource == "pods":
                    resource += " --all-namespaces"
                grants.extend(f"{verb} {resource}" for verb in verbs)
        result = refresh_questions()
        self.assertEqual(0, result.returncode)
        before, after = result.stdout.split("These must be no:\n")
        self.assertCountEqual(
            [f"{call}: yes" for call in grants], before.splitlines()
        )
        self.assertCountEqual(
            [f"{call}: no" for call in DENIED], after.splitlines()
        )
        self.assertCountEqual(grants + DENIED, result.stderr.splitlines())

    def test_missing_refresh_answer_stands_out(self):
        for question in ("get deployments.apps", "get secrets"):
            with self.subTest(question=question):
                result = refresh_questions(question)
                self.assertIn(f"{question}: ?", result.stdout.splitlines())
                self.assertEqual(24, len(result.stdout.splitlines()) - 1)

    def test_no_older_name_gives_an_account_the_rights_of_the_refresh(self):
        for name in (
            "refresh.capacityReader",
            "eligibility.writer",
            "notice.writer",
        ):
            with self.subTest(name=name):
                old = ("--set-string", f"{name}=fixture-reader")
                refused = helm(*old)
                self.assertNotEqual(0, refused.returncode)
                self.assertIn("additional properties", refused.stderr)
                unchecked = helm(*old, "--skip-schema-validation")
                self.assertEqual(self.render, unchecked.stdout)


class FirstStepTests(OnlyIndexChart):
    def test_refresh_user_needs_no_notice_while_the_index_is_built(self):
        result = self.render(
            "--set-string", "refresh.user=fixture-refresh,inputs.notice="
        )
        self.assertEqual(0, result.returncode, result.stderr)
        [role] = [
            item
            for item in kubernetes_yaml.objects(result.stdout)
            if item["kind"] == "Role"
        ]
        expected = dict(REFRESH_RIGHTS["Role"])
        del expected["configmaps/test-notice"]
        self.assertEqual(expected, rights(role))
