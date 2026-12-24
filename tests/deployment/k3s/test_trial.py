"""Render both steps of a trial with the values that its command makes."""

import json
import os
import tempfile
import unittest
from pathlib import Path

import yaml

from depositarai.operations.deployment.trial import (
    catalog,
    chart,
    checks,
    inputs,
    run,
)
from tests.deployment.k3s.test_chart import (
    DEPLOY,
    GPU_MODELS,
    assert_restricted,
    cpu_millicores,
    helm,
    validate,
)
from tests.deployment.trial.machine import (
    CATALOG,
    IMAGES,
    REVISION,
    TrialCase,
)
from tests.deployment.trial.machine import SITE as SITE_FILE

TRIAL = ("-f", str(DEPLOY / "k3s/values-trial.yaml"))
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
    "inputs.entryMode=,placement.gpuNodeLabel=",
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


def render(*options, **settings):
    result = helm(*options, **settings)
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


def mounted(text):
    """Yield the kind, the name and the key of what the containers read."""
    for item in yaml.safe_load_all(text):
        if item["kind"] not in {"Deployment", "StatefulSet", "Job"}:
            continue
        pod = item["spec"]["template"]["spec"]
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        for container in pod.get("initContainers", []) + pod["containers"]:
            for mount in container["volumeMounts"]:
                volume, key = volumes.get(mount["name"]), mount.get("subPath")
                if volume is None:
                    claim = f"{mount['name']}-{item['metadata']['name']}-0"
                    yield "persistentvolumeclaim", claim, None
                elif "persistentVolumeClaim" in volume:
                    claim = volume["persistentVolumeClaim"]["claimName"]
                    yield "persistentvolumeclaim", claim, None
                elif "configMap" in volume:
                    yield "configmap", volume["configMap"]["name"], key
                elif "secret" in volume:
                    yield "secret", volume["secret"]["secretName"], key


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
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.trial = inputs.Trial(
            folder=folder,
            mark="0123456789abcdef",
            cluster="first-cluster",
            revision=REVISION,
            site=SITE_FILE,
            images=IMAGES,
        )
        cls.values = inputs.values(cls.trial, "fixture", CATALOG)
        (folder / chart.VALUES).write_text(json.dumps(cls.values))
        cls.steps = {
            step: render(*chart.options(folder, *switches), fixture=False)
            for step, switches in {
                "prepare": (catalog.BUILD, "catalogStaging.suspend=true"),
                "build": (catalog.BUILD, "catalogStaging.suspend=false"),
                "start": run.SERVE,
            }.items()
        }
        cls.start = cls.steps["start"]

    def test_kubernetes_accepts_both_steps(self):
        # The CI image has the schemas of the Job and its ConfigMap here.
        schemas = os.environ.get("K3S_STAGING_SCHEMAS")
        for step, text in self.steps.items():
            with self.subTest(step=step):
                result = validate(text, schemas)
                self.assertEqual(0, result.returncode, result.stdout)
                for pod in pods(text):
                    assert_restricted(self, pod)

    def test_every_part_runs(self):
        for step, text in self.steps.items():
            for item in yaml.safe_load_all(text):
                if item["kind"] in {"Deployment", "StatefulSet"}:
                    name = item["metadata"]["name"]
                    with self.subTest(step=step, name=name):
                        self.assertEqual(1, item["spec"]["replicas"])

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
            self.assertLessEqual(cpu, checks.CPU * 1000)
            self.assertLessEqual(memory, checks.MEMORY_GIB * 1024)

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


class InputTests(TrialCase):
    def test_the_command_makes_everything_that_the_containers_read(self):
        self.started()
        made = self.machine.objects
        for switches in ([catalog.BUILD], run.SERVE):
            options = chart.options(self.folder, *switches)
            text = render(*options, fixture=False)
            found = set(mounted(text))
            self.assertGreater(len(found), 5)
            for kind, name, key in found:
                # The chart makes the settings of the Job itself.
                if name.startswith("catalog-staging-inputs-"):
                    continue
                with self.subTest(kind=kind, name=name, key=key):
                    self.assertIn((kind, name), made)
                    if key is not None:
                        self.assertIn(key, made[kind, name]["data"])


if __name__ == "__main__":
    unittest.main()
