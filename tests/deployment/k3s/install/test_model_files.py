"""Check the files of the models, the room for them and the cards early."""

import shutil
import subprocess
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from depositarai import model_policy
from depositarai.operations.deployment.install import inputs, models
from depositarai.operations.models import preparation
from tests.support.handbook import commands_under

from .stand_in_machine import (
    installed,
    invoke,
    pods,
    refused,
    render,
)


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_files_that_came_by_hand_need_no_download(
    machine, file, folder, flags
):
    values = yaml.safe_load(file.read_text())
    values["models"] = {
        "answer": {"device": "0"},
        "scope": {"device": "0"},
        "reranker": {"enabled": False},
    }
    file.write_text(yaml.safe_dump(values))
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    assert "The first install needs 79 GB" in out
    (folder / "models").mkdir(mode=0o700)
    store = folder / "models/api"
    for model in (model_policy.SCOPE_MODEL, model_policy.ANSWER_MODEL):
        raw = preparation.pinned_manifest(model).read_bytes()
        path = store / preparation.manifest_path(model)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        path.chmod(0o600)
        for relative, record in preparation._blob_records(raw):
            blob = store / relative
            blob.parent.mkdir(exist_ok=True)
            with blob.open("wb") as stream:
                stream.truncate(record["bytes"])
    blob.write_bytes(b"")
    status, _, err = invoke(file, *flags)
    assert status == 1 and not machine.changes
    assert f"Delete {blob}" in err
    with blob.open("wb") as stream:
        stream.truncate(record["bytes"])
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    # Both files came by hand, so nothing is left to download.
    assert "the subject check on card 0" in out and "60 GB" in out


@pytest.mark.parametrize(
    ("answer", "scope"),
    [
        ({"device": "cpu"}, {"use": "answer"}),
        (
            {"device": None, "address": None},
            {"use": "answer", "address": None},
        ),
        (
            {"device": "0"},
            {
                "api": "ollama",
                "address": "http://models.example.svc",
                "use": None,
            },
        ),
        (
            {"device": "0"},
            {"api": "ollama", "address": "http://172.20.0.4:8080"},
        ),
        (
            {"device": "cpu"},
            {"api": "ollama", "address": "http://172.20.0.4:8080"},
        ),
    ],
)
def test_install_gets_each_answer_model_that_runs_here(
    machine, file, folder, monkeypatch, answer, scope
):
    values = yaml.safe_load(file.read_text())
    values["models"] = {
        "answer": answer,
        "scope": scope,
        "reranker": {"enabled": False},
    }
    file.write_text(yaml.safe_dump(values))
    machine.objects["runtimeclass", "nvidia"] = {"handler": "nvidia"}
    machine.cards = ["GPU-1"]
    machine.objects["runtimeclass", "depositarai-nvidia"] = {
        "handler": "nvidia"
    }
    machine.nodes[0]["status"]["allocatable"] = {"nvidia.com/gpu": "2"}
    del machine.objects["secret", "model-key"]
    status, out, _ = invoke(file, "--check")
    assert status == 0 and "The first install needs 74 GB" in out
    assert "bytes more for install" in refused(file, machine)
    shutil.disk_usage.return_value.free = 74_000_000_000
    fetch = unittest.mock.Mock()
    monkeypatch.setattr(preparation, "fetch", fetch)
    probe = unittest.mock.Mock(return_value=b"")
    monkeypatch.setattr(machine, "exec", probe, raising=False)
    installed(file)
    fetch.assert_called_once()
    assert fetch.call_args.kwargs["names"] == [model_policy.ANSWER_MODEL]
    assert probe.called is (answer["device"] != "cpu")


@pytest.mark.parametrize(
    ("role", "heading", "room"),
    [
        ("scope", "Use our model for the subject check", 66),
        ("question", "Let a small model read the questions", 67),
    ],
)
def test_one_card_installs_our_small_model_beside_a_service(
    monkeypatch, tmp_path, machine, file, role, heading, room
):
    example = yaml.safe_load(commands_under("models.md", heading, "yaml"))
    site = yaml.safe_load(file.read_text())
    site["models"] |= example["models"]
    site["requests"] |= example["requests"]
    file.write_text(yaml.safe_dump(site))
    machine.objects["runtimeclass", "nvidia"] = {"handler": "nvidia"}
    machine.cards = ["GPU-0a", "GPU-0b"]
    preview = invoke(file, "--check")[1]
    assert f"The first install needs {room} GB" in preview
    assert "Each question goes in full to Example Ltd." in preview
    assert "bytes more for install" in refused(file, machine)
    shutil.disk_usage.return_value.free = room * 10**9
    fetch = Mock()
    monkeypatch.setattr(preparation, "fetch", fetch)
    probe = Mock(return_value=b'{"status":"ready"}')
    monkeypatch.setattr(machine, "exec", probe, raising=False)
    name, manifest, digest, url = (
        getattr(model_policy, f"{role.upper()}_{pin}")
        for pin in ("MODEL", "MODEL_DIGEST", "WEIGHTS_DIGEST", "WEIGHTS_URL")
    )
    store = Path(site["storage"]["folder"]) / "models/api"
    weights = store / f"blobs/sha256-{digest}"

    def whole(path, size):
        return path == weights and path.exists()

    monkeypatch.setattr(models, "_has_size", whole)
    for _ in range(2):
        assert manifest in installed(file)
        fetch.assert_called_once_with(store, source=weights, names=[name])
        assert f"--role={role}" in probe.call_args.args[0]
        fetch.reset_mock()
    # The second start reuses the file.
    [download] = [
        words[-3:] for words in machine.programs if str(weights) in words
    ]
    assert download == [url, digest, str(weights)]
    workloads = pods(render(tmp_path, machine.values, file))
    [container] = workloads[f"{role}-model"]["containers"]
    env = {row["name"]: row.get("value") for row in container["env"]}
    device = example["models"][role]["device"]
    assert env["NVIDIA_VISIBLE_DEVICES"] == device
    assert not {"answer-model", "reranker"} & workloads.keys()


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_a_models_folder_that_others_can_change_stops_at_once(
    machine, file, folder, flags
):
    place = folder / "models"
    place.mkdir()
    place.chmod(0o775)
    status, _, err = invoke(file, *flags)
    assert status == 1 and not machine.changes
    assert f"{place} has the mode 0775" in err and "chmod go-w" in err
    assert not (folder / "private").exists()
    place.chmod(0o755)
    assert invoke(file, *flags)[0] == 0


def test_a_damaged_embedding_file_of_the_right_size_is_refused(
    machine, folder, file
):
    installed(file)
    [blob] = (folder / "models/embedding/blobs").iterdir()
    blob.write_bytes(blob.read_bytes()[::-1])
    code, _, error = invoke(file)
    assert code == 1 and "doesn't have the model that" in error


def test_a_missing_embedding_needs_room_on_an_existing_site(folder):
    roles = {
        "answer": {"address": "https://example.org"},
        "scope": {"use": "answer"},
    }
    assert inputs.required_install_bytes(folder, roles, first=False) == (
        inputs.EMBEDDING_BYTES
    )
    (folder / inputs.MODEL_FOLDER).mkdir(parents=True)
    assert not inputs.required_install_bytes(folder, roles, first=False)


def test_a_link_to_the_right_file_is_no_model_file(tmp_path):
    weights = tmp_path / "weights"
    weights.write_bytes(b"data")
    link = tmp_path / "link"
    link.symlink_to(weights)
    expected = sha256(b"data").hexdigest()
    assert models._matches(weights, expected)
    assert not models._matches(link, expected)


def test_an_empty_or_partial_answer_store_still_needs_space(folder):
    roles = {"answer": {"device": "0"}, "scope": {"use": "answer"}}
    store = folder / "models/api"
    full = inputs.required_install_bytes(folder, roles)
    store.mkdir(parents=True)
    assert inputs.required_install_bytes(folder, roles) == full
    raw = preparation.pinned_manifest(model_policy.ANSWER_MODEL).read_bytes()
    name, record = next(preparation._blob_records(raw))
    blob = store / name
    blob.parent.mkdir()
    blob.write_bytes(b"")
    assert inputs.required_install_bytes(folder, roles) == full
    blob.write_bytes(b"x" * record["bytes"])
    assert (
        inputs.required_install_bytes(folder, roles) == full - record["bytes"]
    )


def test_a_site_needs_room_for_an_answer_model_that_it_gets_later(
    machine, folder, file, monkeypatch
):
    installed(file)
    values = yaml.safe_load(file.read_text())
    values["models"] = {
        "answer": {"device": "0"},
        "scope": {"use": "answer"},
        "reranker": {"enabled": False},
    }
    file.write_text(yaml.safe_dump(values))
    machine.objects["runtimeclass", "nvidia"] = {"handler": "nvidia"}
    machine.cards = ["GPU-1"]
    # The download would refuse a file of another size, but only later.
    raw = preparation.pinned_manifest(model_policy.ANSWER_MODEL).read_bytes()
    blob = folder / "models/api" / next(preparation._blob_records(raw))[0]
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"x")
    code, _, error = invoke(file)
    assert code == 1 and f"Delete {blob}" in error
    blob.unlink()
    fetch = unittest.mock.Mock(side_effect=ValueError("the download starts"))
    monkeypatch.setattr(preparation, "fetch", fetch)
    needed = models.missing_bytes(folder, values["models"])
    shutil.disk_usage.return_value.free = needed - 1
    code, _, error = invoke(file)
    assert code == 1 and "Need 1 bytes more for install" in error
    fetch.assert_not_called()
    shutil.disk_usage.return_value.free = needed
    code, _, error = invoke(file)
    assert code == 1 and "the download starts" in error


@pytest.mark.parametrize(
    ("device", "driver", "handlers", "available", "error"),
    [
        ("0", FileNotFoundError(), None, 0, "nvidia-smi"),
        (
            "0",
            subprocess.TimeoutExpired("nvidia-smi", 60),
            None,
            0,
            "nvidia-smi",
        ),
        ("0", 1, None, 0, "nvidia-smi"),
        ("all", 1, None, 0, "nvidia-smi"),
        ("GPU-0a", 0, None, 0, ""),
        ("all", 0, None, 0, ""),
        ("all", 0, [], 0, "handler"),
        ("all", 0, ["nvidia"], 0, "one card, or two different cards"),
        ("", 0, ["nvidia"], 0, "cards"),
        ("", 0, ["nvidia"], 2, "cards"),
        ("", 0, ["nvidia"], 3, ""),
        ("", 0, None, 0, "nothing here chooses a card"),
    ],
)
def test_check_cards(device, driver, handlers, available, error, monkeypatch):
    runtime = "nvidia" if device else "depositarai-nvidia"
    places = [models.Place("reranker", runtime, device, int(not device))]
    if not device:
        places.append(models.Place("answer", runtime, "", 2))
    status = {"allocatable": {"nvidia.com/gpu": str(available)}}
    if handlers is not None:
        status["runtimeHandlers"] = [{"name": name} for name in handlers]

    def get(kind, name):
        assert (kind, name) == ("runtimeclass", runtime)
        if not device and handlers is None:
            return None
        return {"handler": "nvidia"}

    def listed(*args, **options):
        if isinstance(driver, Exception):
            raise driver
        lines = "GPU 0: Example (UUID: GPU-0a)\n"
        if handlers:
            lines += "GPU 1: Example (UUID: GPU-1b)\n"
        return subprocess.CompletedProcess(args, driver, lines)

    monkeypatch.setattr(models, "places", lambda rows: iter(places))
    monkeypatch.setattr(models, "run_captured_command", listed)
    if error:
        with pytest.raises(ValueError, match=error):
            models.check_cards([], get, status)
    else:
        models.check_cards([], get, status)
