"""Where each model runs: at an address, on a card or on the CPU."""

import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from depositarai.api.shared import model_service
from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.setup_errors import SetupError
from depositarai.model_policy import QUESTION_MODEL, QUESTION_MODEL_DIGEST
from depositarai.operations.deployment import site as site_report
from depositarai.operations.shared import kubernetes_yaml

from .render import (
    DEPLOY,
    GPU_MODELS,
    LISTENER,
    assert_restricted,
    containers,
    environment,
    helm,
    pods,
    render,
    validate,
)

MODELS = ("-f", str(Path(__file__).parents[1] / "values-models.yaml"))
# What is public of the settings of our own installation.
SITE = (
    *LISTENER,
    "--set",
    "rawQuestionEvents=true,sharedSearches.enabled=true,sharedSearches.deletionTimerVerified=true",
    "--set-string",
    "refresh.slot=0123456789abcdef,"
    "sharedSearches.hostPath=/example/trace,sharedSearches.nodeHostname=storage-node",
)
PROFILES = ((), SITE)
CONTAINERS = {
    "answer": "answer-model",
    "scope": "scope-model",
    "reranker": "reranker",
    "embedding": "filtered-embedding",
}


def setting(role, **values):
    return tuple(
        part
        for name, value in values.items()
        for part in ("--set-string", f"models.{role}.{name}={value}")
    )


def outside(role, **values):
    chosen = {
        "api": "openai",
        "address": "https://models.example/v1",
        "model": "some-model",
        "provider": "Example",
    }
    return setting(role, **(chosen | values))


def on_cards(devices="0", roles=("answer", "scope", "reranker")):
    return tuple(p for role in roles for p in setting(role, device=devices))


def gpu_label():
    return ("--set-string", "placement.gpuNodeLabel=fixture")


def objects(text, kind):
    return {
        item["metadata"]["name"]: item
        for item in kubernetes_yaml.objects(text)
        if item["kind"] == kind
    }


class ModelsCase(unittest.TestCase):
    def assert_refused(self, reason, *options):
        result = helm(*options)
        self.assertNotEqual(0, result.returncode)
        self.assertIn(reason, result.stderr)


class PlaceTests(ModelsCase):
    def test_only_configured_rerankers_can_make_ranking_available(self):
        def ready(name):
            labels = {"app.kubernetes.io/component": name}
            return {
                "metadata": {"labels": labels},
                "status": {
                    "conditions": [{"type": "Ready", "status": "True"}]
                },
            }

        health = {}
        second = ready("reranker-2")
        site_report._rerankers([second], {}, health)
        self.assertIsNone(health["reranker"])
        env = {"SEARCH_API_RERANKER_COPIES": "2"}
        site_report._rerankers([second], env, health)
        self.assertTrue(health["reranker"])
        self.assertEqual(["reranker"], health["copies_not_ready"])

    def test_a_missing_setting_leaves_ranking_unknown(self):
        api = objects(render(), "Deployment")["conversation-api"]
        pod = api["spec"]["template"]
        pod["status"] = {"conditions": [{"type": "Ready", "status": "True"}]}
        container = pod["spec"]["containers"][0]
        container["env"] = [
            {"name": "SOURCE_REVISION", "value": "a" * 40},
            {"name": "SEARCH_API_MANIFEST_SHA256", "value": "b" * 64},
        ]
        health = site_report._health()
        site_report._api([], [pod], [pod], health)
        self.assertIsNone(health["enabled"])
        self.assertIsNone(health["reranker"])

    def test_literal_search_uses_only_the_embedding(self):
        literal = ("--set", "models.answer=null")
        text = render(*SITE, *literal)
        found = containers(text)
        env = environment(found["conversation-api"])
        self.assertEqual("1", env["SEARCH_API_LITERAL_SEARCH"])
        self.assertEqual("0", env["SEARCH_API_RERANK_ENABLED"])
        self.assertIn("filtered-embedding", found)
        self.assertFalse(
            {"answer-model", "scope-model", "reranker"} & found.keys()
        )
        self.assertNotIn("nvidia.com/gpu", text)
        self.assertNotIn("conversation-api-to-reranker", text)
        service = "agents.services.maps.address=https://maps.example"
        for needs_a_model in (outside("scope"), ("--set-string", service)):
            self.assert_refused(
                "With models.answer: null", *SITE, *literal, *needs_a_model
            )

    def test_without_a_setting_no_model_moves(self):
        for profile in PROFILES:
            text = render(*profile)
            found = containers(text)
            devices = {
                environment(container).get("NVIDIA_VISIBLE_DEVICES")
                for container in found.values()
            }
            self.assertLessEqual(devices, {None, "void"})
            self.assertEqual(
                [],
                [
                    name
                    for name in environment(found["conversation-api"])
                    if re.fullmatch(
                        r"SEARCH_API_.*_(USE|API|ADDRESS|MODEL|EFFORT)", name
                    )
                ],
            )
            for name in objects(text, "NetworkPolicy"):
                self.assertNotRegex(name, "-to-.*-address$")

    def test_kubernetes_accepts_each_place(self):
        for options in (
            MODELS,
            (*SITE, *MODELS, *gpu_label()),
            on_cards("all"),
        ):
            text = render(*options)
            result = validate(text)
            self.assertEqual(0, result.returncode, result.stdout)
            for pod in pods(text):
                assert_restricted(self, pod)

    def test_a_card_is_named_and_not_counted(self):
        uuid = "GPU-01234567-89ab-cdef-0123-456789abcdef"
        for devices in ("0", "all", "0\\,1", uuid):
            # The reranker can use only one card.
            first = devices.partition("\\")[0]
            options = (*on_cards(devices), *setting("reranker", device=first))
            for profile in PROFILES:
                text = render(*profile, *options, *gpu_label())
                self.assertNotIn("nvidia.com/gpu", text)
                self.assertNotIn("depositarai-gpu-handoff", text)
                for pod in pods(text):
                    [container, *_] = pod["containers"]
                    if container["name"] not in GPU_MODELS:
                        self.assertNotIn("runtimeClassName", pod)
                        continue
                    self.assertEqual("nvidia", pod["runtimeClassName"])
                    self.assertEqual(
                        {"depositarai-gpu": "fixture"}, pod["nodeSelector"]
                    )
                    one = container["name"] == "reranker"
                    self.assertEqual(
                        first if one else devices.replace("\\", ""),
                        environment(container)["NVIDIA_VISIBLE_DEVICES"],
                    )

    def test_two_cards_get_a_copy_of_the_reranker_each(self):
        cards = {"answer": "0\\,1", "scope": "2", "reranker": "2\\,3"}
        options = [
            part
            for role, device in cards.items()
            for part in setting(role, device=device)
        ]
        for profile in PROFILES:
            text = render(*profile, *options, *gpu_label())
            checked = validate(text)
            self.assertEqual(0, checked.returncode, checked.stdout)
            deployments = objects(text, "Deployment")
            services = objects(text, "Service")
            pods = []
            for name, card in (("reranker", "2"), ("reranker-2", "3")):
                template = deployments[name]["spec"]["template"]
                labels = template["metadata"]["labels"]
                self.assertEqual(name, labels["app.kubernetes.io/component"])
                self.assertEqual(services[name]["spec"]["selector"], labels)
                self.assertIn(
                    f"conversation-api-to-{name}",
                    objects(text, "NetworkPolicy"),
                )
                [container] = template["spec"]["containers"]
                shown = {"name": "NVIDIA_VISIBLE_DEVICES", "value": card}
                container["env"].remove(shown)
                pods.append(template["spec"])
            self.assertEqual(*pods)
            api = environment(containers(text)["conversation-api"])
            self.assertEqual("2", api["SEARCH_API_RERANKER_COPIES"])
        for unused in ("models.reranker.enabled=false", "onlyIndex=true"):
            text = render(*options, *gpu_label(), "--set", unused)
            self.assertNotIn("reranker-2", text)
        one = render(*on_cards(), *gpu_label())
        self.assertNotIn("reranker-2", one)
        self.assertNotIn("SEARCH_API_RERANKER_COPIES", one)

    def test_our_rule_for_the_cards_accepts_named_ones(self):
        rule = (DEPLOY / "k3s/gpu/admission.yaml").read_text()
        [allowed] = re.findall(r"containers\[0\]\.name in\s+\[(.+?)\]", rule)
        self.assertIn("runtimeClassName.orValue('') == 'depositarai-", rule)
        text = render(
            *setting("answer", device="0\\,1"),
            *setting("scope", device="2"),
            *setting("reranker", device="2\\,3"),
            *gpu_label(),
            "--set-string",
            "placement.gpuRuntimeClass=depositarai-nvidia",
        )
        on_a_card = [pod for pod in pods(text) if "runtimeClassName" in pod]
        self.assertEqual(4, len(on_a_card))
        for pod in on_a_card:
            self.assertEqual("depositarai-nvidia", pod["runtimeClassName"])
            self.assertEqual(
                {
                    "depositarai-gpu-handoff": "approved",
                    "depositarai-gpu-product": "approved",
                    "depositarai-gpu": "fixture",
                },
                pod["nodeSelector"],
            )
            self.assertIs(False, pod["automountServiceAccountToken"])
            self.assertNotIn("initContainers", pod)
            [container] = pod["containers"]
            self.assertIn(repr(container["name"]), allowed.split(", "))
            self.assertFalse(any("hostPath" in v for v in pod["volumes"]))

    def test_the_embedding_can_have_a_card(self):
        roles = CONTAINERS
        text = render(*on_cards(roles=roles))
        used = environment(containers(text)["filtered-embedding"])
        self.assertEqual("0", used["NVIDIA_VISIBLE_DEVICES"])
        self.assertNotIn("CUDA_VISIBLE_DEVICES", used)

    def test_a_number_is_a_card_too(self):
        used = render(*on_cards(), "--set", "models.scope.device=0")
        scope = environment(containers(used)["scope-model"])
        self.assertEqual("0", scope["NVIDIA_VISIBLE_DEVICES"])

    def test_a_model_on_the_cpu_needs_no_card(self):
        for profile in PROFILES:
            text = render(
                *profile,
                *setting("answer", device="cpu"),
                *setting("scope", device="cpu"),
                "--set-string",
                "limits.answer-model.memory=32Gi,limits.answer-model.cpu=16,"
                "placement.dataNodeLabel=fixture",
            )
            deployments = objects(text, "Deployment")
            found = containers(text)
            api = environment(found["conversation-api"])
            self.assertEqual(api["SEARCH_API_ANSWER_CPU"], "1")
            self.assertEqual(api["SEARCH_API_SCOPE_CPU"], "1")
            for name in ("answer-model", "scope-model"):
                spec = deployments[name]["spec"]
                pod = spec["template"]["spec"]
                [container] = pod["containers"]
                self.assertEqual({"type": "Recreate"}, spec["strategy"])
                self.assertNotIn("runtimeClassName", pod)
                self.assertEqual(
                    {"depositarai-data": "fixture"}, pod["nodeSelector"]
                )
                self.assertNotIn(
                    "nvidia.com/gpu", container["resources"]["limits"]
                )
                self.assertEqual(
                    "void", environment(container)["NVIDIA_VISIBLE_DEVICES"]
                )
            limits = found["answer-model"]["resources"]["limits"]
            self.assertEqual({"cpu": "16", "memory": "32Gi"}, limits)

    def test_the_reranker_on_the_cpu_gets_threads_and_more_time(self):
        """The search API must know it too, or it would give up first."""
        for profile in PROFILES:
            text = render(
                *profile,
                *setting("reranker", device="cpu"),
                "--set-string",
                "limits.reranker.cpu=16",
            )
            self.assertEqual(0, validate(text).returncode)
            found = containers(text)
            container = found["reranker"]
            [threads] = [v for v in container["env"] if "valueFrom" in v]
            self.assertEqual(
                {
                    "name": "OMP_NUM_THREADS",
                    "valueFrom": {
                        "resourceFieldRef": {"resource": "limits.cpu"}
                    },
                },
                threads,
            )
            used = environment(
                container
                | {"env": [v for v in container["env"] if v != threads]}
            )
            self.assertEqual("cpu", used["RERANKER_DEVICE"])
            self.assertEqual("void", used["NVIDIA_VISIBLE_DEVICES"])
            self.assertEqual(
                {"cpu": "16", "memory": "20Gi"},
                container["resources"]["limits"],
            )
            self.assertEqual(
                {"cpu": "500m", "memory": "6Gi"},
                container["resources"]["requests"],
            )
            api = environment(found["conversation-api"])
            self.assertEqual("cpu", api["RERANKER_DEVICE"])
            [pod] = [
                pod for pod in pods(text) if container in pod["containers"]
            ]
            self.assertNotIn("runtimeClassName", pod)

    def test_places_that_do_not_go_together(self):
        for reason, options in (
            (
                "models.scope.device names cards, so models.reranker.device "
                "can't be empty",
                on_cards(roles=("answer", "scope")),
            ),
            (
                "models.embedding.device names cards, so",
                on_cards(roles=("embedding",)),
            ),
            (
                "models.reranker.device must name one card, or two different "
                "cards, both by number or both by UUID.",
                setting("reranker", device="1\\,1"),
            ),
            (
                "requests.answer-model.cpu is too high",
                ("--set-string", "limits.answer-model.cpu=250m"),
            ),
            (
                "models.reranker has an address and a device",
                setting(
                    "reranker", device="0", address="http://172.20.0.4:8001"
                ),
            ),
            ("at '/models/scope/device'", setting("scope", device="gpu0")),
            ("at '/models/scope/device'", setting("scope", device="0;1")),
            *(
                ("at '/models/reranker/device'", setting("reranker", device=d))
                for d in ("0\\,1\\,2", "1\\,01", f"2\\,GPU-{'0' * 36}")
            ),
            (
                "at '/limits': additional properties 'web' not allowed",
                ("--set-string", "limits.web.cpu=2"),
            ),
            ("at '/placement'", ("--set", "placement.sharedGPU=true")),
        ):
            with self.subTest(options=options):
                self.assert_refused(reason, *options)

    def test_a_model_can_have_the_name_of_an_interface(self):
        roles = ("answer", "scope", "summary")
        text = render(
            *(part for r in roles for part in outside(r, model="ollama"))
        )
        shown = environment(containers(text)["conversation-api"])
        for role in roles:
            with self.subTest(role=role):
                name = f"SEARCH_API_{role.upper()}_MODEL"
                self.assertEqual("ollama", shown.get(name))

    def test_a_model_elsewhere_lets_the_others_keep_counted_cards(self):
        text = render(*outside("answer"))
        self.assertIn("nvidia.com/gpu", text)


class QuestionTests(ModelsCase):
    """A second model that plans each first search."""

    def test_our_model_can_share_the_card_of_the_reranker(self):
        before = render(*on_cards())
        text = render(
            *on_cards(), *setting("question", api="ollama", device="2")
        )
        old, new = containers(before), containers(text)
        self.assertEqual({"question-model"}, new.keys() - old.keys())
        pod, scope = new["question-model"], new["scope-model"]
        self.assertEqual(scope["image"], pod["image"])
        # A missing or wrong file keeps the Pod, and a release, from ready.
        probe = pod["readinessProbe"]["exec"]["command"]
        check = scope["readinessProbe"]["exec"]["command"]
        self.assertEqual(check[:3], probe[:3])
        self.assertEqual([QUESTION_MODEL, QUESTION_MODEL_DIGEST], probe[-2:])
        self.assertEqual("2", environment(pod)["NVIDIA_VISIBLE_DEVICES"])
        given = {
            name: value
            for name, value in environment(new["conversation-api"]).items()
            if "QUESTION" in name
        }
        self.assertEqual({"SEARCH_API_QUESTION_API": "ollama"}, given)
        self.assertEqual(
            {"conversation-api-to-question-model"},
            objects(text, "NetworkPolicy").keys()
            - objects(before, "NetworkPolicy").keys(),
        )
        result = validate(text)
        self.assertEqual(0, result.returncode, result.stdout)
        # Kubernetes can't choose a card for one model and not for another.
        self.assert_refused(
            "models.question.device can't be empty",
            *on_cards(),
            *setting("question", api="ollama"),
        )

    def test_null_takes_the_model_out_again(self):
        # A release can keep the settings of the one before.
        before = 'models.question={"api": "ollama", "device": "2"}'
        on = *on_cards(), "--set-json", before
        self.assertIn("question-model", containers(render(*on)))
        off = render(*on, "--set", "models.question=null")
        self.assertEqual(render(*on_cards()), off)

    def test_as_many_questions_are_read_at_once_as_the_api_sends(self):
        slots = "aiConcurrency.answer_slots=2"
        parallel = "aiConcurrency.answer_ollama_parallel=2"
        text = render(
            *setting("question", api="ollama"),
            "--set",
            f"{slots},{parallel}",
        )
        pod = environment(containers(text)["question-model"])
        self.assertEqual("2", pod["OLLAMA_NUM_PARALLEL"])

    def reader(self, **options):
        address = "http://reader.models.svc/v1"
        given = {"provider": "own", "address": address} | options
        return outside("question", **given)

    def test_the_search_learns_of_it_also_without_the_reranker(self):
        plain = render(*self.reader(keySecret="reader-key", effort="none"))
        off = ("--set", "models.reranker.enabled=false")
        text = render(*off, *self.reader(keySecret="reader-key"))
        found = containers(text)
        api = environment(found["conversation-api"])
        self.assertEqual("some-model", api["SEARCH_API_QUESTION_MODEL"])
        # Each question still goes to the answer model, which the page names.
        self.assertEqual(containers(render())["web"], containers(plain)["web"])
        self.assertIn(
            "conversation-api-to-question-address",
            objects(text, "NetworkPolicy"),
        )
        self.assertIn("/run/secrets/question_model_key", text)
        self.assertNotIn("question-model", found)
        result = validate(text)
        self.assertEqual(0, result.returncode, result.stdout)

    def test_another_model_must_be_a_service_of_your_own(self):
        for reason, options in (
            ("works only with api: openai", self.reader(api="ollama")),
            ("has an address and a device", self.reader(device="0")),
            ("at '/models/question/use'", self.reader(use="answer")),
            # The privacy page doesn't name this model.
            ("at '/models/question/provider'", self.reader(provider="Else")),
            ("provider can't be own", self.reader(address="https://a.test")),
            ("but address is empty", self.reader(address="")),
            ("but model is empty", self.reader(model="")),
            ("but provider is empty", self.reader(provider="")),
            (
                "With models.answer: null, leave out",
                (*self.reader(), "--set", "models.answer=null"),
            ),
        ):
            with self.subTest(options=options):
                self.assert_refused(reason, *options)


class SummaryTests(ModelsCase):
    """A service of its own that writes the summary."""

    def test_without_reranking_the_summary_service_is_unused(self):
        off = ("--set", "models.reranker.enabled=false")
        self.assertEqual(
            render(*off),
            render(*off, *outside("summary", keySecret="summary-key")),
        )

    def test_unused_summary_skips_only_its_own_model_and_address(self):
        off = ("--set", "models.reranker.enabled=false")
        address = "http://models.example/v1"
        for options in (
            outside("summary", model=""),
            outside("summary", address=address),
        ):
            with self.subTest(options=options):
                self.assertEqual(render(*off), render(*off, *options))
        self.assert_refused(
            "models.answer.address needs https://",
            *off,
            *outside("summary", address=address),
            *outside("answer", address=address),
        )

    def test_only_the_search_and_the_website_learn_of_it(self):
        before = render()
        after = render(*outside("summary", keySecret="summary-key"))
        for kind in ("Deployment", "StatefulSet", "Service"):
            self.assertEqual(
                objects(before, kind).keys(), objects(after, kind).keys()
            )
        self.assertEqual(
            {"conversation-api-to-summary-address"},
            objects(after, "NetworkPolicy").keys()
            - objects(before, "NetworkPolicy").keys(),
        )
        original = containers(before)
        new = {
            name: {
                variable: value
                for variable, value in environment(container).items()
                if environment(original[name]).get(variable) != value
            }
            for name, container in containers(after).items()
        }
        self.assertEqual(
            {
                "conversation-api": {
                    "SEARCH_API_SUMMARY_API": "openai",
                    "SEARCH_API_SUMMARY_ADDRESS": "https://models.example/v1",
                    "SEARCH_API_SUMMARY_MODEL": "some-model",
                },
                "web": {"WEB_SUMMARY_PROVIDER": "Example"},
            },
            {name: variables for name, variables in new.items() if variables},
        )
        result = validate(after)
        self.assertEqual(0, result.returncode, result.stdout)

    def test_its_key_reaches_the_search(self):
        text = render(*outside("summary", keySecret="summary-key"))
        [api] = [
            pod
            for pod in pods(text)
            if pod["containers"][0]["name"] == "conversation-api"
        ]
        [volume] = [
            volume
            for volume in api["volumes"]
            if volume.get("secret", {}).get("secretName") == "summary-key"
        ]
        [mount] = [
            mount
            for mount in api["initContainers"][0]["volumeMounts"]
            if mount["name"] == volume["name"]
        ]
        self.assertEqual("/projected/summary_model_key", mount["mountPath"])
        self.assertIn(
            "/run/secrets/summary_model_key",
            [m["mountPath"] for m in api["containers"][0]["volumeMounts"]],
        )

    def test_it_needs_an_address_of_its_own(self):
        for reason, options in (
            (
                "at '/models/summary/api'",
                setting(
                    "summary", api="ollama", address="http://172.20.0.4:11434"
                ),
            ),
            ("at '/models/summary/device'", outside("summary", device="0")),
            ("models.summary: api openai needs", outside("summary", model="")),
            ("but address is empty", outside("summary", address="")),
            (
                "models.summary.address needs https://",
                outside("summary", address="http://models.example/v1"),
            ),
        ):
            with self.subTest(options=options):
                self.assert_refused(reason, *options)

    def test_without_an_address_nothing_asks_for_a_card(self):
        result = helm(*on_cards(), *outside("summary", address=""))
        self.assertIn("but address is empty", result.stderr)
        self.assertNotIn("models.summary.device", result.stderr)


class SubjectCheckTests(ModelsCase):
    """The answer model does the subject check."""

    ALONE = setting("scope", use="answer")

    def test_nothing_is_started_for_the_check(self):
        before, after = render(), render(*self.ALONE)
        found = containers(after)
        self.assertEqual(
            {"scope-model"},
            containers(before).keys() - found.keys(),
        )
        self.assertNotIn("scope-model", after)
        api = environment(found["conversation-api"])
        self.assertEqual("answer", api["SEARCH_API_SCOPE_USE"])
        result = validate(after)
        self.assertEqual(0, result.returncode, result.stdout)

    def test_the_card_of_the_answer_model_can_be_named(self):
        """The check has none, so Kubernetes chooses no card."""
        text = render(*self.ALONE, *on_cards(roles=("answer", "reranker")))
        self.assertNotIn("nvidia.com/gpu", text)

    def test_only_the_check_can_use_the_answer_model(self):
        for reason, options in (
            ("at '/models/answer/use'", setting("answer", use="answer")),
            ("at '/models/summary/use'", outside("summary", use="answer")),
            ("at '/models/scope/use'", setting("scope", use="summary")),
            (
                "models.scope uses the answer model, so leave out address",
                outside("scope", use="answer"),
            ),
            (
                "models.scope uses the answer model, so leave out device",
                (*self.ALONE, *setting("scope", device="0")),
            ),
            (
                "models.scope uses the answer model, so leave out device",
                (*self.ALONE, "--set", "models.scope.device=0"),
            ),
        ):
            with self.subTest(options=options):
                self.assert_refused(reason, *options)


class AddressTests(ModelsCase):
    def test_follow_the_repair_for_a_named_ollama_model(self):
        address = "http://ollama.models.svc:11434"
        bad = setting("answer", address=address, model="some-model")
        result = helm(*bad)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("models.answer.model", result.stderr)
        self.assertIn("api", result.stderr)
        self.assertIn("provider", result.stderr)
        example = re.search(r"\{api: openai, [^}]+\}", result.stderr)
        assert example is not None
        fixed = example.group().replace("<address>", address)
        fixed = fixed.replace("<name>", "some-model")
        text = render(*setting("answer", **yaml.safe_load(fixed)))
        found = containers(text)
        api = environment(found["conversation-api"])
        self.assertEqual(api["SEARCH_API_ANSWER_API"], "openai")
        self.assertEqual(api["SEARCH_API_ANSWER_MODEL"], "some-model")
        self.assertEqual(api["SEARCH_API_ANSWER_ADDRESS"], address + "/v1")
        self.assertEqual(
            environment(found["web"])["WEB_ANSWER_PROVIDER"], "own"
        )

    def test_nothing_is_started_for_a_model_with_an_address(self):
        text = render(*MODELS)
        for name in ("answer-model", "scope-model"):
            self.assertNotIn(name, objects(text, "Deployment"))
            self.assertNotIn(name, objects(text, "Service"))
            self.assertNotIn(f"component: {name}", text)

    def test_the_search_understands_what_the_chart_gives_it(self):
        api = containers(render(*MODELS))["conversation-api"]
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder) / "answer_model_key"
            key.write_text("planted-planted\n")
            key.chmod(0o400)
            with (
                patch.dict(os.environ, environment(api)),
                patch.object(model_service, "KEYS", Path(folder)),
            ):
                self.assertEqual(
                    ModelService(
                        "https://litellm.example/v1",
                        "groq/openai/gpt-oss-20b",
                        "low",
                        "planted-planted",
                    ),
                    ModelService.from_environment("answer"),
                )
                self.assertEqual(
                    ModelService("http://ollama.models.svc:11434"),
                    ModelService.from_environment("scope"),
                )

    def test_the_key_reaches_only_the_search_and_only_as_a_file(self):
        for pod in pods(render(*MODELS)):
            volumes = [
                volume["secret"]["secretName"]
                for volume in pod["volumes"]
                if volume.get("secret")
            ]
            main = pod["containers"][0]
            if main["name"] != "conversation-api":
                self.assertNotIn("answer-model-key", volumes)
                continue
            self.assertIn("answer-model-key", volumes)
            (secret,) = (
                volume["secret"]
                for volume in pod["volumes"]
                if volume.get("secret", {}).get("secretName")
                == "answer-model-key"
            )
            self.assertEqual(secret["defaultMode"], 0o440)
            [copied] = pod["initContainers"]
            self.assertIn(
                {
                    "name": "answer-model-key",
                    "mountPath": "/projected/answer_model_key",
                    "subPath": "key",
                    "readOnly": True,
                },
                copied["volumeMounts"],
            )
            self.assertIn(
                {
                    "name": "private-files",
                    "mountPath": "/run/secrets/answer_model_key",
                    "subPath": "answer_model_key",
                    "readOnly": True,
                },
                main["volumeMounts"],
            )

    def test_the_search_may_reach_the_address_and_no_other(self):
        for address, peer, ports in (
            (
                "http://10.253.0.255:80",
                {"ipBlock": {"cidr": "10.253.0.255/32"}},
                [{"port": 80}],
            ),
            (
                "http://172.20.0.4:11434",
                {"ipBlock": {"cidr": "172.20.0.4/32"}},
                [{"port": 11434}],
            ),
            (
                "http://ollama.models.svc.cluster.local:11434",
                {
                    "namespaceSelector": {
                        "matchLabels": {
                            "kubernetes.io/metadata.name": "models"
                        }
                    }
                },
                None,
            ),
            ("https://models.example/v1", None, [{"port": 443}]),
            ("https://123.example/v1", None, [{"port": 443}]),
            ("https://models.example:8443/v1", None, [{"port": 8443}]),
            ("https://models.example:00443/v1", None, [{"port": 443}]),
            ("https://models.example:08080/v1", None, [{"port": 8080}]),
        ):
            with self.subTest(address=address):
                text = render(*outside("answer", address=address))
                policies = objects(text, "NetworkPolicy")
                spec = policies["conversation-api-to-answer-address"]["spec"]
                self.assertEqual(["Egress"], spec["policyTypes"])
                self.assertEqual(
                    "conversation-api",
                    spec["podSelector"]["matchLabels"][
                        "app.kubernetes.io/component"
                    ],
                )
                [rule] = spec["egress"]
                self.assertEqual(ports, rule.get("ports"))
                [allowed] = rule["to"]
                if peer:
                    self.assertEqual(peer, allowed)
                    continue
                self.assertEqual("0.0.0.0/0", allowed["ipBlock"]["cidr"])
                self.assertCountEqual(
                    allowed["ipBlock"]["except"],
                    [
                        "10.0.0.0/8",
                        "100.64.0.0/10",
                        "127.0.0.0/8",
                        "169.254.0.0/16",
                        "172.16.0.0/12",
                        "192.168.0.0/16",
                    ],
                )

    def test_building_the_catalog_needs_no_address(self):
        text = render("--set", "onlyIndex=true", *MODELS)
        self.assertNotIn("-address", text)

    def test_a_numeric_host_must_be_an_ipv4_address(self):
        for options in (
            setting("answer", address="http://192.0.2.256:80"),
            outside("answer", address="https://192.0.02.2/v1"),
            outside("answer", address="https://192.0.2/v1"),
            setting("reranker", address="http://192.0.2.999:80"),
            ("--set-string", "agents.services.maps.address=https://1.2.3.4.5"),
        ):
            for phase in ((), ("--set", "onlyIndex=true")):
                with self.subTest(options=options, phase=phase):
                    self.assert_refused("valid IPv4 address", *options, *phase)

    def test_ports_outside_the_tcp_range_are_refused(self):
        for port in ("00000", "65536"):
            with self.subTest(port=port):
                address = f"https://models.example:{port}/v1"
                self.assert_refused(
                    "1 to 65535", *outside("answer", address=address)
                )

    def test_addresses_that_are_refused(self):
        for reason, options in (
            ("but provider is empty", outside("answer", provider="")),
            ("but model is empty", outside("scope", model="")),
            ("but address is empty", outside("scope", address="")),
            (
                "models.answer.keySecret works only with api openai",
                setting("answer", keySecret="a-key"),
            ),
            (
                "models.answer.temperature works only with api openai",
                setting("answer", temperature="none"),
            ),
            (
                "models.scope.provider works only with api openai",
                setting("scope", provider="Example"),
            ),
            (
                "models.answer.address needs https://",
                outside("answer", address="http://models.example/v1"),
            ),
            (
                "models.answer.address needs https://",
                outside("answer", address="http://172.20.0.4.example/v1"),
            ),
            (
                "models.answer.address needs https://",
                outside("answer", address="http://localhost:4000/v1"),
            ),
            *(
                (
                    f"models.{role}.address: leave out /chat/completions",
                    outside(role, address=f"http://a.b.svc/v1{end}"),
                )
                for role, end in (
                    ("answer", "/chat/completions"),
                    ("summary", "/chat/completions/"),
                )
            ),
            (
                "models.scope.address must be a private IP address",
                setting("scope", address="https://ollama.example"),
            ),
            (
                "models.reranker.address must be a private IP address",
                setting("reranker", address="https://reranker.example"),
            ),
            ("at '/models/answer/api'", setting("answer", api="azure")),
        ):
            with self.subTest(options=options):
                self.assert_refused(reason, *options)

    def test_the_chart_and_the_search_accept_the_same_forms(self):
        for name, values in {
            "address": (
                "https://models.example/v1/",
                "https://user:word@models.example/v1",
                "https://models.example/v1?key=word",
                "ftp://models.example",
            ),
            "model": ("a/b:c@1.0-d_e", "two words", "a" * 201),
            "effort": ("low", "Low", "a lot"),
            "temperature": ("none", "0.5"),
        }.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    result = helm(*outside("answer", **{name: value}))
                    given = outside("answer", **{name: value})
                    variables = {
                        "SEARCH_API_ANSWER_"
                        + part.split("=")[0].rsplit(".", 1)[1].upper(): (
                            part.split("=", 1)[1]
                        )
                        for part in given[1::2]
                    }
                    with patch.dict(os.environ, variables):
                        try:
                            ModelService.from_environment("answer")
                            accepted = True
                        except SetupError:
                            accepted = False
                    self.assertEqual(accepted, result.returncode == 0)
