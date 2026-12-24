"""Render both steps of a trial with deploy/k3s/values-trial.yaml."""

import os
import unittest

import yaml

from tests.deployment.k3s.test_chart import (
    CPU_VALUES,
    DEPLOY,
    GPU_MODELS,
    STAGING_VALUES,
    assert_restricted,
    cpu_millicores,
    helm,
    validate,
)

TRIAL = ("-f", str(DEPLOY / "k3s/values-trial.yaml"))
BUILD = (*TRIAL, "-f", str(CPU_VALUES), "-f", str(STAGING_VALUES))
# The installation guide starts a site with these switches in one step.
RUNNING = (
    "--set",
    "cutover.enabled=true,cutover.nodeName=fixture,"
    "cutover.gpuEnabled=true,cutover.redisEnabled=true",
)
# The fixture names inputs that a trial doesn't have. Take them away.
START = (
    *TRIAL,
    *RUNNING,
    "--set-string",
    "inputs.entrySettings=,inputs.entryCredentials=,inputs.entryTLS=,"
    "inputs.entryMode=,inputs.antibotStore=,placement.gpuNodeLabel=",
)
SITE = (
    *RUNNING,
    "--set-string",
    "storage.className=,cutover.publicOrigin=https://office.example.test",
    "--set",
    "route.enabled=false",
)
ENTRY = {"public-edge", "public-entry", "antibot", "quota-redis"}
# Each way in which Kubernetes lets something outside the machine come in.
OUTSIDE = (
    "kind: ingress",
    "nodeport",
    "loadbalancer",
    "externalips",
    "hostport",
    "hostnetwork",
    "ipblock",
)
MEBIBYTES = {"Mi": 1, "Gi": 1024}


def render(*options):
    result = helm(*options)
    if result.returncode:
        raise AssertionError(result.stderr)
    return result.stdout


def pods(text):
    return [
        item["spec"]["template"]["spec"]
        for item in yaml.safe_load_all(text)
        if item["kind"] in {"Deployment", "StatefulSet", "Job"}
    ]


def containers(text):
    return {
        container["name"]: container
        for pod in pods(text)
        for container in pod.get("initContainers", []) + pod["containers"]
    }


def environment(container):
    return {item["name"]: item["value"] for item in container["env"]}


def amounts(resources):
    memory = resources["memory"]
    return (
        cpu_millicores(resources["cpu"]),
        int(memory[:-2]) * MEBIBYTES[memory[-2:]],
    )


class TrialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = render(*SITE)
        cls.start = render(*START)
        cls.steps = {"build": render(*BUILD), "start": cls.start}

    def test_kubernetes_accepts_both_steps(self):
        # The CI image has the schemas of the Job and its ConfigMap here.
        schemas = os.environ.get("K3S_STAGING_SCHEMAS")
        for step, text in self.steps.items():
            with self.subTest(step=step):
                result = validate(text, schemas)
                self.assertEqual(0, result.returncode, result.stdout)
                for pod in pods(text):
                    assert_restricted(self, pod)

    def test_nothing_listens_outside_the_machine(self):
        for step, text in self.steps.items():
            for word in OUTSIDE:
                with self.subTest(step=step, word=word):
                    self.assertNotIn(word, text.lower())

    def test_the_chart_brings_no_password(self):
        for text in self.steps.values():
            kinds = {item["kind"] for item in yaml.safe_load_all(text)}
            self.assertNotIn("Secret", kinds)

    def test_the_website_needs_nothing_of_the_public_entry(self):
        names = set(containers(self.start))
        self.assertEqual(names | ENTRY, set(containers(self.site)))
        for name in ("public-edge", "quota-redis", "entry-credentials"):
            self.assertIn(name, self.site)
            self.assertNotIn(name, self.start)
        web = environment(containers(self.start)["web"])
        self.assertEqual("http://127.0.0.1:18083", web["WEB_ORIGIN"])
        self.assertNotIn("WEB_NATIVE_PUBLIC_ORIGIN", web)
        self.assertNotIn("WEB_EDGE_SECRET_FILE", web)

    def test_the_models_share_the_card_without_a_plug_in(self):
        self.assertNotIn("nvidia.com/gpu", self.start)
        self.assertNotIn("depositarai-gpu", self.start)
        for pod in pods(self.start):
            [container] = pod["containers"]
            gpu = container["name"] in GPU_MODELS
            with self.subTest(container=container["name"]):
                self.assertEqual(
                    "nvidia" if gpu else None, pod.get("runtimeClassName")
                )
                self.assertEqual(
                    "all" if gpu else "void",
                    environment(container)["NVIDIA_VISIBLE_DEVICES"],
                )

    def test_it_reserves_less_and_keeps_the_limits(self):
        site = containers(self.site)
        for step, text in self.steps.items():
            reserved = []
            for name, container in containers(text).items():
                resources = container["resources"]
                requests = amounts(resources["requests"])
                limits = amounts(resources["limits"])
                reserved.append(requests)
                with self.subTest(step=step, container=name):
                    self.assertLessEqual(requests[0], limits[0])
                    self.assertLessEqual(requests[1], limits[1])
                    if step == "start":
                        self.assertEqual(
                            amounts(site[name]["resources"]["limits"]), limits
                        )
            cpu, memory = map(sum, zip(*reserved, strict=True))
            self.assertLessEqual(cpu, 3000)
            self.assertLessEqual(memory, 16 * 1024)

    def assert_refused(self, reason, *options):
        result = helm(*options)
        self.assertNotEqual(0, result.returncode)
        self.assertIn(reason, result.stderr)

    def test_visitors_need_the_public_entry_and_reserved_cards(self):
        for setting in (
            "publicEntry.enabled=false",
            "placement.sharedGPU=true",
        ):
            for way_in in (
                "route.enabled=true",
                "cutover.office.precheck=true",
                "cutover.office.enabled=true",
                "countryCollector.namespace=a,countryCollector.release=b,"
                "countryCollector.entrySettings=c",
            ):
                with self.subTest(setting=setting, way_in=way_in):
                    self.assert_refused(
                        "countryCollector require publicEntry.enabled=true "
                        "and placement.sharedGPU=false",
                        *SITE,
                        "--set",
                        f"{setting},{way_in}",
                    )

    def test_a_reservation_names_a_container(self):
        self.assert_refused(
            "the unknown container rerankre",
            "--set-string",
            "requests.rerankre.cpu=1",
        )

    def test_a_reservation_is_an_amount(self):
        for setting in ("cpu=", "cpu=0", "cpu=half", "memory=", "memory=1G"):
            with self.subTest(setting=setting):
                self.assert_refused(
                    f"at '/requests/web/{setting.partition('=')[0]}'",
                    *START,
                    "--set-string",
                    f"requests.web.{setting}",
                )

    def test_a_reservation_stays_within_the_limit(self):
        for setting, limit in (
            ("web.cpu=1001m", "1"),
            ("web.cpu=2", "1"),
            ("web.memory=513Mi", "512Mi"),
            ("web.memory=1Gi", "512Mi"),
            ("reranker.memory=21Gi", "20Gi"),
        ):
            name, _, quantity = setting.partition("=")
            with self.subTest(setting=setting):
                self.assert_refused(
                    f"requests.{name} is {quantity}, but the limit is {limit}",
                    *START,
                    "--set-string",
                    f"requests.{setting}",
                )

    def test_a_reservation_compares_with_the_limit_before_the_start(self):
        # Until the models and Redis run, the chart gives the rest less CPU.
        self.assert_refused(
            "cpu is 500m, but the limit is 200m",
            *START,
            "--set",
            "cutover.gpuEnabled=false,cutover.redisEnabled=false",
        )


if __name__ == "__main__":
    unittest.main()
