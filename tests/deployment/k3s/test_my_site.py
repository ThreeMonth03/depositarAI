"""Render both steps of an installation with deploy/k3s/my-site.yaml."""

import json
import unittest

import yaml

from depositarai.operations.shared.paths import repository_root
from tests.deployment.k3s.test_chart import (
    DEPLOY,
    cpu_millicores,
    helm,
)

RUNNING = (
    "--set",
    "cutover.enabled=true,cutover.nodeName=fixture,"
    "cutover.gpuEnabled=true,cutover.redisEnabled=true",
)
# The fixture names inputs and labels that this site doesn't have.
START = (
    "-f",
    str(DEPLOY / "k3s/my-site.yaml"),
    *RUNNING,
    "--set-string",
    "storage.className=,inputs.entrySettings=,inputs.entryCredentials=,"
    "inputs.entryTLS=,inputs.entryMode=,placement.gpuNodeLabel=,"
    "placement.dataNodeLabel=",
    "--set",
    "route.enabled=false",
)
BUILD = (*START, "--set", "onlyIndex=true")
SITE = (
    *RUNNING,
    "--set-string",
    "storage.className=,cutover.publicOrigin=https://office.example.test",
    "--set",
    "route.enabled=false",
)
ENTRY = {"public-edge", "public-entry", "antibot", "quota-redis"}
ELSEWHERE = {"answer-model", "scope-model", "reranker"}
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


class MySiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = render(*SITE)
        cls.start = render(*START)
        cls.steps = {"build": render(*BUILD), "start": cls.start}

    def test_the_chart_brings_no_password(self):
        for text in self.steps.values():
            kinds = {item["kind"] for item in yaml.safe_load_all(text)}
            self.assertNotIn("Secret", kinds)

    def test_the_website_needs_nothing_of_the_public_entry(self):
        names = set(containers(self.start))
        self.assertEqual(names | ENTRY | ELSEWHERE, set(containers(self.site)))
        for name in ("public-edge", "quota-redis", "entry-credentials"):
            self.assertIn(name, self.site)
            self.assertNotIn(name, self.start)
        web = environment(containers(self.start)["web"])
        origin = web["WEB_ORIGIN"]
        self.assertEqual("http://127.0.0.1:18083", origin)
        listener = "deploy/config/web-nginx/website-private.conf"
        text = (repository_root() / listener).read_text()
        self.assertIn(f"return 302 {origin}$request_uri;", text)
        self.assertNotIn("WEB_NATIVE_PUBLIC_ORIGIN", web)
        self.assertNotIn("WEB_EDGE_SECRET_FILE", web)

    def test_it_needs_no_card_and_no_label(self):
        for word in ("nvidia.com/gpu", "runtimeClassName", "nodeSelector:"):
            self.assertNotIn(word, self.start)

    def test_the_search_works_without_the_reranker(self):
        api = environment(containers(self.start)["conversation-api"])
        self.assertEqual("0", api["SEARCH_API_RERANK_ENABLED"])
        self.assertNotIn("reranker", self.start)
        site = environment(containers(self.site)["conversation-api"])
        self.assertEqual("1", site["SEARCH_API_RERANK_ENABLED"])

    def test_a_reranker_that_is_off_has_no_place(self):
        for place in ("address=http://172.20.0.4:8001", "device=0"):
            with self.subTest(place=place):
                self.assert_refused(
                    "models.reranker is off, so it can't have",
                    *START,
                    "--set-string",
                    f"models.reranker.{place}",
                )

    def test_a_folder_needs_a_site_on_this_machine(self):
        self.assert_refused(
            "storage.folder requires cutover and an empty storage.className",
            "--set-string",
            "storage.folder=/srv/example",
        )

    def test_the_site_is_a_table_or_a_text(self):
        """Our own releases name a file, which Helm reads as text."""
        text = '{"address": "https://ckan.example.org"}'
        for option in ("--set-literal", "--set-json"):
            with self.subTest(option=option):
                site = containers(render(*SITE, option, f"site={text}"))
                sent = environment(site["web"])["DEPOSITAR_SITE"]
                self.assertEqual(json.loads(text), json.loads(sent))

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
            self.assertLessEqual(memory, 8 * 1024)

    def assert_refused(self, reason, *options):
        result = helm(*options)
        self.assertNotEqual(0, result.returncode)
        self.assertIn(reason, result.stderr)

    def test_visitors_need_the_public_entry(self):
        for way_in in (
            "route.enabled=true",
            "cutover.office.precheck=true",
            "cutover.office.enabled=true",
            "countryCollector.namespace=a,countryCollector.release=b,"
            "countryCollector.entrySettings=c",
        ):
            with self.subTest(way_in=way_in):
                self.assert_refused(
                    "countryCollector require publicEntry.enabled=true",
                    *SITE,
                    "--set",
                    f"publicEntry.enabled=false,{way_in}",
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
                    *SITE,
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
