import base64
import copy
import json
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from depositarai.operations.deployment.install import inputs
from depositarai.operations.deployment.refresh.record import (
    SLOT,
    STATE,
)
from depositarai.transport.http import HTTPResponse
from tests.api.shared.test_model_service import completion, refusal
from tests.support.service_forms import strict_reply

from . import stand_in_machine
from .stand_in_machine import (
    FORMS,
    RELEASE,
    as_new,
    installed,
    invoke,
    later,
    pods,
    refused,
    refused_probe,
    render,
    replace_key,
    reranker_on_a_card,
    templates,
    tree,
)


@pytest.mark.parametrize("days", [364, 366])
def test_an_ended_certificate_of_the_index_is_replaced_first(
    machine, folder, file, tmp_path, days
):
    """Nothing can talk to the index, and its Pod is never ready again."""
    installed(file)
    before = tree(folder / "build")
    kept = {key for key in machine.objects if key[0] != "service"}
    as_new(machine)
    with later(machine, days):
        out = installed(file)
    ended = days > 365
    assert ("Removing the programs" in out) == ended
    assert ("uninstall" in machine.changes) == ended
    # The index runs with the new certificate before anybody asks it.
    only_index = [made.get("onlyIndex") for _, made, _ in machine.releases]
    assert only_index == ([True, None] if ended else [None])
    names = {made["inputs"]["catalogTLS"] for _, made, _ in machine.releases}
    assert len(names) == 1
    assert kept <= machine.objects.keys()
    assert tree(folder / "build") == before
    # Before that, the release looked at the settings of the whole site.
    assert len(machine.checks) == ended
    for made in machine.checks:
        text = render(tmp_path, made, file)
        last = render(tmp_path, machine.releases[-1][1], file)
        assert set(pods(text)) == set(pods(last))
        for image in RELEASE["images"].values():
            assert (image in text) == (image in last)


def test_a_new_ca_replaces_the_index_too(machine, folder, file):
    """No new program would trust the index that still runs."""
    installed(file)
    before = (folder / "private" / inputs.INDEX_CA).read_bytes()
    # Everything but the CA is new.
    with later(machine, 3100):
        with patch.object(inputs, "RENEW_CA", timedelta()):
            inputs.make_files(folder)
        for key, row in inputs.objects(folder).items():
            machine.objects["secret", row["metadata"]["name"]] = row
            machine.values["inputs"][key] = row["metadata"]["name"]
        installed(file)
    assert "uninstall" in machine.changes
    assert (folder / "private" / inputs.INDEX_CA).read_bytes() != before


def test_an_index_certificate_nobody_can_see_is_no_ended_one(
    machine, folder, file
):
    """Its Secret is gone, and the folder already has the next one."""
    installed(file)
    name = machine.values["inputs"]["catalogTLS"]
    del machine.objects["secret", name]
    as_new(machine)
    with later(machine, 366):
        status, _, err = invoke(file)
    assert status == 1 and f"the Secret {name} has no root-ca.pem" in err
    assert "uninstall" not in machine.changes and not machine.releases


@pytest.mark.parametrize("name", ["index/node.pem", inputs.INDEX_CA])
def test_a_certificate_nobody_can_read_is_no_ended_one(
    machine, folder, file, name
):
    installed(file)
    as_new(machine)
    real = Path.read_bytes

    def read(path):
        if path == folder / "private" / name:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    with patch.object(Path, "read_bytes", read):
        assert "Permission denied" in refused(file, machine)


@pytest.mark.parametrize("days", [300, 366])
def test_with_the_refresh_an_ended_certificate_stops(
    machine, refresh_config, days
):
    installed(refresh_config)
    as_new(machine)
    with later(machine, days):
        status, _, err = invoke(refresh_config)
    ended = days > 365
    assert ("the certificate of the index has ended" in err) == ended
    assert (status, len(machine.releases)) == ((1, 0) if ended else (0, 1))
    assert "uninstall" not in machine.changes
    # The refresh of the next night still runs, and says it too.
    assert machine.timers


def test_a_model_that_cannot_do_the_work_stops_first(machine, folder, file):
    machine.reply = refusal(401)
    assert (
        "models.answer failed: asked for a search, the service refused the key"
        in refused_probe(file, machine)
    )
    assert (folder / "mark").exists()
    assert not machine.copy.called
    assert not (folder / "private/api_key").exists()


def test_one_line_leaves_out_the_temperature(
    machine, file, tmp_path, monkeypatch
):
    monkeypatch.setattr(stand_in_machine, "good_reply", strict_reply)
    line = "temperature: none"
    assert f"Try `{line}` under models.answer" in refused_probe(file, machine)
    assert not machine.copy.called
    settings = yaml.safe_load(file.read_text())
    settings["models"]["answer"] |= yaml.safe_load(line)
    file.write_text(yaml.safe_dump(settings))
    installed(file)
    pod = templates(machine, tmp_path, file)["conversation-api"]["spec"]
    [container] = pod["containers"]
    setting = {"name": "SEARCH_API_ANSWER_TEMPERATURE", "value": "none"}
    assert setting in container["env"]


def test_only_other_models_are_asked_again(machine, file):
    installed(file)
    # The certificates can be renewed while the service is away.
    machine.reply = refusal(500)
    installed(file)
    assert set(machine.asked) == {"https://models.example/v1/chat/completions"}
    assert len(machine.asked) == FORMS
    text = file.read_text().replace("name-of-the-model", "another-model")
    file.write_text(text)
    assert "the service failed (HTTP 500)" in invoke(file)[2]
    assert len(machine.asked) == FORMS + 1


def test_a_separate_question_service_is_tested_on_each_change(machine, file):
    settings = yaml.safe_load(file.read_text())
    reader = settings["models"]["question"] = {
        "api": "openai",
        "address": "http://reader.models.svc/v1",
        "model": "reader",
        "effort": "none",
        "provider": "own",
        "keySecret": "reader-key",
    }
    replace_key(machine, "reader-key", "example")
    file.write_text(yaml.safe_dump(settings))
    installed(file)
    plans = [
        q for q in machine.questions if q.url.startswith(reader["address"])
    ]
    assert len(plans) == 2
    assert len(machine.questions) == FORMS
    assert all(json.loads(q.body)["reasoning_effort"] == "none" for q in plans)
    assert all(
        dict(q.headers)["Authorization"] == "Bearer example" for q in plans
    )
    machine.questions.clear()
    installed(file)
    assert not machine.questions
    replace_key(machine, "reader-key", "changed")
    installed(file)
    assert len(machine.questions) == 2
    assert all(q.url.startswith(reader["address"]) for q in machine.questions)
    del settings["models"]["question"]
    file.write_text(yaml.safe_dump(settings))
    machine.questions.clear()
    installed(file)
    assert len(machine.questions) == FORMS
    assert all(
        not q.url.startswith(reader["address"]) for q in machine.questions
    )


def test_a_new_setting_without_a_value_asks_nobody(machine, file, monkeypatch):
    installed(file)
    values = machine.all_values()
    del values["models"]["answer"]["temperature"]  # as in an older version
    monkeypatch.setattr(machine, "all_values", lambda: values)
    machine.reply = refusal(500)
    installed(file)
    assert len(machine.asked) == FORMS


def test_the_answer_model_is_asked_again_for_a_new_step(
    machine, file, folder, tmp_path
):
    installed(file)
    settings = yaml.safe_load(file.read_text())
    reranker = reranker_on_a_card(machine, folder, tmp_path)
    settings["models"]["reranker"] = reranker
    file.write_text(yaml.safe_dump(settings))
    installed(file)
    assert len(machine.questions) == 2 * FORMS + 1
    assert (
        "datasets"
        in json.loads(machine.questions[-1].body)["response_format"][
            "json_schema"
        ]["schema"]["properties"]
    )


@pytest.mark.parametrize("role", ["answer", "scope", "summary"])
def test_only_the_api_restarts_with_the_tested_key(
    machine, tmp_path, file, folder, role
):
    settings = yaml.safe_load(file.read_text())
    roles = settings["models"]
    roles["reranker"] = reranker_on_a_card(machine, folder, tmp_path)
    for other in ("scope", "summary"):
        roles[other] = roles["answer"] | {"keySecret": f"{other}-key"}
        replace_key(machine, f"{other}-key", other)
    file.write_text(yaml.safe_dump(settings))
    installed(file)
    before = templates(machine, tmp_path, file)
    name = roles[role]["keySecret"]
    key = "new-example-value"
    replace_key(machine, name, key + "\n")
    machine.questions.clear()
    out = installed(file)
    questions = [*machine.questions]
    count, last = {
        "answer": (FORMS, "citations"),
        "scope": (2, "asks_for"),
        "summary": (1, "datasets"),
    }[role]
    assert len(questions) == count
    for question in questions:
        assert dict(question.headers)["Authorization"] == f"Bearer {key}"
    assert last in str(json.loads(questions[-1].body)["response_format"])
    after = templates(machine, tmp_path, file)
    assert {n for n in before if before[n] != after[n]} == {"conversation-api"}
    volumes = after["conversation-api"]["spec"]["volumes"]
    [mounted] = [v for v in volumes if v["name"] == f"{role}-model-key"]
    version = mounted["secret"]["secretName"]
    stored = machine.objects["secret", version]
    assert stored["immutable"]
    assert base64.b64decode(stored["data"]["key"]) == key.encode()
    shown = out + str(machine.programs) + str(machine.values) + str(after)
    assert key not in shown and stored["data"]["key"] not in shown
    assert sha256(key.encode()).hexdigest()[:16] not in shown
    machine.reply = refusal(500)
    for same in (key, key + "\n"):
        replace_key(machine, name, same)
        installed(file)
        assert templates(machine, tmp_path, file) == after
    assert machine.questions == questions


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("interrupted", [False, True])
def test_a_refused_replacement_stops_even_before_rollback(
    machine, file, folder, status, interrupted
):
    installed(file)
    if interrupted:
        machine.helm.append("pending-upgrade")
    as_new(machine)
    key = "refused-example-value"
    replace_key(machine, "model-key", key)
    machine.reply = HTTPResponse(status, (), key.encode(), "")
    before = tree(folder)
    result, out, err = invoke(file)
    assert result == 1 and not machine.changes and not machine.releases
    assert tree(folder) == before
    assert "refused the key" in err and "models.answer.keySecret" in err
    assert key not in out + err


@pytest.mark.parametrize(
    ("status", "good", "name"),
    [
        ("pending-upgrade", "deployed", ""),
        # The objects of an old site keep their name.
        ("failed", "superseded", "depositarai-shadow"),
    ],
)
def test_a_refreshed_site_goes_back_before_reading_its_settings(
    machine, folder, refresh_config, status, good, name
):
    installed(refresh_config)
    slot = "0123456789abcdef"
    state = json.loads((folder / STATE).read_text())
    state["active"]["slot"] = slot
    inputs.write(folder / STATE, json.dumps(state))
    service = machine.objects["service", "conversation-api"]
    service["spec"]["selector"][SLOT] = slot
    # The release synced the slot before starting the interrupted upgrade.
    machine.saved[2] = copy.deepcopy(machine.values)
    machine.saved[3] = copy.deepcopy(machine.values)
    machine.saved[3]["refresh"]["slot"] = slot
    if status == "failed":
        # The previous chart still calls this slot cutover.refreshSlot.
        old = machine.saved[3]
        old["cutover"] = {
            "nodeName": old.pop("placement")["nodeName"],
            "refreshSlot": old.pop("refresh")["slot"],
        }
    machine.helm = ["superseded", "superseded", good, status]
    machine.values["inputs"]["catalogTLS"] = "never-stored"
    machine.saved[3]["nameOverride"] = name
    machine.programs.clear()
    as_new(machine)

    installed(refresh_config)
    assert machine.changes.count("rollback") == 1
    assert "uninstall" not in machine.changes
    assert len(machine.releases) == 1 and machine.timers
    assert machine.releases[0][1]["nameOverride"] == name
    assert json.loads((folder / STATE).read_text()) == state
    commands = [words[3:] for words in machine.programs if words[0] == "helm"]
    rollback = commands.index(
        ["rollback", "depositarai", "3", "--server-side=false"]
    )
    for words in commands[:rollback]:
        if words[:2] == ["get", "values"]:
            assert words[3:5] == ["--revision", "3"]


def test_the_release_itself_goes_on_with_the_slot_of_the_refresh(
    machine, folder, refresh_config
):
    installed(refresh_config)
    slot = "0123456789abcdef"
    state = json.loads((folder / STATE).read_text())
    state["active"]["slot"] = slot
    inputs.write(folder / STATE, json.dumps(state))
    machine.objects["service", "conversation-api"]["spec"]["selector"] = {
        SLOT: slot
    }
    # The newest good revision still names `first`, which has no programs.
    machine.saved[2] = copy.deepcopy(machine.values)
    machine.helm.append("pending-upgrade")
    machine.values["refresh"]["slot"] = slot
    machine.values["nameOverride"] = "depositarai-shadow"
    machine.syncs_slot = True
    as_new(machine)

    installed(refresh_config)
    assert "rollback" not in machine.changes and len(machine.releases) == 1
    assert machine.releases[0][1]["nameOverride"] == "depositarai-shadow"


def test_a_refreshed_site_without_a_good_revision_stops(
    machine, refresh_config
):
    installed(refresh_config)
    machine.helm = ["failed", "pending-upgrade"]
    as_new(machine)
    status, _, err = invoke(refresh_config)
    assert status == 1 and "no good Helm revision" in err
    assert not machine.changes and not machine.releases


def test_it_never_moves_the_visitors_of_a_refreshed_site(
    machine, folder, refresh_config
):
    """The record of the refresh is gone, and the last release broke off."""
    installed(refresh_config)
    (folder / STATE).unlink()
    service = machine.objects["service", "conversation-api"]
    service["spec"]["selector"][SLOT] = "0123456789abcdef"
    machine.helm.append("pending-upgrade")
    as_new(machine)
    status, _, err = invoke(refresh_config)
    assert status == 1 and not machine.releases
    assert "rollback" not in machine.changes
    assert "k3s_refresh_journal_missing" in err
    assert "Put the newest copy back" in err


def test_unusable_plan_stops_before_rollback_or_catalog(machine, file):
    machine.reply = completion(
        '{"reply":{"topic":null,"kind":"clarify","roles":{}}}'
    )
    err = refused_probe(file, machine)
    assert "usable" in err and "models.answer" in err
    assert "Site: install.prepare" in err
    assert "Search: Unknown" in err and "Summary: Unknown" in err
    assert not machine.copy.called
    assert len(machine.questions) == 1
    assert not machine.probe_objects


@pytest.mark.parametrize("upgrade", [False, True])
def test_api_network_check_is_isolated_and_removed(machine, file, upgrade):
    if upgrade:
        installed(file)
        machine.probe_history.clear()
        machine.asked.clear()
    file.write_text(
        file.read_text().replace(
            "https://models.example/v1", "http://ollama.models.svc:11434/v1"
        )
    )
    installed(file)
    assert not machine.probe_objects
    [pod] = [row for row in machine.probe_history if row["kind"] == "Pod"]
    labels = pod["metadata"]["labels"]
    assert "app.kubernetes.io/component" not in labels
    spec = pod["spec"]
    affinity = spec["affinity"]["nodeAffinity"]
    required = affinity["requiredDuringSchedulingIgnoredDuringExecution"]
    [term] = required["nodeSelectorTerms"]
    assert term["matchFields"] == [
        {"key": "metadata.name", "operator": "In", "values": ["node-1"]}
    ]
    assert not spec["automountServiceAccountToken"]
    assert "volumes" not in spec
    [worker] = spec["containers"]
    assert worker["image"] == RELEASE["images"]["conversation-api"]
    policies = [
        row["spec"]
        for row in machine.probe_history
        if row["kind"] == "NetworkPolicy"
    ]
    assert all(p["podSelector"]["matchLabels"] == labels for p in policies)
    assert machine.probe_history[-1] == pod
    assert len(policies) == 3
    [deny] = [p for p in policies if "Ingress" in p["policyTypes"]]
    assert not deny.get("ingress")
    assert not deny.get("egress")
    assert all(p["policyTypes"] == ["Egress"] for p in policies if p != deny)
    assert "models" in str(policies)
    assert set(machine.asked) == {
        "http://ollama.models.svc:11434/v1/chat/completions"
    }
    assert "Bearer" not in str(machine.programs)
    assert "Bearer" not in str(machine.probe_history)
