"""The preview shows what an installation would do, and changes nothing."""

import json
import os
import platform
import shutil
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from depositarai import model_policy
from depositarai.catalog import embedding
from depositarai.operations.deployment import storage
from depositarai.operations.deployment.install import inputs, models, run
from depositarai.operations.deployment.release.retired_settings import RENAMES
from depositarai.operations.models import preparation
from tests.deployment.k3s.chart.render import (
    CHART,
    KUBERNETES_VERSION,
)

from .stand_in_machine import (
    EXAMPLE,
    installed,
    invoke,
    model_folder,
    visitor_settings,
)


def test_preview_shows_the_names_that_visitors_read(machine, file):
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "title Open Data Search." in out
    assert "Open Data (開放資料) at https://ckan.example.org." in out
    assert "names nobody as the operator" in out

    values = yaml.safe_load(file.read_text())
    values["site"]["name"] = {"zh": "Library", "en": "Library"}
    values["operator"] = {"name": "Example Library", "email": "a@example.org"}
    file.write_text(yaml.safe_dump(values))
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "searches Library at" in out
    assert "names Example Library, a@example.org." in out


@pytest.mark.parametrize("on", [False, True])
def test_preview_says_that_a_private_site_still_names_addresses(
    machine, file, on
):
    values = yaml.safe_load(file.read_text())
    values["entryPolicy"] = {"observability_access": on}
    file.write_text(yaml.safe_dump(values))
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert ("the logs contain IP addresses" in out) == on


def test_preview_names_both_disks(machine, file, folder, monkeypatch):
    values = yaml.safe_load(file.read_text())
    values["models"] = {
        "answer": {"device": "0"},
        "scope": {"use": "answer"},
        "reranker": {"device": "1"},
    }
    file.write_text(yaml.safe_dump(values))
    store = folder.parent / "k3s"
    monkeypatch.setenv("K3S_IMAGE_STORE", str(store))
    _, out, _ = invoke(file, "--check")
    assert f"74 GB free for {folder}." in out
    assert f"12 GB for {store}." in out
    assert "This folder can't be measured here. Install Kubernetes" in out
    assert "same disk" not in out

    # The missing models come to this disk before the images.
    missing = models.missing_bytes(folder, values["models"])
    store.mkdir()
    _, out, _ = invoke(file, "--check")
    assert "The images come to the same disk." in out
    (folder / "models").mkdir(mode=0o700)
    model_folder(folder / "models/embedding")
    invoke(file, "--check")
    measured = [w[-2] for w in machine.programs if "preview" in w]
    assert measured == [
        "--beside=0",
        f"--beside={missing + inputs.EMBEDDING_BYTES}",
        f"--beside={missing}",
    ]


def test_the_preview_counts_the_embedding_with_at_least_its_pinned_size():
    size = inputs.EMBEDDING_BYTES
    name, tag = embedding.MODEL.split(":")
    pins = CHART.parents[1] / f"models/ollama/{name}/{tag}.json"
    pinned = json.loads(pins.read_text())
    parts = [pinned["config"], *pinned["layers"]]
    assert 0.7 * size < sum(part["size"] for part in parts) < size


@pytest.mark.parametrize("operator", [None, {"name": None, "email": None}])
def test_preview_works_without_an_operator(machine, file, operator):
    values = yaml.safe_load(file.read_text())
    values["operator"] = operator
    file.write_text(yaml.safe_dump(values))
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    assert '"Data and privacy" names nobody as the operator.' in out


def test_preview_asks_for_the_folder_that_is_missing(
    machine, file, folder, monkeypatch
):
    folder.rmdir()
    monkeypatch.setattr(shutil, "disk_usage", Mock(side_effect=OSError))
    _, out, _ = invoke(file, "--check")
    assert f"60 GB free for {folder}.\nThis folder can't be measured" in out


@pytest.mark.parametrize("own_disk", [False, True])
def test_install_finds_the_disk_of_images_that_only_root_may_enter(
    machine, file, folder, monkeypatch, own_disk
):
    agent = folder.parent / "k3s/agent"
    images = agent / "containerd"
    images.mkdir(parents=True)
    monkeypatch.setenv("K3S_IMAGE_STORE", str(images))
    original = Path.stat

    def stat(path, **options):
        # CI runs the tests as root, whom no folder refuses.
        if path == images:
            raise PermissionError(13, "Permission denied", str(path))
        return original(path, **options)

    monkeypatch.setattr(Path, "stat", stat)
    mounts = folder.parent / "mountinfo"
    disk = images if own_disk else "/"
    mounts.write_text(f"1 1 8:1 / {disk} rw - ext4 disk rw\n")
    monkeypatch.setattr(storage, "MOUNTS", mounts)
    # With a disk of its own, the folder above says nothing about it.
    measured = str(images if own_disk else agent)
    _, out, _ = invoke(file, "--check")
    assert f"12 GB for {measured}." in out
    assert ("The images come to the same disk." in out) != own_disk
    installed(file)
    assert machine.image_disks == {
        "model check": measured,
        "release": measured,
    }


@pytest.mark.parametrize("flags", [("--check",), ()])
@pytest.mark.parametrize("closed", ["..", ".", "models/reranker"])
def test_the_first_closed_folder_is_named(
    machine, file, folder, monkeypatch, flags, closed
):
    if "reranker" in closed:
        values = yaml.safe_load(file.read_text())
        values["models"]["reranker"] = {"enabled": True}
        file.write_text(yaml.safe_dump(values))
    model_folder(folder / "models/embedding")
    (folder / "models/reranker").mkdir()
    closed = (folder / closed).resolve()
    real = os.access

    def access(path, mode, **options):
        # CI runs the tests as root, whom no folder refuses.
        inside = Path(path).is_relative_to(closed)
        return not inside and real(path, mode, **options)

    monkeypatch.setattr(os, "access", access)
    status, _, err = invoke(file, *flags)
    assert status == 1 and not machine.changes
    assert f"Your account can't open {closed}. It needs the right to" in err


@pytest.mark.parametrize("flags", [("--check",), ()])
def test_a_folder_that_nothing_uses_may_be_closed(
    machine, file, folder, monkeypatch, flags
):
    model_folder(folder / "models/embedding")
    unused = [folder / "models/api", folder / "models/reranker"]
    for path in unused:
        path.mkdir()
    real = os.access

    def access(path, mode, **options):
        if path == folder.parent and mode & os.R_OK:
            return not flags
        return path not in unused and real(path, mode, **options)

    monkeypatch.setattr(os, "access", access)
    assert invoke(file, *flags)[::2] == (0, "")


def test_preview_names_the_inaccessible_site_folder(
    machine, refresh_config, monkeypatch
):
    values = yaml.safe_load(refresh_config.read_text())
    values["models"] = {
        "answer": {"device": "0"},
        "scope": {"use": "answer"},
        "reranker": {"device": "1"},
    }
    del values["requests"]
    refresh_config.write_text(yaml.safe_dump(values))
    folder = Path(values["storage"]["folder"])
    original = Path.stat

    def stat(path, **options):
        if path == folder / "models/api" / preparation.manifest_path(
            model_policy.ANSWER_MODEL
        ):
            raise PermissionError(13, "Permission denied", str(path))
        return original(path, **options)

    monkeypatch.setattr(Path, "stat", stat)
    code, _, err = invoke(refresh_config, "--check")
    assert code == 1
    assert f"Cannot open the site folder {folder}" in err
    assert "Errno" not in err


def test_preview_includes_default_requests_for_local_models(
    machine, refresh_config
):
    values = yaml.safe_load(refresh_config.read_text())
    values["models"] = {
        "answer": {"device": "0"},
        "scope": {"use": "answer"},
        "reranker": {"device": "1"},
    }
    del values["requests"]
    refresh_config.write_text(yaml.safe_dump(values))
    code, out, err = invoke(refresh_config, "--check")
    assert (code, err) == (0, "")
    assert "7000 mCPU, 56064 MiB" in out
    assert "74 GB free" in out
    assert "the reranker on card 1" in out
    assert "9100 mCPU, 58624 MiB" in out


def test_preview_counts_only_the_pods_that_run(machine, refresh_config):
    values = yaml.safe_load(refresh_config.read_text())
    values["refresh"]["files"] = {"per_night": 0}
    values["requests"]["web"]["memory"] = "512Mi"
    refresh_config.write_text(yaml.safe_dump(values))
    code, out, err = invoke(refresh_config, "--check")
    assert (code, err) == (0, "")
    assert "1850 mCPU, 5760 MiB" in out
    assert "2350 mCPU, 6784 MiB" in out
    assert "60.00 GB free" in out
    assert "This machine has" in out


def test_preview_shows_each_window_and_emergency_limits(machine, file):
    values = visitor_settings(file, "Turn on the entry")
    values["entryPolicy"].update(
        quota_per_guest=30,
        quota_guest_window_seconds=1800,
        session_window_seconds=7200,
    )
    file.write_text(yaml.safe_dump(values))
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "30 / 1800 s" in out and "60 / 3600 s" in out
    assert "1000 / 7200 s" in out and "200 / 7200 s" in out


@pytest.mark.parametrize("directory", [False, True])
def test_check_renders_both_manifests_without_touching_the_site(
    machine, file, directory
):
    before = file.read_bytes()
    status, out, err = invoke(file.parent if directory else file, "--check")
    assert (status, err) == (0, "")
    assert "Only this machine can open it" in out
    assert "Example Ltd." in out
    assert "Each question goes in full to Example Ltd." in out.splitlines()
    assert "no AI summary" in out and "Without the reranker" in out
    assert "Nothing updates the catalog" in out
    assert "5504 MiB" in out and "60 GB" in out
    assert "12 GB" in out and "80%" in out
    assert "search steps" not in out and "Lists:" not in out
    assert "On this machine: the embedding model on the CPU." in out
    assert "monitoring keeps no logs" in out
    assert "model-key" not in out and "models.example" not in out
    assert file.read_bytes() == before
    assert not machine.asked and not machine.changes
    assert not machine.copy.called
    assert all(
        "template" in words or "preview" in words for words in machine.programs
    )
    renders = [words for words in machine.programs if str(CHART) in words]
    assert len(renders) == 2
    for words in renders:
        assert words[words.index("--kube-version") + 1] == KUBERNETES_VERSION


def test_check_the_shipped_site(machine):
    status, out, err = invoke(EXAMPLE, "--check")
    assert (status, err) == (0, "")
    assert "Open Data (開放資料) at https://ckan.example.org." in out
    assert "Example Ltd." in out and "asks for data" in out
    assert "Example Ltd.." not in out
    assert "updated every day at 19:30 UTC" in out and "every hour" in out
    assert "monitoring keeps no logs" in out


@pytest.mark.parametrize("zone", ["Asia/Taipei", "UTC"])
def test_check_says_when_the_night_is_on_this_machine(
    machine, refresh_config, monkeypatch, zone
):
    monkeypatch.setenv("TZ", zone)
    time.tzset()
    try:
        out = invoke(refresh_config, "--check")[1]
    finally:
        monkeypatch.undo()
        time.tzset()
    here = {"Asia/Taipei": "03:30", "UTC": "19:30"}[zone]
    assert f"every day at 19:30 UTC, which is {here} on this machine." in out


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_a_new_site_must_name_its_catalog(machine, file, folder, flags):
    values = yaml.safe_load(file.read_text())
    site = values.pop("site")
    file.write_text(yaml.safe_dump(values))
    status, _, err = invoke(file, *flags)
    assert status == 1 and "site is missing. Write the address" in err
    assert not machine.changes and not list(folder.iterdir())
    values["site"] = site | {"fields": {"notes": ["a", "extras[0].notes"]}}
    file.write_text(yaml.safe_dump(values))
    status, _, err = invoke(file, *flags)
    assert status == 1 and "site.fields.notes: leave out numbers" in err
    assert not machine.changes and not list(folder.iterdir())


def test_a_site_that_searches_depositar_goes_on(machine, file, folder):
    (folder / "mark").write_text("new")
    values = yaml.safe_load(file.read_text())
    del values["site"]
    file.write_text(yaml.safe_dump(values))
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    assert "searches depositar at https://data.depositar.io." in out


@pytest.mark.parametrize("shared", [True, False])
def test_check_who_receives_the_question(machine, file, shared):
    values = yaml.safe_load(file.read_text())
    values["monitoringKeepsLogs"] = True
    values["models"] = {
        "scope": {"use": "answer"} if shared else values["models"]["answer"]
    }
    file.write_text(yaml.safe_dump(values))
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    assert "Each question goes in full to your answer model." in out
    assert ("Example Ltd." in out) is not shared
    check = (
        "checks whether it asks for data" if shared else "checks the subject"
    )
    assert check in out and "Without the reranker" not in out
    place = "the answer model on 2 cards that Kubernetes chooses"
    assert place in out and "reranker on a card that Kubernetes" in out
    assert "monitoring keeps logs" in out
    assert "The AI summary comes from your answer model." in out


def test_check_names_the_question_model(machine, file):
    values = yaml.safe_load(file.read_text())
    values["models"]["question"] = {
        "api": "openai",
        "address": "http://reader.models.svc/v1",
        "model": "reader",
        "provider": "own",
        "effort": "none",
    }
    file.write_text(yaml.safe_dump(values))
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    # The answer model still judges each message.
    assert "Each question goes in full to Example Ltd." in out
    assert "Your question model plans a first search, but no follow-up." in out


def test_check_uses_the_final_web_and_api_settings(machine, file, monkeypatch):
    render_phase = run._render
    rendered = {
        "WEB_ANSWER_PROVIDER": "Rendered service",
        "SEARCH_API_SCOPE_USE": "",
    }

    def changed(values, made):
        rows = render_phase(values, made)
        for row in rows:
            if row["kind"] == "Deployment":
                [container] = row["spec"]["template"]["spec"]["containers"]
                for entry in container["env"]:
                    if entry["name"] in rendered:
                        entry["value"] = rendered[entry["name"]]
        return rows

    monkeypatch.setattr(run, "_render", changed)
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    assert "Rendered service" in out and "Example Ltd." in out


def test_only_an_installation_needs_the_processor_of_the_images(
    machine, file, monkeypatch
):
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    status, _, err = invoke(file)
    assert status == 1 and not machine.programs and not machine.changes
    assert "this machine is arm64, and the site needs x86_64." in err
    status, _, err = invoke(file, "--check")
    assert (status, err) == (0, "")


def test_check_needs_helm_even_without_a_cluster(machine, file, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    status, _, err = invoke(file, "--check")
    assert status == 1 and "helm isn't on your PATH" in err
    assert not machine.programs


def test_check_names_every_replacement_in_the_previous_release(machine, file):
    # Include release-owned keys. The check must name their replacements
    # before it refuses them in an install file.
    values = yaml.safe_load(file.read_text())
    values["site"]["title"] = values["page"].pop("title")
    values["monitoring"] = values.pop("monitoringKeepsLogs")
    for old, new in RENAMES.items():
        target = values
        *parts, key = old.split(".")
        for part in parts:
            target = target.setdefault(part, {})
        target.setdefault(key, True if new is None else "")
    file.write_text(yaml.safe_dump(values))
    code, _, err = invoke(file, "--check")
    assert code == 1 and "Delete it from your settings" in err
    for old, new in RENAMES.items():
        action = f"use {new}" if new else "remove"
        assert err.splitlines().count(f"{old}: {action} by 2027-03-31.") == 1
    assert not machine.changes and not machine.asked
