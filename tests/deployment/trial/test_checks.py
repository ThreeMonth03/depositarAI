"""A trial that can't work must say so before it changes anything."""

import os
import shutil
from unittest.mock import Mock, patch

from depositarai.operations.deployment.trial import checks, commands, inputs
from depositarai.operations.deployment.trial.commands import TrialError
from tests.deployment.trial.machine import REVISION, TrialCase


class GraphicsCardTests(TrialCase):
    def test_the_card_comes_before_everything_else(self):
        self.machine.cards = ["NVIDIA GeForce RTX 4070, 12282, 11990"]
        reason = self.refused()
        self.assertIn("at least 20,470 MiB", reason)
        self.assertIn(
            "RTX 4070 with 12,282 MiB, of which 11,990 MiB are free", reason
        )
        self.assertEqual(
            [["nvidia-smi"]], [call[:1] for call in self.machine.calls]
        )
        self.assert_untouched()

    def test_no_card_or_an_unknown_one_stops_too(self):
        for cards, words in (
            ([], "Found: no card"),
            (["NVIDIA GH200, [N/A], [N/A]"], "doesn't say how much memory"),
        ):
            with self.subTest(words=words):
                self.machine.cards = cards
                self.assertIn(words, self.refused())
        self.machine.missing_programs = {"nvidia-smi"}
        self.assertIn("no driver for it", self.refused())
        self.assert_untouched()

    def test_other_programs_on_the_card_count_only_before_the_first_start(
        self,
    ):
        busy = "NVIDIA GeForce RTX 5090, 32607, 9000"
        self.machine.cards = [busy]
        self.assertIn("9,000 MiB are free", self.refused())
        self.machine.cards = ["NVIDIA GeForce RTX 5090, 32607, 32000"]
        self.started()
        self.machine.cards = [busy]
        self.started()

    def test_a_card_that_may_be_too_small_only_gets_a_warning(self):
        for free, words in (
            (24_000, "This may be too little"),
            (27_524, "This should be enough"),
        ):
            with self.subTest(free=free):
                self.machine.cards = [f"NVIDIA RTX, 32000, {free}"]
                self.assertIn(words, checks.graphics_card(first=True))

    def test_several_cards_count_together(self):
        self.machine.cards = ["NVIDIA RTX, 16376, 16000"] * 2
        self.assertIn(
            "This should be enough", checks.graphics_card(first=True)
        )


class ProblemTests(TrialCase):
    def assert_problem(self, *words):
        reason = self.refused()
        self.assertIn("Nothing was changed.", reason)
        for word in words:
            self.assertIn(word, reason)
        self.assert_untouched()

    def test_all_problems_come_at_once(self):
        self.machine.missing_programs = {"htpasswd", "helm"}
        self.revision.side_effect = ValueError("product_source_dirty")
        self.site_file.write_text('{"address": "ftp://example.test"}')
        self.replace(checks.models.preparation, "SCOPE_WEIGHTS_URL", "")
        self.replace(checks.os, "getuid", return_value=0)
        self.assert_problem(
            "The program htpasswd is missing",
            "The program helm is missing",
            "The checkout has changes of its own",
            "The site file:",
            "We haven't published the model yet",
            "Run this as an ordinary user",
        )

    def test_the_folder_must_be_new_and_private(self):
        self.folder.mkdir(mode=0o700)
        (self.folder / "thesis.txt").touch()
        self.assertIn("must be new or empty", self.refused())
        (self.folder / "thesis.txt").unlink()
        self.folder.chmod(0o750)
        self.assertIn("chmod 700", self.refused())
        self.folder.rmdir()
        self.root.chmod(0o770)
        self.assert_problem("Other users can change a folder on the way")

    def test_a_start_that_was_killed_at_once_can_be_repeated(self):
        self.folder.mkdir(mode=0o700)
        with (
            self.assertRaises(KeyboardInterrupt),
            patch.object(os, "replace", side_effect=KeyboardInterrupt),
            patch.object(os, "unlink"),
        ):
            inputs.write(self.folder / "trial.json", "{}")
        [left] = self.folder.iterdir()
        self.assertNotEqual("trial.json", left.name)
        self.started()

    def test_the_folder_above_must_exist(self):
        self.folder = self.root / "missing/trial"
        self.assert_problem("doesn't exist")

    def test_the_disk_must_have_space(self):
        rancher = self.root / "rancher"
        rancher.mkdir()
        self.replace(checks, "K3S", rancher)
        self.disk.return_value.free = 69 * checks.GB
        self.assert_problem(
            f"{self.root} and {rancher}: 70 GB of free space are needed, and "
            "69 GB are free"
        )
        self.disk.return_value.free = 70 * checks.GB
        self.started()

    def test_the_cluster_must_fit(self):
        status = self.machine.node["status"]
        status["conditions"][0]["status"] = "Unknown"
        status["nodeInfo"]["machineID"] = "another"
        status["allocatable"] = {"cpu": "2500m", "memory": "8Gi"}
        del self.machine.objects["runtimeclass", "nvidia"]
        self.assert_problem(
            "isn't Ready",
            "runs on another machine",
            "The cluster can give 2.5 and 8.0",
            "no RuntimeClass nvidia",
        )

    def test_the_cluster_has_one_machine(self):
        self.machine.objects["node", "second"] = self.machine.node
        self.assert_problem("The cluster has 2 machines")

    def test_it_never_takes_over_another_site(self):
        for label in ({}, {checks.MARK_LABEL: "0" * 16}):
            with self.subTest(label=label):
                self.machine.objects["namespace", "depositarai-shadow"] = {
                    "metadata": {"labels": label}
                }
                self.assert_problem("The cluster has a site already")
        del self.machine.objects["namespace", "depositarai-shadow"]
        self.machine.node["metadata"]["labels"][checks.NODE_LABEL] = "a"
        self.assert_problem("The cluster has a site already")

    def test_a_second_start_needs_the_cluster_of_the_first(self):
        self.started()
        system = self.machine.objects["namespace", "kube-system"]
        system["metadata"]["uid"] = "second-cluster"
        self.machine.calls.clear()
        self.assertIn("is in another cluster", self.refused())
        self.assertIsNone(self.machine.step("apply"))

    def test_a_copy_of_the_folder_is_refused(self):
        self.started()
        copy = self.root / "copy"
        shutil.copytree(self.folder, copy)
        self.machine.calls.clear()
        for action in ("start", "remove"):
            options = [f"--folder={copy}"]
            if action == "start":
                options.append(f"--site={self.site_file}")
            with self.subTest(action=action):
                status, _, err = self.invoke(action, *options)
                self.assertEqual(1, status)
                self.assertIn(f"was made in {self.folder}", err)
        self.assertEqual([], self.machine.calls)

    def test_kubectl_and_helm_need_the_same_cluster(self):
        del checks.os.environ["KUBECONFIG"]
        self.assert_problem("Set KUBECONFIG")

    def test_a_trial_keeps_its_commit_and_its_site(self):
        self.started()
        calls = len(self.machine.calls)
        self.revision.return_value = "d" * 40
        self.site_file.write_text(
            self.site_file.read_text().replace("depositar", "another")
        )
        reason = self.refused()
        self.assertIn(f"belongs to commit {REVISION}", reason)
        self.assertIn("made with another site file", reason)
        for call in self.machine.calls[calls:]:
            self.assertIn(call[0], {"nvidia-smi", "kubectl"})
            self.assertNotIn("apply", call)


class CommandTests(TrialCase):
    def setUp(self):
        self.real = commands.run
        super().setUp()

    def test_an_error_has_the_last_words_of_the_program(self):
        for script in ("echo why >&2; exit 3", "echo why; exit 3"):
            with (
                self.subTest(script=script),
                self.assertRaisesRegex(TrialError, "^sh failed: why$"),
            ):
                self.real("sh", "-c", script)
        with self.assertRaisesRegex(TrialError, "no answer after 0.1 sec"):
            self.real("sleep", "9", timeout=0.1)

    def test_a_program_gets_data_and_variables(self):
        script = 'printf "%s " "$NAME"; cat'
        for data, seen in (("text", "a text"), ("", "a ")):
            with self.subTest(data=data):
                self.assertEqual(
                    seen,
                    self.real(
                        "sh", "-c", script, data=data, env={"NAME": "a"}
                    ),
                )

    def test_waiting_has_an_end(self):
        self.clock.monotonic = Mock(side_effect=[0, 60, 120])
        with self.assertRaisesRegex(TrialError, r"No Pod \(after 2 minutes"):
            commands.wait_for(lambda: "No Pod", 120)
        self.clock.sleep.assert_called_once()
