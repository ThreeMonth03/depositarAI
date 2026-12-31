"""Ask a stand-in for a model service the question of the installation."""

import base64
import json
import re
import shutil
import subprocess
import unittest
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import yaml

from depositarai import model_policy
from depositarai.api import check_model_service
from depositarai.api.shared import model_service
from depositarai.operations.deployment.install import (
    inputs,
    models,
    network,
    preview,
)
from depositarai.operations.deployment.refresh.record import FOLDER_LABEL
from depositarai.operations.models import preparation
from depositarai.operations.shared import kubernetes_yaml
from depositarai.serialization import compact_json
from depositarai.transport.http import (
    HTTPRequest,
    HTTPResponse,
    UrllibTransport,
)
from tests.api.shared.test_model_service import (
    MODEL,
    SECRET,
    Answer,
    completion,
    refusal,
)
from tests.deployment.k3s.chart.render import validate
from tests.support.handbook import commands_under
from tests.support.service_forms import good_reply, strict_reply

from .stand_in_machine import (
    FORMS,
    RELEASE,
    as_new,
    download_reranker,
    installed,
    invoke,
    model_folder,
    pods,
    refused,
    refused_probe,
    render,
    replace_key,
    reranker_on_a_card,
    templates,
    tree,
)

OFF = {"api": "ollama", "address": "", "model": "", "effort": ""}


class Pod:
    """Do here what the Pod of the installation does in the cluster."""

    def ask(self, roles, service):
        return check_model_service.fault(roles, service, UrllibTransport())


def test_named_cards_require_the_runtime_and_its_handler(monkeypatch):
    place = models.Place("reranker", "nvidia", "0", 0)
    monkeypatch.setattr(models, "places", lambda _: [place])
    driver = Mock(
        return_value=SimpleNamespace(
            returncode=0, stdout="GPU 0: Example (UUID: GPU-0a)\n"
        )
    )
    monkeypatch.setattr(models, "run_captured_command", driver)
    status = {"runtimeHandlers": [{"name": "nvidia"}]}
    with pytest.raises(ValueError, match="RuntimeClass nvidia"):
        models.check_cards([], lambda *_: None, status)
    driver.assert_not_called()
    models.check_cards([], lambda *_: {"metadata": {}}, status)
    driver.assert_called_once_with(("nvidia-smi", "-L"), timeout=60)
    driver.side_effect = RuntimeError("unexpected driver failure")
    with pytest.raises(RuntimeError):
        models.check_cards([], lambda *_: {"handler": "nvidia"}, status)


def test_the_preview_names_each_card_and_who_shares_it(monkeypatch):
    places = [
        models.Place("answer", "nvidia", "0,1", 0),
        models.Place("scope", "nvidia", "all", 0),
        models.Place("reranker", "nvidia", "1", 0),
        models.Place("embedding", "", "", 0),
    ]
    monkeypatch.setattr(models, "places", lambda _: places)
    lines = preview._models([])
    assert lines[0] == (
        "On this machine: the answer model on cards 0 and 1, "
        "the subject check on all cards, the reranker on card 1, "
        "the embedding model on the CPU."
    )
    assert len(lines) == 3
    assert lines[1].startswith("On card 0, the answer model and ")
    assert lines[2].startswith("On card 1, the answer model and ")
    assert "the reranker" in lines[2] and "the reranker" not in lines[1]
    places[0] = models.Place("answer", "nvidia", "all", 0)
    assert preview._models([])[-1].startswith("On all cards, ")
    places.pop(1)
    places.pop(1)
    assert len(preview._models([])) == 1
    places[0] = models.Place("answer", "nvidia", "0,1", 0)
    places.insert(1, models.Place("scope", "nvidia", "0,1", 0))
    assert [line.split(",")[0] for line in preview._models([])[1:]] == [
        "On card 0",
        "On card 1",
    ]
    places[:2] = [
        models.Place("answer", "nvidia", "", 1),
        models.Place("scope", "nvidia", "", 1),
    ]
    assert len(preview._models([])) == 1
    assert "a card that Kubernetes chooses" in preview._models([])[0]
    places[0] = models.Place("answer", "nvidia", "", 2)
    assert "2 cards that Kubernetes chooses" in preview._models([])[0]


def test_a_missing_file_or_card_stops_install_before_a_change(machine, file):
    with patch.object(models, "missing_files", return_value="No file."):
        assert "No file." in refused(file, machine)
    problem = ValueError("No card.")
    with patch.object(models, "check_cards", side_effect=problem):
        assert "No card." in refused(file, machine)


def test_the_preview_warns_when_numbers_and_uuids_may_overlap(monkeypatch):
    uuid = "GPU-00000000-0000-0000-0000-000000000001"
    places = [
        models.Place("answer", "nvidia", "0,1", 0),
        models.Place("scope", "nvidia", uuid, 0),
        models.Place("reranker", "nvidia", "0", 0),
    ]
    monkeypatch.setattr(models, "places", lambda _: places)
    lines = preview._models([])
    assert len(lines) == 3
    assert any("On card 0" in line for line in lines)
    assert sum("UUID" in line and "one card" in line for line in lines) == 1
    places[1] = models.Place("scope", "nvidia", "all", 0)
    assert not any("UUID" in line for line in preview._models([]))


def test_the_preview_keeps_manual_withdrawals_visible():
    refresh = {"enabled": False, "withdrawals": "manual"}
    assert preview._refresh(refresh) == [
        "Nothing updates the catalog by itself.",
        "You must remove withdrawn datasets by hand.",
    ]


def test_a_cpu_needs_no_allocated_gpu(monkeypatch):
    places = [
        models.Place("embedding", "", "", 0),
        models.Place("answer", "nvidia", "", 1),
    ]
    monkeypatch.setattr(models, "places", lambda _: places)
    get = Mock(return_value={"handler": "nvidia"})
    with pytest.raises(ValueError, match="must choose 1 card but has 0"):
        models.check_cards([], get, {})
    get.assert_called_once_with("runtimeclass", "nvidia")
    places[-1] = models.Place("answer", "nvidia", "", 2)
    with pytest.raises(ValueError, match="must choose 2 cards but has 0"):
        models.check_cards([], get, {})
    places.pop()
    models.check_cards([], get, {})
    assert get.call_count == 2


class Service:
    """Stand in for the HTTP boundary without opening a socket."""

    address = "https://models.example"

    def __init__(self):
        self.requests = []
        # What it gives first. Then it replies as it should.
        self.answers = []

    def send(self, request: HTTPRequest, **limits):
        self.requests.append(
            (
                request.url.removeprefix(self.address),
                dict(request.headers),
                json.loads(request.body),
            )
        )
        body = self.requests[-1][-1]
        answer = self.answers.pop(0) if self.answers else good_reply(body)
        if isinstance(answer, OSError):
            raise answer
        headers = tuple(
            (key.replace("_", "-"), value)
            for key, value in answer.headers.items()
        )
        return HTTPResponse(answer.status, headers, answer.body, request.url)


@pytest.fixture
def service(monkeypatch):
    fake = Service()
    monkeypatch.setattr(model_service, "_pauses", {})

    def send(_, request, **limits):
        return fake.send(request, **limits)

    monkeypatch.setattr(UrllibTransport, "send", send)
    return fake


def role(service, **settings):
    """Return the settings of a role, as the values of the chart have them."""
    given = {"api": "openai", "address": f"{service.address}/v1/"}
    given |= {"model": MODEL, "effort": "low", "keySecret": "model-key"}
    return given | settings


def check(service, *answers, keys=None, **roles):
    service.answers.extend(answers)
    roles = roles or {"answer": role(service), "scope": OFF}
    models.check(roles, keys or {"model-key": SECRET}, Pod())


def test_a_truncated_reply_with_valid_json_fails_preflight(monkeypatch):
    reply = completion(
        '{"reply":{"kind":"clarify","topic":null,"roles":{}}}',
        finish_reason="length",
    )
    monkeypatch.setattr(UrllibTransport, "send", lambda *a, **kw: reply)
    answer = {
        "api": "openai",
        "address": "https://models.example/v1",
        "model": MODEL,
    }
    with pytest.raises(ValueError, match="the reply was cut off"):
        models.check({"answer": answer}, {}, Pod())


def test_a_good_service_gets_one_question_for_each_form(service, capsys):
    check(service)
    for path, headers, body in service.requests:
        assert path == "/v1/chat/completions"
        assert headers["Authorization"] == f"Bearer {SECRET}"
        assert (body["model"], body["reasoning_effort"]) == (MODEL, "low")
        assert body["temperature"] == 0
    assert [fields(body) for _, _, body in service.requests] == [
        "reply",
        "topic kind back_to record roles limits",
        "asks_for",
        "topic_en",
        "status passages",
        "dataset citations order status",
        "datasets",
    ]
    assert capsys.readouterr().out.splitlines() == [
        "Each question of a visitor will go to models.example.",
        "Testing the model of answer.",
    ]


def fields(body):
    form = body["response_format"]["json_schema"]["schema"]
    return " ".join(form["properties"])


@pytest.mark.parametrize(
    ("form", "name"),
    [
        ("reply", "a search"),
        ("topic kind back_to record roles limits", "a follow-up"),
        ("asks_for", "the purpose of a message"),
        ("topic_en", "a translation"),
        ("status passages", "a quote"),
        ("dataset citations order status", "the choice of a file"),
        ("datasets", "a summary"),
        ("decision public_lookup", "the subject check"),
    ],
)
def test_each_refused_form_stops_the_installation(monkeypatch, form, name):
    asked = []

    def refuse(_, request, **limits):
        body = json.loads(request.body)
        asked.append(fields(body))
        return refusal(400) if asked[-1] == form else good_reply(body)

    monkeypatch.setattr(UrllibTransport, "send", refuse)
    answer = role(Service())
    for settings, times in (({}, 2), ({"temperature": "none"}, 1)):
        given = answer | settings
        asked.clear()
        with pytest.raises(
            ValueError, match=f"asked for {name}, .*HTTP 400\\)$"
        ):
            models.check({"answer": given, "scope": given}, {}, Pod())
        # The second time is without a temperature.
        assert (
            asked[-times:]
            == [form] * times
            == [one for one in asked if one == form]
        )


def test_a_model_without_the_answers_about_limits_is_not_enough(monkeypatch):
    def forgetful(_, request, **limits):
        body = json.loads(request.body)
        reply = good_reply(body)
        if "limits" not in fields(body):
            return reply
        text = json.loads(reply.body)["choices"][0]["message"]["content"]
        plan = json.loads(text)
        del plan["limits"]
        return completion(json.dumps(plan))

    monkeypatch.setattr(UrllibTransport, "send", forgetful)
    fault = "asked for a follow-up, the reply doesn't follow the JSON schema"
    with pytest.raises(ValueError, match=fault):
        models.check({"answer": role(Service())}, {}, Pod())


def test_the_message_has_the_line_for_the_temperature(monkeypatch):
    """A service like Anthropic refuses every temperature below 1."""

    def strict(_, request, **limits):
        return strict_reply(json.loads(request.body))

    monkeypatch.setattr(UrllibTransport, "send", strict)
    given = role(Service())
    for name in ("answer", "scope", "summary", "question"):
        with pytest.raises(ValueError) as stopped:
            models.check({name: given}, {}, Pod())
        assert str(stopped.value).endswith(
            "the service refused the model or the form of the request (HTTP "
            "400). Without a temperature, it answered. Try `temperature: "
            f"none` under models.{name}"
        )
        models.check({name: given | {"temperature": "none"}}, {}, Pod())


@pytest.mark.parametrize("status", [400, 422])
@pytest.mark.parametrize(
    ("second", "words"),
    [
        (completion('{"reply":', "length"), "the reply was cut off"),
        (completion("Green."), "doesn't follow the JSON schema"),
        (refusal(429, Retry_After="90"), "(HTTP 429) and says to wait 90 s"),
    ],
)
def test_a_second_fault_does_not_hide_the_first(
    service, status, second, words
):
    with pytest.raises(ValueError) as stopped:
        check(service, refusal(status), second)
    first, _, rest = str(stopped.value).partition(". Without a temperature, ")
    assert first.endswith(f"form of the request (HTTP {status})")
    assert words in rest
    assert rest.endswith("Try `temperature: none` under models.answer")
    assert len(service.requests) == 2


def test_a_short_pause_is_kept_once_for_each_question(service, monkeypatch):
    clock = SimpleNamespace(now=0, slept=[])

    def sleep(seconds):
        clock.slept.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(model_service.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(check_model_service.time, "sleep", sleep)
    busy = refusal(429, Retry_After="40")
    good = completion(
        '{"reply":{"kind":"new_search","topic":"rain","roles":{}}}'
    )
    check(service, busy, good, busy)
    assert clock.slept == [40, 40]
    assert len(service.requests) == FORMS + 3
    for answers in ([busy, busy], [refusal(429, Retry_After="61")]):
        with pytest.raises(ValueError, match="HTTP 429"):
            check(service, *answers)
        clock.now += 100
    assert clock.slept == [40, 40, 40]


def test_the_pod_waits_for_the_slowest_answers():
    """A question can take 90 seconds, and a pause of a minute before."""
    each = 90 + check_model_service.MAX_PAUSE_SECONDS
    asked = check_model_service.QUESTIONS
    answer = sum(len(asked[r]) for r in ("question", "answer", "summary"))
    assert answer * each <= network.ASK_SECONDS
    assert (answer + len(asked["scope"])) * each <= network.POD_SECONDS


@pytest.mark.parametrize(
    ("answer", "fault"),
    [
        (
            Answer(404, b'{"error":{"code":"model_not_found"}}'),
            "has no such model",
        ),
        *(
            (
                refusal(status),
                f"refused the key (HTTP {status}). "
                "Check the key in models.answer.keySecret, and",
            )
            for status in (401, 403)
        ),
        (refusal(404), "has no such address or model"),
        (refusal(429, Retry_After="90"), "no quota left (HTTP 429) and says"),
        (
            completion('{"kind":"new_search","topic":"rain","roles":{}}'),
            "the reply doesn't follow the JSON schema",
        ),
        (completion("Green."), "doesn't follow the JSON schema"),
        (completion('{"reply":{"colour":"blue"}}'), "JSON schema"),
        (completion('["colour"]'), "doesn't follow the JSON schema"),
        (completion(None), "doesn't follow the JSON schema"),
        (Answer(body=b"<html>"), "doesn't reply in the OpenAI format"),
        (completion(None, "length"), "asked for a search, the reply was cut"),
        (completion("{}", choices=2), "doesn't reply in the OpenAI format"),
    ],
)
def test_the_message_says_what_is_wrong(service, answer, fault):
    with pytest.raises(ValueError, match=re.escape(fault)) as stopped:
        check(service, answer)
    assert str(stopped.value).startswith("the test of models.answer failed: ")
    assert SECRET not in str(stopped.value)


def test_only_the_question_service_gets_the_two_plans(service):
    reader = role(service, model="reader", effort="none")
    check(service, answer=role(service), question=reader)
    asked = [
        (body["model"], fields(body).split()[0])
        for _, _, body in service.requests
    ]
    assert asked[-2:] == [("reader", "reply"), ("reader", "topic")]
    # The answer model gets the rest, and a sample of a summary.
    assert [name for name, _ in asked[:-2]] == [MODEL] * (FORMS - 1)
    for _, _, body in service.requests[-2:]:
        assert body["reasoning_effort"] == "none"


def test_a_shared_service_gets_the_forms_of_each_role(service):
    answer, small = role(service), role(service, model="small")
    check(service, answer=answer, scope=answer, summary=small)
    asked = [
        (body["model"], fields(body).split()[0])
        for _, _, body in service.requests
    ]
    assert asked[FORMS:] == [
        (MODEL, "decision"),
        (MODEL, "asks_for"),
        ("small", "datasets"),
    ]
    assert (MODEL, "datasets") not in asked


@pytest.mark.parametrize("off", ["the reranker", "nothing"])
def test_the_answer_model_writes_a_summary_only_with_the_reranker(
    service, off
):
    reranker = {"enabled": off == "nothing"}
    check(service, answer=role(service), reranker=reranker)
    written = [
        f for _, _, b in service.requests if (f := fields(b)) == "datasets"
    ]
    assert len(written) == reranker["enabled"]


@pytest.mark.parametrize("host", ["llm.models.svc", "a.b.svc.cluster.local"])
def test_a_service_in_the_cluster_is_asked(monkeypatch, host):
    requests = []

    def reply(_, request, **options):
        requests.append(request)
        return good_reply(json.loads(request.body))

    monkeypatch.setattr(UrllibTransport, "send", reply)
    address = f"http://{host}:8080/v1"
    inside = {"api": "openai", "address": address, "model": MODEL}
    models.check({"answer": inside}, {}, Pod())
    for request in requests:
        assert request.url == address + "/chat/completions"
        assert "Authorization" not in dict(request.headers)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ('{"reply":{"colour":"green"}}', "JSON schema"),
        ('{"reply":{"kind":"clarify","topic":null,"roles":{}}}', "usable"),
        ('{"reply":{"kind":"new_search","topic":"  ","roles":{}}}', "usable"),
        ('{"reply":{"kind":"new_search","topic":"rain","roles":{}}}', ""),
        ('{"reply":{"kind":"new_search","topic":"fog","roles":{}}}', "usable"),
    ],
)
def test_the_answer_must_plan_a_search(service, content, reason):
    service.answers.append(completion(content))
    asked = model_service.ModelService(service.address + "/v1", MODEL)
    found = Pod().ask(["question", "answer"], asked)
    assert reason in found if reason else not found
    assert len(service.requests) == (1 if reason else FORMS)


def test_the_hosted_installation_stand_in_can_plan(monkeypatch):
    from tests.deployment.k3s.install.stand_ins import KEY, Models

    stand_in = Models()

    def answer(_, request, **limits):
        stand_in.requests.append((request.url, dict(request.headers)))
        reply = stand_in.reply_to(json.loads(request.body))
        return HTTPResponse(reply.status, (), reply.body, request.url)

    monkeypatch.setattr(UrllibTransport, "send", answer)
    role = {
        "api": "openai",
        "address": "https://models.example/v1",
        "model": MODEL,
        "keySecret": "model-key",
    }
    models.check({"answer": role}, {"model-key": KEY}, Pod())
    assert len(stand_in.requests) == FORMS + 1


def test_install_without_an_answer_then_add_one(
    machine, refresh_config, tmp_path
):
    file = refresh_config
    original = file.read_text()
    site = yaml.safe_load(original)
    key = machine.objects.pop(("secret", "model-key"))
    site["models"] = {"answer": None}
    file.write_text(yaml.safe_dump(site))
    status, preview, _ = invoke(file, "--check")
    assert status == 0
    assert "without a language model" in preview
    assert "no AI summary" in preview and "Without the reranker" in preview
    assert "Example Ltd." not in preview
    out = installed(file)
    assert "Search: words, meaning (literal search)" in out
    assert "Summary: off (models.answer: null)" in out
    text = render(tmp_path, machine.releases[-1][1], file)
    deployed = pods(text)
    assert "filtered-embedding" in deployed
    for name in ("answer-model", "scope-model", "reranker", "nvidia.com/gpu"):
        assert name not in text
    for name, flag in (
        ("web", "WEB_LITERAL_SEARCH"),
        ("conversation-api", "SEARCH_API_LITERAL_SEARCH"),
    ):
        env = deployed[name]["containers"][0]["env"]
        assert {"name": flag, "value": "1"} in env
    assert not machine.asked
    machine.copy.reset_mock()
    machine.fill.reset_mock()
    machine.objects["secret", "model-key"] = key
    file.write_text(original)
    installed(file)
    assert machine.asked
    machine.copy.assert_not_called()
    machine.fill.assert_not_called()


def test_models_of_the_operator_stay(machine, folder, file):
    """The operator brought all models, and links between them."""
    models = folder / "models"
    (models / "embedding").mkdir(mode=0o700, parents=True)
    models.chmod(0o700)
    for name in ("embedding.gguf", "embedding/weights", "answer.gguf"):
        (models / name).write_text("theirs")
    model_folder(models / "embedding")
    (models / "embedding/link").symlink_to("weights")
    before = tree(models)
    installed(file)
    assert tree(models) == before


def test_two_cards_install_and_warm_only_the_answer(
    machine, folder, refresh_config, tmp_path, monkeypatch
):
    file = refresh_config
    example = commands_under(
        "models.md", "Use two cards in one machine", "yaml"
    )
    requests = commands_under(
        "models.md", "Use two cards in one machine", "yaml", block=2
    )
    site = yaml.safe_load(file.read_text())
    site["models"] = yaml.safe_load(example)["models"]
    text = yaml.safe_dump({k: v for k, v in site.items() if k != "requests"})
    # The reader puts the lines at the end of the part, as they are.
    text += yaml.safe_dump({"requests": site["requests"]}) + requests
    file.write_text(text)
    del machine.objects["secret", "model-key"]
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "13696 MiB" in out and "15232 MiB" in out
    assert "3450 mCPU" in out and "74 GB" in out
    assert (
        "On this machine: the answer model on card 0, "
        "the embedding model on the CPU, the reranker on card 1."
    ) in out
    assert "share" not in out
    files = folder / "models/reranker"
    missing = (
        f"The reranker's files are missing or damaged in {files}: "
        "model.safetensors"
    )
    assert missing in out and missing in refused(file, machine)
    download_reranker(machine, folder, tmp_path)
    monkeypatch.setattr(models, "ROOT", inputs.ROOT)
    assert "model.safetensors" in refused(file, machine)
    monkeypatch.setattr(models, "ROOT", tmp_path)
    weights = files / "model.safetensors"
    weights.unlink()
    weights.symlink_to("config.json")
    assert "model.safetensors" in refused(file, machine)
    weights.unlink()
    weights.write_bytes(b"weights\n")
    assert files.stat().st_mode & 0o777 == 0o700
    assert "files are missing or damaged" not in invoke(file, "--check")[1]
    assert (
        "Kubernetes has no RuntimeClass nvidia, which models.answer.device"
        in refused(file, machine)
    )
    machine.objects["runtimeclass", "nvidia"] = {"handler": "nvidia"}
    machine.cards = ["GPU-0a"]
    no_card = "nvidia-smi doesn't list the card in models.reranker.device"
    assert no_card in refused(file, machine)
    machine.cards = ["GPU-0a", "GPU-1b"]
    assert "bytes more for install" in refused(file, machine)
    shutil.disk_usage.return_value.free = 74_000_000_000
    fetch = unittest.mock.Mock()
    monkeypatch.setattr(preparation, "fetch", fetch)

    def warm(words: list[str]):
        assert words == [
            "service/conversation-api",
            "--",
            "python",
            "-m",
            "depositarai.operations.shared.runtime_probe",
            "--role=planner",
        ]
        assert "onlyIndex" not in machine.values
        return b'{"status":"ready"}'

    probe = unittest.mock.Mock(side_effect=warm)
    monkeypatch.setattr(machine, "exec", probe, raising=False)
    out = installed(file)
    probe.assert_called_once()
    assert model_policy.ANSWER_MODEL_DIGEST in out
    fetch.assert_called_once()
    assert fetch.call_args.args == (folder / "models/api",)
    assert fetch.call_args.kwargs["names"] == [model_policy.ANSWER_MODEL]
    assert not machine.asked
    text = render(tmp_path, machine.values, file)
    assert validate(text).returncode == 0
    workloads = pods(text)
    assert "scope-model" not in workloads
    assert "nvidia.com/gpu" not in text
    for name, device in (("answer-model", "0"), ("reranker", "1")):
        pod = workloads[name]
        assert pod["runtimeClassName"] == "nvidia"
        [container] = pod["containers"]
        env = {e["name"]: e["value"] for e in container["env"]}
        assert env["NVIDIA_VISIBLE_DEVICES"] == device
        assert container["resources"]["requests"]["memory"] == "4Gi"
    [answer] = workloads["answer-model"]["containers"]
    assert answer["image"] == RELEASE["images"]["scope-model"]
    assert {"name": "OLLAMA_NO_CLOUD", "value": "1"} in answer["env"]
    assert {
        "name": "model-cache",
        "mountPath": "/models",
        "subPath": "api",
        "readOnly": True,
    } in answer["volumeMounts"]
    ingress = [
        row["spec"]["ingress"]
        for row in kubernetes_yaml.objects(text)
        if row["kind"] == "NetworkPolicy"
        and row["spec"]["podSelector"]
        .get("matchLabels", {})
        .get("app.kubernetes.io/component")
        == "answer-model"
        and "ingress" in row["spec"]
    ]
    [[rule]] = ingress
    [peer] = rule["from"]
    labels = peer["podSelector"]["matchLabels"]
    assert labels["app.kubernetes.io/component"] == "conversation-api"
    assert rule["ports"] == [{"port": 11434}]
    assert "conversation-api-to-answer-address" not in text

    probe.side_effect = subprocess.CalledProcessError(1, "exec")
    status, out, err = invoke(file)
    assert status == 1 and "kubectl exec failed" in err
    assert "The site runs" not in out


@pytest.mark.parametrize(
    ("answer", "reranker", "place"),
    [
        ("0", "0", "On card 0"),
        ("all", "1", "On card 1"),
        ("0,1", "1,2", "On card 1"),
        ("0,1", "2,1", "On card 1"),
    ],
)
def test_check_says_that_two_models_share_a_card(
    machine, file, answer, reranker, place
):
    values = yaml.safe_load(file.read_text())
    values["models"] = {
        "answer": {"device": answer},
        "scope": {"use": "answer"},
        "reranker": {"device": reranker},
    }
    file.write_text(yaml.safe_dump(values))
    out = invoke(file, "--check")[1]
    assert (
        f"{place}, the answer model and the reranker share the memory. "
        "Check that it is enough."
    ) in out.splitlines()


def test_one_card_installs_the_scope_model_beside_a_service(
    machine, folder, file, tmp_path, monkeypatch
):
    example = commands_under(
        "models.md", "Use our model for the subject check", "yaml"
    )
    card = yaml.safe_load(example)
    site = yaml.safe_load(file.read_text())
    site["models"] = card["models"]
    site["requests"].update(card["requests"])
    file.write_text(yaml.safe_dump(site))
    machine.objects["runtimeclass", "nvidia"] = {"handler": "nvidia"}
    machine.cards = ["GPU-0a"]
    assert "The first install needs 66 GB" in invoke(file, "--check")[1]
    assert "bytes more for install" in refused(file, machine)
    shutil.disk_usage.return_value.free = 66_000_000_000
    fetch = Mock()
    monkeypatch.setattr(preparation, "fetch", fetch)
    probe = Mock(return_value=b'{"status":"ready"}')
    monkeypatch.setattr(machine, "exec", probe, raising=False)
    digest = model_policy.SCOPE_WEIGHTS_DIGEST
    weights = folder / f"models/api/blobs/sha256-{digest}"

    def whole(path, size):
        return path == weights and path.exists()

    monkeypatch.setattr(models, "_has_size", whole)
    for _ in range(2):
        assert model_policy.SCOPE_MODEL_DIGEST in installed(file)
        fetch.assert_called_once_with(
            folder / "models/api",
            source=weights,
            names=[model_policy.SCOPE_MODEL],
        )
        [role] = [w for w in probe.call_args.args[0] if "--role" in w]
        assert role == "--role=scope"
        fetch.reset_mock()
    # The second start reuses the file.
    [download] = [
        words[-3:] for words in machine.programs if str(weights) in words
    ]
    assert download == [model_policy.SCOPE_WEIGHTS_URL, digest, str(weights)]
    workloads = pods(render(tmp_path, machine.values, file))
    [container] = workloads["scope-model"]["containers"]
    env = {row["name"]: row.get("value") for row in container["env"]}
    assert env["NVIDIA_VISIBLE_DEVICES"] == "0"
    assert not {"answer-model", "reranker"} & workloads.keys()


def test_no_key_goes_over_http_to_the_internet(machine, file):
    address = "http://models.example/v1"
    file.write_text(file.read_text().replace(f"https{address[4:]}", address))
    refused(file, machine)
    assert machine.asked == []


def test_disabled_summary_needs_no_key_or_question(
    machine, file, folder, tmp_path
):
    values = yaml.safe_load(file.read_text())
    roles = values["models"]
    roles["summary"] = roles["answer"] | {
        "address": "https://summary.example/v1",
        "provider": "Summary service",
        "keySecret": "summary-key",
    }
    file.write_text(yaml.safe_dump(values))
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    assert "models.summary has no effect" in out
    assert "Summary service" not in out
    replace_key(machine, "summary-key", "example")
    assert "models.summary has no effect" in installed(file)
    assert not any("summary-key" in words for words in machine.programs)
    assert len(machine.questions) == FORMS
    assert "summary-key" not in machine.values["inputs"]["serviceKeys"]
    assert "summary-model-key" not in str(templates(machine, tmp_path, file))

    roles["reranker"] = reranker_on_a_card(machine, folder, tmp_path)
    file.write_text(yaml.safe_dump(values))
    assert "Summary service" in invoke(file, "--check")[1]
    installed(file)
    assert machine.asked[-1] == "https://summary.example/v1/chat/completions"
    assert "summary-model-key" in str(templates(machine, tmp_path, file))


def test_a_missing_secret_leaves_the_site_running(machine, file, folder):
    installed(file)
    as_new(machine)
    del machine.objects["secret", "model-key"]
    before = tree(folder)
    assert "the Secret named by keySecret has no key" in refused(file, machine)
    assert tree(folder) == before


def test_the_api_gets_the_key_that_passed_even_if_the_source_changes(
    machine, file, tmp_path
):
    installed(file)
    replace_key(machine, "model-key", "tested-key")
    send = machine.send

    def change(request, **limits):
        replace_key(machine, "model-key", "untested-key")
        return send(request, **limits)

    machine.send = change
    installed(file)
    after = templates(machine, tmp_path, file)
    volumes = after["conversation-api"]["spec"]["volumes"]
    [volume] = [v for v in volumes if v["name"] == "answer-model-key"]
    name = volume["secret"]["secretName"]
    data = machine.objects["secret", name]["data"]
    assert base64.b64decode(data["key"]) == b"tested-key"
    machine.reply = refusal(401)
    as_new(machine)
    assert "refused the key" in refused(file, machine)


def test_the_same_key_has_a_private_name_on_each_site(machine, folder, file):
    installed(file)
    version = machine.values["inputs"]["serviceKeys"]["model-key"]
    other = folder.parent / "other"
    (other / "private").mkdir(parents=True, mode=0o700)
    inputs.write(other / "private" / inputs.KEY_SALT, "0" * 64)
    row = inputs.service_keys(other, {"model-key": "key"})["model-key"]
    assert row["metadata"]["name"] != version
    assert (
        sha256(compact_json(row["data"]) + b"\n").hexdigest()[:16]
        not in version
    )


def test_install_refuses_a_manual_override_of_the_tested_key(machine, file):
    name = "servicekey-" + "f" * 64
    with file.open("a") as settings:
        settings.write(f"inputs: {{serviceKeys: {{model-key: {name}}}}}\n")
    assert "inputs.serviceKeys: the commands set this" in refused(
        file, machine
    )
    assert not machine.questions


@pytest.mark.parametrize("kind", ["NetworkPolicy", "Pod"])
def test_lost_create_reply_removes_the_object(
    machine, file, monkeypatch, kind
):
    real = machine.network

    def lost(action, words, options):
        reply = real(action, words, options)
        if action == "create" and json.loads(options["input"])["kind"] == kind:
            raise subprocess.CalledProcessError(1, words)
        return reply

    monkeypatch.setattr(machine, "network", lost)
    assert "Check the model test Pod" in refused_probe(file, machine)
    assert not machine.probe_objects
    assert not machine.asked


def test_failed_exec_does_not_report_a_bad_model_reply(
    machine, file, monkeypatch
):
    real = machine.network

    def failed(action, words, options):
        if action == "exec":
            raise subprocess.CalledProcessError(
                1, words, stderr=b"private diagnostic"
            )
        return real(action, words, options)

    monkeypatch.setattr(machine, "network", failed)
    err = refused_probe(file, machine)
    assert "Check the model test Pod" in err
    assert "private diagnostic" not in err
    assert not machine.probe_objects and not machine.asked


@pytest.mark.parametrize("refused_key", [False, True])
def test_slow_deletion_preserves_the_model_result(
    machine, file, monkeypatch, refused_key
):
    real = machine.network

    def slow(action, words, options):
        if action == "delete" and words[0] == "pod":
            pod = machine.probe_objects[words[1]]
            grace = pod["spec"].get("terminationGracePeriodSeconds", 30)
            if refused_key or grace + 1 > options["timeout"]:
                raise subprocess.TimeoutExpired(words, options["timeout"])
        return real(action, words, options)

    monkeypatch.setattr(machine, "network", slow)
    if refused_key:
        machine.reply = refusal(401)
        assert "refused the key" in invoke(file)[2]
        assert all(
            obj["kind"] == "Pod" for obj in machine.probe_objects.values()
        )
    else:
        installed(file)
        assert not machine.probe_objects


def test_restart_clears_only_the_previous_check(machine, file, monkeypatch):
    real = machine.network

    def disconnected(action, words, options):
        if action == "delete" and words[0] != "pod,networkpolicy":
            raise subprocess.TimeoutExpired(words, options["timeout"])
        return real(action, words, options)

    with monkeypatch.context() as patcher:
        patcher.setattr(machine, "network", disconnected)
        assert invoke(file)[0] == 1
    labels = machine.objects["namespace", "depositarai"]["metadata"]["labels"]
    assert FOLDER_LABEL in labels
    old = machine.probe_objects
    assert {obj["kind"] for obj in old.values()} == {"Pod", "NetworkPolicy"}
    assert all(
        obj["metadata"]["labels"]["depositarai-model-check"] == "true"
        for obj in old.values()
    )
    old["other"] = {"kind": "Pod", "metadata": {"labels": {}}}
    installed(file)
    assert list(old) == ["other"]
    assert len(machine.asked) == 2 * FORMS


def test_model_image_guard_uses_the_site_image_disk(
    machine, file, monkeypatch, tmp_path
):
    disk = str(tmp_path / "images")
    monkeypatch.setenv("K3S_IMAGE_STORE", disk)
    installed(file)
    assert [
        words[5]
        for words in machine.programs
        if len(words) > 4 and words[4] == "guard"
    ] == [disk]


def test_model_image_has_the_release_pull_window(machine, file, monkeypatch):
    real = machine.network

    def pulling(action, words, options):
        if action == "wait":
            assert "--timeout=30m" in words
            assert options["timeout"] > 30 * 60
            pod = machine.probe_objects[words[1].removeprefix("pod/")]
            assert pod["spec"]["activeDeadlineSeconds"] > 30 * 60
        return real(action, words, options)

    monkeypatch.setattr(machine, "network", pulling)
    assert "Waiting for the Pod that tests the model" in installed(file)
