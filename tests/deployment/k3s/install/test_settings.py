"""Wrong, old, empty and repeated settings in site.yaml."""

import json
import re

import pytest
import yaml

from depositarai.catalog import embedding
from depositarai.operations.deployment.install import inputs, nightly
from depositarai.operations.deployment.release import settings
from depositarai.operations.deployment.release.retired_settings import RENAMES
from tests.deployment.k3s.chart.render import CHART
from tests.support.handbook import PAGES

from .stand_in_machine import (
    BASE_MANIFEST,
    EXAMPLE,
    OFF,
    R07_MANIFEST,
    installed,
    invoke,
    model_folder,
    pods,
    refused,
    render,
)


@pytest.mark.parametrize(
    ("picture", "rule"),
    [
        (None, "file"),
        (b"<svg/>", "PNG"),
        (b"\x89PNG\r\n\x1a\n", "PNG"),
        (b"\x89PNG\r\n\x1a\n" + bytes(16), "PNG"),
        (
            b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"
            + (256).to_bytes(4)
            + (512).to_bytes(4),
            "square",
        ),
        (bytes(300001), "300"),
    ],
)
def test_a_bad_logo_stops_before_install(machine, file, picture, rule):
    file.write_text(file.read_text().replace("page:", "page:\n  logo: a.png"))
    if picture is not None:
        file.with_name("a.png").write_bytes(picture)
    error = refused(file, machine)
    assert "page.logo" in error and "a.png" in error and rule in error


@pytest.mark.parametrize("name", ["../logo.png", "/logo.png", "link/logo.png"])
def test_a_logo_cannot_leave_the_site(machine, file, name):
    file.with_name("link").symlink_to(file.parent.parent)
    file.write_text(
        file.read_text().replace("page:", f"page:\n  logo: {name}")
    )
    assert "page.logo" in refused(file, machine)


@pytest.mark.parametrize("omit", ["filter", "types", "fields", "all"])
def test_site_defaults_and_normalization(machine, file, folder, omit):
    values = yaml.safe_load(file.read_text())
    site = values["site"]
    for key in ("filter", "types", "fields"):
        if key == omit or omit == "all":
            del site[key]
    site["address"] = "https://CKAN.Example.ORG/"
    values["storage"]["folder"] += "/"
    file.write_text(yaml.safe_dump(values))
    before = file.read_bytes()
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "https://ckan.example.org." in out
    installed(file)
    assert file.read_bytes() == before
    assert (folder / "mark").exists()
    release_values = settings._release_values(
        "site", folder, ["-f", str(folder / "values.json"), "-f", str(file)]
    )
    original = yaml.safe_load(EXAMPLE.read_text())
    assert release_values["site"] == original["site"]
    assert release_values["storage"]["folder"] == str(folder)


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize("contact", ["name: Reader", "email: a@example.org"])
def test_contact_and_resources_fail_before_writes(
    machine, file, folder, flags, contact
):
    text = file.read_text().replace("cpu: 250m", "cpu: 999000m")
    file.write_text(text + f"\noperator: {{{contact}}}\n")
    status, _, err = invoke(file, *flags)
    assert status == 1
    assert "operator.name" in err and "operator.email" in err
    assert err.count("requests.web.cpu") == 1
    assert not machine.changes and not machine.asked
    assert not machine.copy.called and not list(folder.iterdir())


def test_wrong_settings_stop_first(machine, folder, file):
    file.write_text(
        file.read_text().replace("monitoringKeepsLogs:", "monitorring:")
    )
    assert "Unknown setting" in refused(file, machine)
    assert not list(folder.iterdir())


def test_copied_defaults_stop_before_install_changes_anything(machine, file):
    file.write_bytes((CHART / "values.yaml").read_bytes())
    error = refused(file, machine)
    for path in (
        "onlyIndex",
        "prepared",
        "identity.uid",
        "identity.manifest",
        "inputs.entryTLS",
        "inputs.queryCredentials",
        "placement.nodeName",
        "refresh.slot",
        "storage.bundle",
        "agents.services",
        "inputChecksums",
        "sourceRevision",
    ):
        assert f"{path}: " in error
    assert "Delete it from your settings" in error
    assert "inputs.catalogDownload" not in error
    assert not machine.asked
    assert all(words[0] == "helm" for words in machine.programs)


def test_old_names_and_empty_values_stop_together(machine, file):
    with file.open("a") as settings_file:
        settings_file.write(
            "cutover: {refreshSlot: null, office: {settings: private}}\n"
            "inputs: {catalogTLS: '', catalogDownload: cache}\n"
            "images: {web: private, frontMachineListener: pin}\n"
            "onlyIndex: false\n"
        )
    error = refused(file, machine)
    for path in (
        "refresh.slot",
        "entry.proxy.settings",
        "inputs.catalogTLS",
        "images.web",
        "onlyIndex",
    ):
        assert f"{path}: " in error
    assert "private" not in error
    assert "frontMachineListener" not in error
    assert "catalogDownload" not in error


def test_blank_tables_cannot_remove_generated_values(machine, file):
    text = file.read_text().replace(OFF, "refresh: ''")
    file.write_text(text + "inputs:\nidentity: null\n")
    error = refused(file, machine)
    for path in ("inputs", "identity", "refresh"):
        assert f"{path}: expected settings below this line" in error


def choose_model(file, digest):
    with file.open("a") as settings_file:
        settings_file.write(f"identity: {{embeddingManifest: {digest}}}\n")


def test_every_part_of_a_site_with_r07_uses_it(
    machine, folder, refresh_config, tmp_path
):
    file, r07 = refresh_config, embedding.R07_MODEL_DIGEST
    choose_model(file, r07)
    with file.open("a") as settings_file:
        settings_file.write("inputs: {catalogDownload: cache}\n")
    model_folder(folder / "models/embedding", b"r07")
    assert invoke(file, "--check")[0] == 0
    installed(file)
    inputs.import_embedding.assert_not_called()
    assert machine.copy.call_args.args[2] == r07
    [_, _, _, builder, _] = machine.fill.call_args.args
    refresh = json.loads((folder / nightly.SETTINGS).read_text())["embedding"]
    for model in (builder, refresh):
        assert model[embedding.CATALOG_MANIFEST] == r07
    [api, *_] = pods(render(tmp_path, machine.values, file))[
        "conversation-api"
    ]["containers"]
    env = {row["name"]: row.get("value") for row in api["env"]}
    assert env[embedding.API_MANIFEST] == r07


C1 = "009082b0cb5ee99f639fe3a2d8fe3debc678bef976e8e51b6d4be2b1d973b94b"


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize(
    "digest", ["a" * 64, C1, embedding.R07_WEIGHTS_DIGEST]
)
def test_only_a_model_that_the_search_accepts(machine, file, digest, flags):
    choose_model(file, digest)
    code, _, err = invoke(file, *flags)
    assert code == 1 and not machine.changes
    for part in (
        "identity.embeddingManifest must be",
        embedding.MODEL_DIGEST,
        embedding.R07_MODEL_DIGEST,
        "update-the-site.md#make-the-catalog-anew",
    ):
        assert part in err


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize(
    ("digest", "weights"),
    [
        (R07_MANIFEST, None),
        (R07_MANIFEST, b"base"),
        (BASE_MANIFEST, b"r07"),
    ],
)
def test_the_model_folder_has_the_model_of_the_settings(
    machine, folder, file, digest, weights, flags
):
    choose_model(file, digest)
    model = folder / "models/embedding"
    if weights:
        model_folder(model, weights)
    code, _, err = invoke(file, *flags)
    assert code == 1 and not machine.changes
    assert f"{model} doesn't have the model" in err
    assert "deploy/models/README.md#embedding-model" in err
    assert not (folder / "private").exists()
    inputs.import_embedding.assert_not_called()


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize("lost", ["blobs/*", "manifests-v2/*/*/*/*"])
def test_a_half_model_folder_is_refused(machine, folder, file, lost, flags):
    model = folder / "models/embedding"
    model_folder(model)
    [name] = model.glob(lost)
    name.unlink()
    code, _, error = invoke(file, *flags)
    assert code == 1 and not machine.changes
    assert f"{model} doesn't have the model" in error
    assert f"Missing or wrong: {name.relative_to(model)}" in error


@pytest.mark.parametrize("blank", ["", "''"])
def test_a_release_gets_the_default_model_for_a_blank_one(
    machine, folder, file, blank
):
    choose_model(file, blank)
    installed(file)
    *_, release = (w for w in machine.programs if "--only-given" in w)
    values = settings._release_values("site", folder, release[-4:])
    assert values["identity"]["embeddingManifest"] == embedding.MODEL_DIGEST


def test_blank_settings_change_nothing(machine, refresh_config, monkeypatch):
    file = refresh_config
    # The use of a real disk can change between the two checks.
    monkeypatch.setenv("K3S_IMAGE_STORE", str(file.with_name("k3s")))
    _, expected, _ = invoke(file, "--check")
    values = yaml.safe_load(file.read_text())
    values["refresh"] |= dict.fromkeys(("files", "start", "withdrawals"))
    values["storage"]["sessions"] = None
    values["models"]["answer"]["device"] = None
    values["site"]["country"] = values["page"]["map"] = None
    values |= {
        "agents": {"folder": None},
        "identity": {"embeddingManifest": None},
        "inputs": {"catalogDownload": None, "foundFacts": None},
        "operator": None,
    }
    file.write_text(yaml.safe_dump(values))
    assert invoke(file, "--check") == (0, expected, "")
    installed(file)
    assert machine.timers


OWN = {"address": "", "api": "ollama"}
ON = {"enabled": True}


@pytest.mark.parametrize(
    ("answer", "scope", "refresh", "right"),
    [
        (OWN, {"use": "answer"}, ON, True),
        (OWN, {"address": "http://models.library.svc"}, ON, True),
        (OWN, {"use": "answer"}, {"enabled": False}, False),
        ({**OWN, "device": "cpu"}, {"use": "answer"}, ON, False),
        (
            {**OWN, "address": "http://models.library.svc"},
            {"use": "answer"},
            ON,
            False,
        ),
        (None, {}, ON, False),
    ],
)
def test_the_search_for_missing_entries_needs_the_night_and_a_card(
    machine, file, answer, scope, refresh, right
):
    values = yaml.safe_load(file.read_text())
    models = {"answer": answer, "scope": scope, "reranker": {"enabled": False}}
    inputs = {"foundFacts": "cache"}
    changes = {"models": models, "refresh": refresh, "inputs": inputs}
    file.write_text(yaml.safe_dump({**values, **changes}))
    code, _, err = invoke(file, "--check")
    assert (code == 0) == right, err
    assert ("For inputs.foundFacts" in err) != right


def test_the_rollback_settings_turn_off_both_nightly_jobs(
    machine, refresh_config
):
    file = refresh_config
    values = yaml.safe_load(file.read_text())
    values["models"] = {
        "answer": {"device": "0"},
        "scope": {"use": "answer"},
        "reranker": {"enabled": False},
    }
    values["inputs"] = {"foundFacts": "cache", "catalogDownload": "cache"}
    file.write_text(yaml.safe_dump(values))
    assert invoke(file, "--check")[0] == 0
    page = (PAGES / "update-the-site.md").read_text()
    step = page.split("## Go back to the version before")[1].split("5. ")[0]
    changes = re.findall(r"`(\w+: \{[^}]+\})`", step)
    for part, options in yaml.safe_load("\n".join(changes)).items():
        values[part].update(options)
    file.write_text(yaml.safe_dump(values))
    code, _, err = invoke(file, "--check")
    assert code == 0, err
    assert values["refresh"]["enabled"] is False
    assert values["inputs"]["catalogDownload"] == "cache"


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize("name", ["catalogDownload", "foundFacts"])
def test_the_files_of_the_night_need_the_claim_of_the_refresh(
    machine, file, name, flags
):
    with file.open("a") as settings_file:
        settings_file.write(f"inputs: {{{name}: anything}}\n")
    code, _, err = invoke(file, *flags)
    assert code == 1
    assert f"inputs.{name} must be cache or empty" in err
    assert not machine.changes and not machine.releases


def test_install_reads_old_settings_without_editing_the_file(machine, file):
    original = file.read_text().replace("monitoringKeepsLogs:", "monitoring:")
    file.write_text(original + "cutover: {enabled: true}\n")
    lines = installed(file).splitlines()
    assert (
        lines.count("monitoring: use monitoringKeepsLogs by 2027-03-31.") == 1
    )
    assert lines.count("cutover.enabled: remove by 2027-03-31.") == 1
    assert file.read_text() == original + "cutover: {enabled: true}\n"
    assert machine.releases[-1][1]["placement"]["nodeName"]


def test_settings_without_a_folder_are_refused(machine, file):
    text = file.read_text().replace("  folder:", "  index:")
    file.write_text(text)
    assert machine.releases == []
    status, _, err = invoke(file)
    assert status == 1 and "storage" in err


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_old_setting_names_are_checked_before_writes(machine, file, flags):
    values = yaml.safe_load(file.read_text())
    values["site"]["title"] = values["page"].pop("title")
    values["monitoring"] = values.pop("monitoringKeepsLogs")
    values["storage"]["quota"] = "512Mi"
    values["entryPolicy"] = {
        "session_limit": 7,
        "quota_individual_window_seconds": 7200,
        "tightened_quotas": {"session_limit": 4},
    }
    legacy = yaml.safe_dump(values)
    file.write_text(legacy)
    code, out, err = invoke(file, *flags)
    assert code == 0, err
    lines = (out + err).splitlines()
    for old in (
        "site.title",
        "monitoring",
        "storage.quota",
        "entryPolicy.session_limit",
        "entryPolicy.quota_individual_window_seconds",
        "entryPolicy.tightened_quotas.session_limit",
    ):
        assert lines.count(f"{old}: use {RENAMES[old]} by 2027-03-31.") == 1
    assert file.read_text() == legacy
    if flags:
        assert not machine.changes and not machine.asked
        assert out.startswith("The page has the title Open Data Search.")


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_old_name_errors_use_the_current_setting(machine, file, flags):
    legacy = file.read_text().replace(
        "monitoringKeepsLogs: false", "monitoring: [invalid]"
    )
    file.write_text(legacy)
    code, _, err = invoke(file, *flags)
    assert code == 1 and "monitoringKeepsLogs" in err
    assert not machine.changes and not machine.asked
    assert file.read_text() == legacy


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize(
    ("extra", "key"),
    [
        ("yes: one\ntrue: two\n", "true"),
        ("0x10: one\n'16': two\n", "16"),
        ("'refresh': {enabled: true}\n", "refresh"),
        ("---\nrefresh: {enabled: true}\n", "refresh"),
        ("---\n", "document"),
    ],
)
def test_site_requires_one_definition(machine, file, flags, extra, key):
    before = file.read_text()
    file.write_text(before + extra)
    code, _, err = invoke(file, *flags)
    assert code == 1
    assert file.name in err and key in err
    line = len(before.splitlines()) + len(extra.splitlines())
    assert f"line {line}" in err
    assert not machine.programs and not machine.changes


def test_site_keeps_aliases_and_merge_overrides(machine, file):
    original = file.read_text().replace(
        "publicEntry: {enabled: false}",
        "publicEntry: &off {enabled: false}",
    )
    file.write_text(
        original.replace(OFF, "refresh: {<<: *off, enabled: true}")
    )
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "updated every day at 19:30 UTC" in out and "every hour" in out


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize(
    ("old", "new", "field"),
    [
        ("model-key", "MARKER_MARKER", "models.answer.keySecret"),
        (
            "models.example/v1",
            "models.example/?token=MARKER_MARKER",
            "models.answer.address",
        ),
        ("model-key", "[MARKER_MARKER", "YAML"),
        ("monitoringKeepsLogs", "MARKER_MARKER", "setting"),
        ("model-key", "MARKER_MARKER\n    other: value", "keySecret"),
        ("model-key", "MARKER_MARKER\n    api: openai", "api"),
    ],
)
def test_settings_do_not_print_secrets(machine, file, flags, old, new, field):
    file.write_text(file.read_text().replace(old, new))
    status, out, err = invoke(file, *flags)
    assert status == 1 and not machine.changes
    assert "MARKER_MARKER" not in out + err
    assert field in err
    if field == "models.answer.keySecret":
        assert "Kubernetes Secret" in err and "key entry" in err


def test_a_pasted_key_that_looks_like_a_name_stays_private(machine, file):
    marker = "invented-marker-79"
    file.write_text(file.read_text().replace("model-key", marker))
    status, out, err = invoke(file)
    assert status == 1 and not machine.changes
    assert marker not in out + err
    assert "keySecret" in err


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize(
    ("setting", "field", "choice"),
    [
        ("refresh:", "refresh", "true or false"),
        ("refresh:\n  enabled:", "refresh.enabled", "true or false"),
        ("refresh: {enabled: null}", "refresh.enabled", "true or false"),
        ("models:\n  answer: # unfinished", "models.answer", "null"),
        ("models: {<<: {answer: }}", "models.answer", "null"),
        ("models: {<<: {answer: &a }, answer: *a}", "models.answer", "null"),
        (
            "refresh: {files: {per_night: 1}}",
            "refresh.enabled",
            "true or false",
        ),
        ("models: {answer: }", "models.answer", "null"),
    ],
)
def test_blank_settings_require_a_choice(
    machine, file, flags, setting, field, choice
):
    values = yaml.safe_load(file.read_text())
    del values["refresh"], values["models"]
    file.write_text(yaml.safe_dump(values) + setting + "\n")
    code, _, err = invoke(file, *flags)
    assert code == 1 and not machine.changes
    assert field in err and choice in err
    assert "the commands set this" not in err


@pytest.mark.parametrize("answer", ["null", "~", "NULL"])
def test_explicit_null_still_disables_the_model(machine, file, answer):
    values = yaml.safe_load(file.read_text())
    del values["models"]
    file.write_text(yaml.safe_dump(values) + f"models: {{answer: {answer}}}")
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "without a language model" in out
