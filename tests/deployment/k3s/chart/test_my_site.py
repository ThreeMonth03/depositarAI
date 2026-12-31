"""Render both steps of an installation with deploy/k3s/my-site/site.yaml."""

import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import yaml

from depositarai.operations.deployment import site_yaml
from depositarai.operations.deployment.release import (
    commands,
    helm_errors,
    settings,
)
from depositarai.operations.shared import kubernetes_yaml
from depositarai.operations.shared.paths import repository_root
from depositarai.site import read_site

from .render import (
    DEPLOY,
    LISTENER,
    OnlyIndexChart,
    containers,
    cpu_millicores,
    environment,
    helm,
    render,
)

# The fixture has an address and inputs that this site doesn't have.
START = (
    "-f",
    str(DEPLOY / "k3s/my-site/site.yaml"),
    "--set-string",
    "inputs.entrySettings=,inputs.entryCredentials=,inputs.entryTLS=,"
    "inputs.entryMode=,entry.origin=",
)
BUILD = (*START, "--set", "onlyIndex=true")
ENTRY = {"public-edge", "public-entry", "antibot", "quota-redis"}
ELSEWHERE = {"answer-model", "scope-model", "reranker"}
MEBIBYTES = {"Mi": 1, "Gi": 1024}
SITE = {
    "address": "https://ckan.example.org",
    "name": {"zh": "開放資料", "en": "Open Data"},
}


def amounts(resources):
    memory = resources["memory"]
    return (
        cpu_millicores(resources["cpu"]),
        int(memory[:-2]) * MEBIBYTES[memory[-2:]],
    )


class MySiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = render()
        cls.start = render(*START)
        cls.steps = {"build": render(*BUILD), "start": cls.start}

    def test_handbook_page(self):
        guide = Path("docs/guide/operations/another-ckan-site.md").read_text()
        example = guide.split("```yaml\npage:", 1)[1].split("```", 1)[0]
        values = yaml.safe_load("page:" + example)
        self.assertIn("description", values["page"])
        with tempfile.NamedTemporaryFile("w") as file:
            yaml.safe_dump(values, file)
            file.flush()
            render(*START, "-f", file.name)

    def test_the_chart_brings_no_password(self):
        for text in self.steps.values():
            kinds = {item["kind"] for item in kubernetes_yaml.objects(text)}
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
        self.assertNotIn("WEB_PUBLIC_ORIGIN", web)
        self.assertNotIn("WEB_EDGE_SECRET_FILE", web)

    def test_it_needs_no_card_and_no_label(self):
        for word in ("nvidia.com/gpu", "runtimeClassName", "nodeSelector:"):
            self.assertNotIn(word, self.start)

    def test_the_search_works_without_the_reranker(self):
        disabled = render("--set", "models.reranker.enabled=false")
        for profile, text in (("start", self.start), ("disabled", disabled)):
            with self.subTest(profile=profile):
                found = containers(text)
                self.assertNotIn("reranker", found)
                api = environment(found["conversation-api"])
                self.assertEqual("0", api["SEARCH_API_RERANK_ENABLED"])
                web = environment(found["web"])
                self.assertEqual("0", web["WEB_AI_SUMMARY"])
        site = environment(containers(self.site)["conversation-api"])
        self.assertEqual("1", site["SEARCH_API_RERANK_ENABLED"])

    def test_a_reranker_that_is_off_has_no_place(self):
        for place in (
            "address=http://172.20.0.4:8001",
            "device=0",
            "device=0,address=http://172.20.0.4:8001",
        ):
            with self.subTest(place=place):
                options = place.replace(",", ",models.reranker.")
                self.assertEqual(
                    self.start,
                    render(
                        *START, "--set-string", f"models.reranker.{options}"
                    ),
                )

    def test_slot_limits_name_both_settings(self):
        for role in ("scope", "answer"):
            result = helm("--set", f"aiConcurrency.{role}_slots=2")
            self.assertNotEqual(0, result.returncode)
            self.assertIn(f"aiConcurrency.{role}_slots", result.stderr)
            self.assertIn(
                f"aiConcurrency.{role}_ollama_parallel", result.stderr
            )

    def test_the_chart_refuses_old_names(self):
        for option in (
            "monitoring=false",
            "sourceLogExpiryReady=true",
            "cutover.enabled=true",
            "cutover.office.enabled=false",
            "entryPolicy.session_limit=7",
            "entryPolicy.quota_individual_window_seconds=7200",
            "entryPolicy.tightened_quotas.session_limit=4",
        ):
            with self.subTest(option=option):
                self.assert_refused("values", "--set", option)

    def test_retired_values_leave_the_site_unchanged(self):
        for option in (
            "storage.className=",
            "route.enabled=false",
            "route.tlsSecret=old",
            "route.traefikNamespace=old",
            "route.traefikPodLabel=old",
        ):
            with self.subTest(option=option):
                self.assertEqual(self.site, render("--set", option))

    def test_a_retired_name_takes_no_other_value(self):
        for name, value in (
            ("storage.className", "local-path"),
            ("route.enabled", "true"),
            ("route", "true"),
        ):
            with self.subTest(name=name):
                place = f"at '/{name.replace('.', '/')}'"
                self.assert_refused(place, "--set", f"{name}={value}")
        self.assert_refused("'enabld' not", "--set", "route.enabld=false")

    def test_the_site_is_a_table_or_a_text(self):
        """Our own releases name a file, which Helm reads as text."""
        defaults = {"filter": "", "types": [], "fields": {}}
        for option, given in (
            ("--set-literal", SITE | defaults),
            ("--set-json", SITE),
        ):
            with self.subTest(option=option):
                text = render(option, f"site={json.dumps(given)}")
                for name in ("web", "conversation-api"):
                    env = environment(containers(text)[name])
                    sent = env["DEPOSITAR_SITE"].encode()
                    self.assertEqual(SITE | defaults, json.loads(sent))
                    self.assertEqual("Open Data", read_site(sent).name["en"])

    def test_mapped_paths_reach_the_catalog_in_order(self):
        fields = {"title": ["title_translated.en", "title"], "notes": "text"}
        option = f"site={json.dumps(SITE | {'fields': fields})}"
        site = containers(render("--set-json", option))
        sent = environment(site["conversation-api"])["DEPOSITAR_SITE"]
        self.assertEqual(fields, json.loads(sent)["fields"])
        for invalid in ([], ["a", 1], ["a..b"], ["a.b.c.d.e.f"], "a b"):
            with self.subTest(invalid=invalid):
                option = f"site.fields.title={json.dumps(invalid)}"
                self.assert_refused("site/fields/title", "--set-json", option)
        for option, reason in (
            ("site.fields.private=a", "'private' not allowed"),
            ("site.fitler=organization:parks", "'fitler' not allowed"),
            ("site.filter=parks", "at '/site/filter'"),
            ("site.types={info}", "missing properties 'address', 'name'"),
        ):
            with self.subTest(option=option):
                self.assert_refused(reason, "--set", option)

    def test_an_error_in_a_list_points_to_the_setting_in_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            given = Path(folder) / "site.yaml"
            given.write_text("page:\n  examples:\n    - title: Other\n")
            locations = {}
            site_yaml.checked_yaml(given, locations=locations)
            self.assertEqual(
                "site.yaml: line 3", locations["page.examples[0].title"]
            )
            given.write_text(
                "page:\n  examples:\n    - title: A\n      title: B"
            )
            with self.assertRaisesRegex(ValueError, "line 4: title"):
                site_yaml.checked_yaml(given)

    def test_a_bad_catalog_reports_the_line_once_without_its_contents(self):
        with tempfile.TemporaryDirectory() as folder:
            given = Path(folder) / "site.yaml"
            given.write_text("site:\n  siteX: MARKER\n")
            with self.assertRaises(ValueError) as error:
                settings.site_overrides("site", ["-f", given], install=True)
            text = str(error.exception)
            self.assertIn("site (site.yaml: line 2): unknown key", text)
            self.assertIn("'siteX'", text)
            self.assertNotIn("MARKER", text)
            given.write_text("site: broken\n")
            with self.assertRaisesRegex(ValueError, "expected a table"):
                settings.site_overrides("site", ["-f", given], install=True)
            with (
                patch.object(
                    settings.page, "read_catalog", side_effect=RuntimeError
                ),
                self.assertRaises(RuntimeError),
            ):
                settings.site_overrides("site", ["-f", given], install=True)

    def test_the_first_release_can_choose_its_catalog(self):
        with tempfile.TemporaryDirectory() as folder:
            given = Path(folder) / "site.yaml"
            site = {
                "address": "https://ckan.example.org",
                "name": {"zh": "圖書館", "en": "Library"},
            }
            given.write_text(json.dumps({"site": site}))
            values = settings._release_values(
                "site", folder, ["-f", str(given)]
            )
            self.assertEqual(site["address"], values["site"]["address"])

    def test_a_bad_key_at_the_root_has_no_parent_or_private_value(self):
        error = b"at '': additional properties 'bad/value' not allowed"
        advice = helm_errors.explain(error)
        self.assertEqual("Unknown setting. Check the name.", advice)

    def test_only_helm_errors_are_read_as_settings_errors(self):
        error = subprocess.CalledProcessError(1, [], stderr=b"unavailable")
        output = StringIO()
        with redirect_stderr(output):
            commands._diagnostic("kubectl", "get", error, True)
        self.assertEqual(
            "kubectl get stderr: unavailable\n", output.getvalue()
        )

    def test_a_page_title_reaches_only_the_website(self):
        first = containers(render("--set-string", "page.title=First"))
        second = containers(render("--set-string", "page.title=Second"))
        self.assertEqual(
            {"web"}, {name for name in first if first[name] != second[name]}
        )
        web = environment(second["web"])
        self.assertEqual(web["DEPOSITAR_PAGE_TITLE"], "Second")

    def test_only_the_website_reads_where_the_source_code_is(self):
        address = "https://code.example.org/search"
        ours = containers(render())
        theirs = containers(render("--set", f"page.source_code={address}"))
        self.assertEqual(
            {"web"}, {name for name in ours if ours[name] != theirs[name]}
        )
        self.assertEqual("", environment(ours["web"])["WEB_SOURCE_CODE"])
        web = environment(theirs["web"])
        self.assertEqual(address, web["WEB_SOURCE_CODE"])

    def test_only_the_website_needs_a_changed_title(self):
        site = SITE | {"title": "First"}
        site |= {"filter": "", "types": [], "fields": {}}
        for option in ("--set-literal", "--set-json"):
            with self.subTest(option=option):
                first = containers(render(option, f"site={json.dumps(site)}"))
                changed = json.dumps({**site, "title": "Second"})
                second = containers(render(option, f"site={changed}"))
                self.assertEqual(
                    {"web"},
                    {name for name in first if first[name] != second[name]},
                )
                self.assertEqual(
                    json.loads(environment(second["web"])["DEPOSITAR_SITE"]),
                    json.loads(changed),
                )

    def test_only_the_website_and_the_api_get_the_country_and_clock(self):
        reranker = ("--set", "models.reranker.enabled=true")
        site = SITE | {"filter": "", "types": [], "fields": {}}
        changed = site | {"country": "Canada", "timezone": "America/Toronto"}
        for option in ("--set-literal", "--set-json"):
            first, second = (
                containers(
                    render(option, f"site={json.dumps(given)}", *reranker)
                )
                for given in (site, changed)
            )
            with self.subTest(option=option):
                self.assertIn("reranker", first)
                self.assertEqual(
                    {"web", "conversation-api"},
                    {name for name in first if first[name] != second[name]},
                )
                for name in ("web", "conversation-api"):
                    sent = environment(second[name])["DEPOSITAR_SITE"]
                    self.assertEqual(changed, json.loads(sent))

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
            "entry.proxy.precheck=true",
            "entry.proxy.enabled=true",
            "countryCollector.namespace=a,countryCollector.release=b,"
            "countryCollector.entrySettings=c",
        ):
            with self.subTest(way_in=way_in):
                self.assert_refused(
                    "countryCollector require publicEntry.enabled=true",
                    "--set",
                    f"publicEntry.enabled=false,{way_in}",
                )

    def test_countries_are_counted_only_without_logged_addresses(self):
        self.assert_refused(
            "countryCollector works only without",
            "--set",
            "countryCollector.namespace=a,countryCollector.release=b,"
            "countryCollector.entrySettings=c,"
            "entryPolicy.observability_access=true",
        )

    def test_a_reservation_names_a_container(self):
        self.assert_refused(
            "requests names an unknown container",
            "--set-string",
            "requests.rerankre.cpu=1",
        )

    def test_listener_reservation_uses_the_public_name(self):
        self.assert_refused(
            "Use requests.frontMachineListener for the listener.",
            *LISTENER,
            "--set-string",
            "requests.office-origin.cpu=100m",
        )
        text = render(
            *LISTENER, "--set-string", "requests.frontMachineListener.cpu=100m"
        )
        listener = containers(text)["office-origin"]
        self.assertEqual("100m", listener["resources"]["requests"]["cpu"])

    def test_listener_restarts_under_the_public_name(self):
        self.assert_refused(
            "The listener is called frontMachineListener here.",
            *LISTENER,
            "--set-string",
            "restartNonce.office-origin=1",
        )
        before, after = (
            {
                (item["kind"], item["metadata"]["name"]): item
                for item in kubernetes_yaml.objects(render(*LISTENER, *nonce))
            }
            for nonce in (
                (),
                ("--set-string", "restartNonce.frontMachineListener=1"),
            )
        )
        listener = after["Deployment", "office-origin"]
        metadata = listener["spec"]["template"]["metadata"]
        self.assertEqual(
            "1", metadata["annotations"].pop("io.depositar.ai/restart-nonce")
        )
        if not metadata["annotations"]:
            del metadata["annotations"]
        self.assertEqual(before, after)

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
        for setting, _ in (
            ("web.cpu=1001m", "1"),
            ("web.cpu=2", "1"),
            ("web.memory=513Mi", "512Mi"),
            ("web.memory=1Gi", "512Mi"),
            ("reranker.memory=21Gi", "20Gi"),
        ):
            name = setting.partition("=")[0]
            with self.subTest(setting=setting):
                self.assert_refused(
                    f"requests.{name} is too high",
                    "--set-string",
                    f"requests.{setting}",
                )

    def test_the_index_checks_the_reservations_of_the_finished_site(self):
        for profile, setting, _ in (
            (START, "web.memory=1Gi", "512Mi"),
            (START, "web-nginx.cpu=501m", "500m"),
            ((), "antibot.cpu=1", "500m"),
            ((), "answer-model.memory=17Gi", "16Gi"),
        ):
            name = setting.partition("=")[0]
            with self.subTest(setting=setting):
                self.assert_refused(
                    f"requests.{name} is too high",
                    *profile,
                    "--set",
                    "onlyIndex=true",
                    "--set-string",
                    f"requests.{setting}",
                )

    def test_only_containers_of_the_site_need_room(self):
        for step in (START, BUILD):
            render(
                *step,
                "--set-string",
                "requests.reranker.memory=21Gi,requests.antibot.cpu=1",
            )


class OnlyIndexChartTests(OnlyIndexChart):
    def test_it_starts_only_the_index_and_the_embedding(self):
        result = self.render()
        self.assertEqual(0, result.returncode, result.stderr)
        objects = list(kubernetes_yaml.objects(result.stdout))
        self.assertEqual(
            {"filtered-embedding", "opensearch-search"},
            {
                item["metadata"]["name"]
                for item in objects
                if item["kind"] in {"Deployment", "StatefulSet"}
            },
        )
        self.assertFalse({"Job", "Role"} & {item["kind"] for item in objects})
        (index,) = (i for i in objects if i["kind"] == "StatefulSet")
        self.assertEqual(
            {"whenDeleted": "Retain", "whenScaled": "Retain"},
            index["spec"]["persistentVolumeClaimRetentionPolicy"],
        )

    def test_a_release_without_it_needs_the_catalog(self):
        for value in ("identity.bundle", "identity.manifest"):
            with self.subTest(value=value):
                result = helm("--set-string", f"{value}=")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(value, result.stderr)
