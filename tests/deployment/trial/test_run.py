"""Start, continue and remove a trial on a stand-in for the machine."""

import base64
import builtins
import json
import re
from unittest.mock import Mock, patch

from depositarai.operations.deployment.trial import checks, inputs
from tests.deployment.trial.machine import (
    CHECKPOINT,
    COMPLETE,
    HOSTNAME,
    REVISION,
    TrialCase,
)

NAMESPACE = ("namespace", "depositarai-shadow")
KEY = re.compile(r"[0-9a-f]{64}")


class StartTests(TrialCase):
    def test_the_steps_come_in_order(self):
        output = self.started()
        steps = [
            self.machine.step(*words)
            for words in (
                ("nvidia-smi",),
                ("get", "nodes"),
                ("first-catalog", "download"),
                ("bash", "embeddinggemma"),
                ("apply",),
                ("helm", "catalogStaging.suspend=true"),
                ("helm", "catalogStaging.suspend=false"),
                ("logs",),
                ("first-catalog", "create-user"),
                ("helm", "cutover.enabled=true"),
                ("/api/turn",),
            )
        ]
        self.assertNotIn(None, steps)
        self.assertEqual(sorted(steps), steps)
        self.assertIn("The first search found 1 datasets.", output)
        self.assertTrue(
            output.endswith(
                "  kubectl --namespace depositarai-shadow port-forward "
                "--address=127.0.0.1 deployment/web-nginx 18083:8080\n\n"
                "Then go to http://127.0.0.1:18083 in a browser on this "
                "machine.\n"
            )
        )

    def test_every_secret_is_new_and_stays_in_the_folder(self):
        output = self.started()
        found = {
            path.read_text()
            for path in self.folder.iterdir()
            if path.is_file() and KEY.fullmatch(path.read_text())
        }
        self.assertEqual(3, len(found))
        shown = output + json.dumps(self.machine.calls)
        shown += (self.folder / "values.json").read_text()
        for secret in found:
            self.assertNotIn(secret, shown)
        self.assertEqual(0o700, self.folder.stat().st_mode & 0o777)

    def test_the_cluster_gets_the_secrets_that_the_folder_has(self):
        self.started()
        for name, key, file in (
            (inputs.ADMIN, "opensearch_admin_password", "index-admin"),
            ("trial-sessions", "session_redis_password", "sessions-password"),
            ("trial-query", "api_key", "api-key"),
            (
                "trial-query",
                "index_query_password",
                "query/index-query-password",
            ),
        ):
            data = self.machine.objects["secret", name]["data"]
            self.assertEqual(
                (self.folder / file).read_bytes(), base64.b64decode(data[key])
            )

    def test_the_volumes_are_folders_of_the_trial(self):
        self.started()
        mark = self.machine.values["placement"]["dataNodeLabel"]
        labels = self.machine.node["metadata"]["labels"]
        self.assertEqual({checks.NODE_LABEL: mark} | HOSTNAME, labels)
        for claim, (name, _) in inputs.VOLUMES.items():
            volume = self.machine.objects["persistentvolumeclaim", claim]
            volume = self.machine.objects[
                "persistentvolume", volume["spec"]["volumeName"]
            ]
            self.assertIn(mark, volume["metadata"]["name"])
            path = self.folder / name
            if name == "bundle":
                path = self.folder / "cache/bundle"
            self.assertEqual(str(path), volume["spec"]["local"]["path"])
            self.assertIn(
                HOSTNAME["kubernetes.io/hostname"], json.dumps(volume["spec"])
            )
            self.assertTrue(path.is_dir())
        self.assertTrue((self.folder / "dictionary/mapping.txt").exists())

    def test_a_second_start_uses_everything_again(self):
        self.started()
        before = {
            path: path.read_bytes()
            for path in self.folder.rglob("*")
            if path.is_file()
        }
        self.machine.calls.clear()
        self.images.reset_mock()
        self.assertEqual(0, self.start()[0])
        self.images.assert_not_called()
        self.assertIsNone(self.machine.step("first-catalog", "download"))
        self.assertIsNone(self.machine.step("catalogStaging.enabled=true"))
        self.assertIsNotNone(self.machine.step("/api/turn"))
        for path, content in before.items():
            self.assertEqual(content, path.read_bytes(), path)

    def test_nobody_agrees_to_the_long_build(self):
        for answer, words in ((["n"], "Stopped."), (EOFError, "add --yes")):
            with self.subTest(words=words):
                question = self.replace(builtins, "input", side_effect=answer)
                self.assertIn(words, self.refused())
                question.assert_called_once()
                self.assertIsNone(self.machine.step("apply"))
                self.assertIsNone(self.machine.step("bash"))

    def test_the_question_says_how_long_it_takes(self):
        self.replace(builtins, "input", return_value="y")
        status, output, _ = self.start()
        self.assertEqual(0, status)
        self.assertIn("2 datasets", output)
        self.assertIn("3,400 vectors", output)
        self.assertIn("about 2.0 hours", output)

    def test_the_build_takes_as_many_runs_as_it_needs(self):
        self.machine.job_outputs = [
            json.dumps(CHECKPOINT),
            "a warning\n" + json.dumps(COMPLETE),
        ]
        self.started()
        self.assertEqual([], self.machine.job_outputs)
        deleted = self.machine.step("delete", "job")
        self.assertGreater(deleted, self.machine.step("logs"))

    def test_a_failed_build_says_why_and_can_go_on(self):
        self.machine.job_outputs = ["no space left on the disk"]
        self.assertIn("no space left on the disk", self.refused("--yes"))
        self.assertNotIn(("job", "catalog-staging"), self.machine.objects)
        self.machine.job_outputs = [json.dumps(COMPLETE)]
        self.started()

    def test_it_waits_for_a_build_that_runs_already(self):
        self.machine.job_outputs = ["stopped"]
        self.refused("--yes")
        self.machine.objects["job", "catalog-staging"] = {
            "spec": {"suspend": False},
            "status": {"conditions": [{"type": "Complete", "status": "True"}]},
        }
        self.machine.calls.clear()
        self.machine.job_outputs = [json.dumps(COMPLETE)]
        self.started()
        self.assertIsNone(self.machine.step("catalogStaging.enabled=true"))

    def test_a_build_that_somebody_deleted_ends_the_wait(self):
        with patch.object(self.machine, "helm", return_value=""):
            self.assertIn("catalog-staging not found", self.refused("--yes"))

    def test_it_says_which_part_is_not_ready(self):
        old = {"observedGeneration": 1, "updatedReplicas": 1}
        waiting = {"state": {"waiting": {"reason": "ImagePullBackOff"}}}
        self.machine.objects["pod", "reranker-1"] = {
            "metadata": {"name": "reranker-1"},
            "status": {"containerStatuses": [waiting]},
        }
        for status in (
            {},
            # These numbers still belong to the version before.
            old | {"readyReplicas": 1},
            old | {"observedGeneration": 2},
        ):
            self.machine.objects["deployments,statefulset", "reranker"] = {
                "metadata": {"name": "reranker", "generation": 2},
                "spec": {"replicas": 1},
                "status": status,
            }
            self.clock.monotonic = Mock(side_effect=[0, 10**6])
            with self.subTest(status=status):
                self.assertIn(
                    "Not ready: reranker. ImagePullBackOff",
                    self.refused("--yes"),
                )

    def test_a_search_waits_for_the_models(self):
        ready = self.machine.replies
        self.machine.replies = {"result": {"status": "unavailable"}}

        def load(_):
            self.machine.replies = ready

        self.clock.sleep.side_effect = load
        self.assertIn("found 1 datasets", self.started())
        self.clock.sleep.assert_called_once()


class ModelTests(TrialCase):
    def test_each_file_has_an_address_and_a_digest(self):
        self.started()
        files = [call[2:] for call in self.machine.calls if call[0] == "bash"]
        self.assertEqual(8, len(files))
        for address, digest, _ in files:
            self.assertRegex(address, "^https://[^/]+/.+")
            self.assertNotRegex(address, "/(blob|tree)/")
            self.assertRegex(digest, KEY)
        for path in (self.folder / "models").rglob("*"):
            self.assertEqual(0, path.stat().st_mode & 0o077, path)
        # The stores have their own copies.
        kept = {path.name for path in (self.folder / "models").iterdir()}
        self.assertEqual({"api", "embedding", "reranker"}, kept)

    def test_a_changed_file_stops_the_start(self):
        self.started()
        self.digest.side_effect = ValueError("model artifact digest mismatch")
        self.assertIn("digest mismatch. Delete the file", self.refused())


class RemoveTests(TrialCase):
    def remove(self, *options):
        return self.invoke("remove", f"--folder={self.folder}", *options)

    def test_only_the_trial_goes_away(self):
        self.started()
        password = (self.folder / "index-admin").read_text()
        others = {
            ("node", "fixture"),
            ("runtimeclass", "nvidia"),
            ("namespace", "kube-system"),
        }
        self.machine.objects["persistentvolume", "another"] = {}
        status, output, err = self.remove()
        self.assertEqual((0, ""), (status, err))
        self.assertEqual(
            others | {("persistentvolume", "another")},
            set(self.machine.objects),
        )
        self.assertEqual(HOSTNAME, self.machine.node["metadata"]["labels"])
        self.assertEqual(
            ["models"], [path.name for path in self.folder.iterdir()]
        )
        self.assertIn("Its models are still", output)
        # A new trial finds the models, and makes a new password.
        self.machine.calls.clear()
        self.machine.job_outputs = [json.dumps(COMPLETE)]
        self.started()
        self.assertIsNone(self.machine.step("bash", "reranker"))
        self.assertNotEqual(
            password, (self.folder / "index-admin").read_text()
        )

    def test_the_models_go_too_if_somebody_says_so(self):
        self.started()
        self.assertEqual(0, self.remove("--data")[0])
        self.assertFalse(self.folder.exists())

    def test_it_keeps_a_site_that_it_did_not_make(self):
        self.started()
        self.machine.objects[NAMESPACE]["metadata"]["labels"] = {}
        self.machine.calls.clear()
        status, _, err = self.remove("--data")
        self.assertEqual(1, status)
        self.assertIn("Nothing was removed", err)
        self.assertIsNone(self.machine.step("delete"))
        self.assertTrue((self.folder / "trial.json").exists())

    def test_it_does_not_ask_another_cluster(self):
        self.started()
        self.machine.node["status"]["nodeInfo"]["machineID"] = "another"
        status, _, err = self.remove()
        self.assertEqual(1, status)
        self.assertIn("runs on another machine", err)
        self.assertTrue((self.folder / "index").exists())

    def test_it_keeps_the_record_if_the_cluster_is_another(self):
        self.started()
        system = self.machine.objects["namespace", "kube-system"]
        system["metadata"]["uid"] = "second-cluster"
        del self.machine.objects[NAMESPACE]
        status, _, err = self.remove("--data")
        self.assertEqual(1, status)
        self.assertIn("is in another cluster", err)
        self.assertTrue((self.folder / "trial.json").exists())
        self.assertTrue((self.folder / "index-admin").exists())

    def test_it_never_follows_a_link(self):
        self.started()
        outside = self.root / "outside"
        outside.mkdir(mode=0o500)
        (self.folder / "link").symlink_to(outside)
        self.assertEqual(0, self.remove("--data")[0])
        self.assertEqual(0o500, outside.stat().st_mode & 0o777)

    def test_a_folder_without_a_trial_is_left_alone(self):
        self.folder.mkdir()
        (self.folder / "thesis.txt").touch()
        status, _, err = self.remove("--data")
        self.assertEqual(1, status)
        self.assertIn("holds no trial", err)
        self.assertTrue((self.folder / "thesis.txt").exists())
        self.assertEqual([], self.machine.calls)

    def test_a_removal_that_broke_off_goes_on(self):
        self.started()
        del self.machine.objects[NAMESPACE]
        self.assertEqual(0, self.remove()[0])


class LockTests(TrialCase):
    def test_two_commands_never_work_in_one_folder(self):
        self.started()
        with inputs.private_io.locked_directory(self.folder):
            for action in ("start", "remove"):
                with self.subTest(action=action):
                    options = [f"--folder={self.folder}"]
                    if action == "start":
                        options.append(f"--site={self.site_file}")
                    status, _, err = self.invoke(action, *options)
                    self.assertEqual(1, status)
                    self.assertIn("Another trial command", err)

    def test_the_record_names_the_commit(self):
        self.started()
        record = json.loads((self.folder / "trial.json").read_text())
        self.assertEqual(REVISION, record["revision"])
