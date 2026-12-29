"""The variables and files from which each program knows its site."""

import tempfile
import unittest
from pathlib import Path

from depositarai.operations.deployment.public_entry.policy import (
    MODE_OPEN_FILE,
    SUMMARY_MODE_FILE,
)
from depositarai.operations.shared import kubernetes_yaml
from depositarai.website_backend.origin import validate_origin

from .render import (
    ORIGIN,
    RenderedChart,
    helm,
)


def test_site_labels_follow_the_chart_or_its_override():
    for name in ("depositarai", "depositarai-shadow"):
        options = (
            () if name == "depositarai" else ("--set", f"nameOverride={name}")
        )
        result = helm(*options)
        assert result.returncode == 0, result.stderr
        for row in kubernetes_yaml.objects(result.stdout):
            spec = row.get("spec", {})
            key = "app.kubernetes.io/name"
            if row["kind"] in {"Deployment", "StatefulSet"}:
                assert spec["template"]["metadata"]["labels"][key] == name
                assert spec["selector"]["matchLabels"][key] == name
            if row["kind"] == "Service":
                assert spec["selector"][key] == name
            if row["kind"] == "NetworkPolicy":
                labels = spec["podSelector"].get("matchLabels", {})
                assert labels.get(key, name) == name


class EnvironmentTests(RenderedChart):
    def test_the_website_reads_the_summary_switch_the_operator_sets(self):
        _, web = self.containers["web"]
        env = {row["name"]: row["value"] for row in web["env"]}
        self.assertEqual(SUMMARY_MODE_FILE, env["WEB_SUMMARY_MODE_FILE"])
        self.assertEqual(
            Path(MODE_OPEN_FILE).parent, Path(SUMMARY_MODE_FILE).parent
        )

    def test_the_logs_have_no_anubis_request_metadata(self):
        _, antibot = self.containers["antibot"]
        self.assertIn(
            {"name": "SLOG_LEVEL", "value": "ERROR+1"}, antibot["env"]
        )

    def test_only_the_api_and_website_report_the_release_commit(self):
        result = helm("--set-string", "sourceRevision=" + "e" * 40)
        self.assertEqual(0, result.returncode, result.stderr)
        entry = {"name": "SOURCE_REVISION", "value": "e" * 40}
        reporting = {
            container["name"]
            for item in kubernetes_yaml.objects(result.stdout)
            if item["kind"] in {"Deployment", "StatefulSet"}
            for container in item["spec"]["template"]["spec"]["containers"]
            if entry in container["env"]
        }
        self.assertEqual({"web", "conversation-api"}, reporting)
        self.assertNotEqual(
            0, helm("--set-string", "sourceRevision=main").returncode
        )

    def test_a_site_file_reaches_every_container_that_reads_it(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "site.json"
            # Helm must not read a brace in the file as a template.
            path.write_text('{"name": {"en": "{{ .Values.x }}"}}\n')
            given = path.read_text()
            readers = {"conversation-api", "reranker", "web"}
            for text in ("", given):
                setting = ("--set-file", f"site={path}") if text else ()
                result = helm(*setting)
                self.assertEqual(0, result.returncode, result.stderr)
                entry = {"name": "DEPOSITAR_SITE", "value": text}
                self.assertLessEqual(
                    readers,
                    {
                        container["name"]
                        for item in kubernetes_yaml.objects(result.stdout)
                        if item["kind"] in {"Deployment", "Job"}
                        for container in item["spec"]["template"]["spec"][
                            "containers"
                        ]
                        if entry in container.get("env", [])
                    },
                )

    def test_release_bindings_match_product_settings(self):
        pod, web = self.containers["web"]
        env = {item["name"]: item["value"] for item in web["env"]}
        origin = validate_origin(env["WEB_ORIGIN"])
        self.assertEqual("127.0.0.1", origin.hostname)
        self.assertEqual(ORIGIN, env["WEB_PUBLIC_ORIGIN"])
        self.assertEqual("session-redis", env["WEB_SESSION_REDIS_HOST"])
        self.assertNotIn("hostNetwork", pod)
        volume = next(
            v for v in pod["volumes"] if v["name"] == "entry-credentials"
        )
        self.assertEqual(
            "test-entry-credentials", volume["secret"]["secretName"]
        )
        for role in (
            "scope-model",
            "answer-model",
            "reranker",
            "filtered-embedding",
        ):
            with self.subTest(role=role):
                pod, container = self.containers[role]
                mount = next(
                    m
                    for m in container["volumeMounts"]
                    if m["name"] == "model-cache"
                )
                self.assertTrue(mount["readOnly"])
                volume = next(
                    v for v in pod["volumes"] if v["name"] == "model-cache"
                )
                self.assertTrue(volume["persistentVolumeClaim"]["readOnly"])

    def test_raw_questions_reach_the_logs_of_both_programs(self):
        enabled = helm(
            "--set", "rawQuestionEvents=true,logCleanupConfirmed=true"
        )
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        raw = {
            container["name"]: container["env"]
            for obj in kubernetes_yaml.objects(enabled.stdout)
            if obj["kind"] == "Deployment"
            for container in obj["spec"]["template"]["spec"]["containers"]
            if container["name"] in {"web", "conversation-api"}
        }
        for name in ("web", "conversation-api"):
            _, container = self.containers[name]
            self.assertIn(
                {"name": "DEPOSITAR_APP_EVENTS_RAW_TEXT", "value": "0"},
                container["env"],
            )
            self.assertIn(
                {"name": "DEPOSITAR_APP_EVENTS_RAW_TEXT", "value": "1"},
                raw[name],
            )


class SharedRecordTests(unittest.TestCase):
    def test_shared_records_need_their_deletion(self):
        result = helm("--set", "sharedSearches.enabled=true")
        self.assertNotEqual(0, result.returncode)
        self.assertIn(
            "requires sharedSearches.deletionTimerVerified", result.stderr
        )
        self.assertIn("hourly", result.stderr)

        self.assertIn("hourly", result.stderr)
