"""The files and options of a release are checked, and merged as Helm does."""

import shutil

import pytest

from depositarai.operations.deployment.release import (
    commands as release_commands,
)
from depositarai.operations.deployment.release import settings


@pytest.mark.skipif(not shutil.which("helm"), reason="needs Helm")
def test_the_values_of_a_chart_can_come_first(tmp_path):
    chart, given = tmp_path / "chart", tmp_path / "given.yaml"
    chart.mkdir()
    (chart / "values.yaml").write_text("size: 1\ncolour: red\n")
    schema = '{"properties": {"size": {"type": "integer"}}}'
    (chart / "values.schema.json").write_text(schema)
    files = sorted(chart.iterdir())
    given.write_text("size: 2\n")
    merged = settings.merged_values("site", ("-f", given), *files)
    assert merged == {"size": 2, "colour": "red"}
    given.write_text("size: large\n")
    with pytest.raises(ValueError, match="helm template failed"):
        settings.merged_values("site", ("-f", given), *files)


@pytest.mark.skipif(not shutil.which("helm"), reason="needs Helm")
def test_helm_merges_the_options(tmp_path):
    installed = tmp_path / "installed.json"
    installed.write_text(
        '{"entryPolicy": {"quota_global": 1400, "session_per_guest": 60}}'
    )
    (tmp_path / "images.json").write_text("{}")
    options = ("-f", installed, "--set", "entryPolicy.quota_global=900")
    assert settings.merged_values("site", options) == {
        "entryPolicy": {"quota_global": 900, "session_per_guest": 60}
    }
    # Without a machine in front, the site keeps the names that it has.
    settings.main("site", tmp_path, *options)
    assert (tmp_path / "settings.json").read_text() == "{}"
    assert not (tmp_path / "objects.json").exists()


def test_release_refuses_unknown_names_before_merging(tmp_path, capsys):
    given = tmp_path / "site.yaml"
    given.write_text("moddels: {}\npage: {tittle: Wrong}\n")
    with pytest.raises(ValueError):
        settings.main("--check-site", "site", "-f", str(given))
    err = capsys.readouterr().err
    assert "Unknown setting" in err and "page: Unknown setting" in err
    assert "moddels (site.yaml: line 1)" in err
    assert "tittle (site.yaml: line 2)" in err
    assert "Wrong" not in err


def test_each_wrong_key_of_the_catalog_has_its_line(tmp_path):
    given = tmp_path / "site.yaml"
    given.write_text(
        "page: {title: Search}\n"
        "site:\n"
        "  name: {zh: 開放資料}\n"
        "  fields:\n"
        "    title: MARKER..MARKER\n"
        "    tags: MARKER\n"
        "  adress: MARKER\n"
    )
    with pytest.raises(ValueError) as caught:
        settings.main("--check-site", "site", "-f", str(given))
    lines = str(caught.value).splitlines()
    assert [line.partition(". ")[0][:49] for line in lines] == [
        "site (site.yaml: line 7): unknown key 'adress'",
        "site.address is missing: expected https, a host n",
        "site.name (site.yaml: line 3): expected zh and en",
        "site.fields (site.yaml: line 6): unknown field 't",
        "site.fields.title (site.yaml: line 5): expected o",
    ]
    assert "MARKER" not in str(caught.value)


def test_a_wrong_value_has_its_path_and_line(tmp_path, capsys):
    given = tmp_path / "site.yaml"
    given.write_text(
        "models:\n"
        "  answer: {keySecret: a}\n"
        "limits:\n"
        "  reranker: {memory: MARKER}\n"
        "refresh: {enabled: true, title: 1}\n"
        "page:\n"
        "  examples: MARKER\n"
        "  title: 5\n"
    )
    with pytest.raises(ValueError):
        settings.main("--check-site", "site", "-f", str(given))
    err = capsys.readouterr().err
    assert "page.title: invalid setting (site.yaml: line 8)." in err
    assert "limits.reranker.memory: invalid setting (site.yaml: line 4)" in err
    assert "refresh: Unknown setting title (site.yaml: line 5)" in err
    assert "MARKER" not in err


@pytest.mark.parametrize(
    ("setting", "path", "advice"),
    [
        ("storage: {index: 32GB}", "storage.index", "whole Mi or Gi"),
        ("storage: {sessions: lots}", "storage.sessions", "whole Mi or Gi"),
        ("storage: {visitorCounters: 5}", "storage.visitorC", "whole Mi or"),
        ("requests: {web: {memory: 1G}}", "requests.web.mem", "whole Mi or"),
        ("requests: {web: {cpu: 1}}", "requests.web.cpu", 'such as "1"'),
    ],
)
def test_an_amount_says_which_form_it_needs(
    tmp_path, capsys, setting, path, advice
):
    given = tmp_path / "site.yaml"
    given.write_text(setting)
    with pytest.raises(ValueError):
        settings.main("--check-site", "site", "-f", str(given))
    err = capsys.readouterr().err
    assert path in err and "(site.yaml: line 1)" in err and advice in err


@pytest.mark.parametrize("name", ["~", "~/site", "~me/site"])
def test_a_folder_needs_its_full_path_in_place_of_a_tilde(tmp_path, name):
    given = tmp_path / "site.yaml"
    given.write_text(f"storage: {{folder: {name!r}}}")
    with pytest.raises(ValueError, match="storage.folder: write the full"):
        settings.site_overrides("site", ["-f", given], install=True)


def test_a_field_name_with_a_space_gets_the_reason(tmp_path):
    given = tmp_path / "site.yaml"
    given.write_text(
        "site:\n"
        "  address: https://ckan.example.org\n"
        "  name: {zh: 開放資料, en: Open Data}\n"
        "  fields: {keywords: extras.Data subject}\n"
    )
    with pytest.raises(ValueError) as caught:
        settings.main("--check-site", "site", "-f", str(given))
    assert str(caught.value).startswith(
        "site.fields.keywords (site.yaml: line 4): expected one to five "
        "names without spaces"
    )


def test_a_missing_program_is_named_and_not_called_a_wrong_setting(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setenv("PATH", str(tmp_path))
    given = tmp_path / "site.yaml"
    given.write_text("page: {title: Search}")
    with pytest.raises(ValueError) as caught:
        settings.main("--check-site", "site", "-f", str(given))
    assert str(caught.value) == (
        'helm isn\'t on your PATH. Follow "Set the names" in '
        "docs/guide/operations/install.md. If make release made your site, "
        'follow "Names in the commands" in docs/guide/operations.md.'
    )
    assert not capsys.readouterr().err


def test_release_cannot_override_the_selector(tmp_path):
    given = tmp_path / "site.yaml"
    given.write_text("nameOverride: depositarai-shadow")
    with pytest.raises(
        ValueError, match="nameOverride: the commands set this"
    ):
        settings.site_overrides("site", ["-f", given], install=False)


def test_release_checks_only_the_site_before_merging(tmp_path):
    given = tmp_path / "site.yaml"
    options = ("--check-site", "site", "-f", str(given))
    # A site without a listener can supply its own names.
    given.write_text(
        "prepared: true\n"
        "cutover: {nodeName: fixture, office: {tls: own}}\n"
        "inputs: {entryTLS: own, gatewaySettings: own, catalogDownload: c}\n"
        "images: {frontMachineListener: pin}\n"
    )
    settings.main(*options)
    with given.open("a") as file:
        file.write(
            "entry: {proxy: {precheck: true}}\n"
            "sourceRevision: null\n"
            "refresh: {enabled: false, slot: ''}\n"
            "inputChecksums: {public-edge: hash}\n"
        )
    with pytest.raises(ValueError) as error:
        settings.main(*options, "--set", "images.web=pin")
    for path in (
        "images.web",
        "inputs.gatewaySettings",
        "sourceRevision",
        "refresh.slot",
        "inputChecksums.public-edge",
    ):
        assert f"{path}: " in str(error.value)
    assert "pin" not in str(error.value)
    assert "entryTLS" not in str(error.value)


@pytest.mark.parametrize("flag", ["-f", "--values", "--values="])
def test_release_checks_each_file_before_helm(tmp_path, monkeypatch, flag):
    given = tmp_path / "site.yaml"
    given.write_text('models: {answer: {api: openai, "api": ollama}}\n')
    options = (
        [flag, str(given)] if flag != "--values=" else [flag + str(given)]
    )
    monkeypatch.setattr(
        release_commands, "_run", lambda *a, **kw: pytest.fail("Helm")
    )
    with pytest.raises(ValueError, match=r"site.yaml.*line 1.*api"):
        settings.main("--check-site", "site", *options)


def test_aliases_do_not_hide_duplicates_or_recurse(tmp_path):
    given = tmp_path / "site.yaml"
    given.write_text("page: &p\n  title: *p\n  title: other\n")
    with pytest.raises(ValueError, match=r"site.yaml.*line 3.*title"):
        settings.merged_values("site", ["-f", given])


def test_release_does_not_erase_the_refresh_switch():
    with pytest.raises(ValueError, match="refresh.enabled.*true or false"):
        settings.main("--check-site", "site", "--set", "refresh.enabled=null")


@pytest.mark.parametrize(
    "setting, field",
    [
        ("models: {reranker: {<<: {enabled: }}}", "models.reranker.enabled"),
        ("publicEntry: {enabled: }", "publicEntry.enabled"),
        ("monitoringKeepsLogs:", "monitoringKeepsLogs"),
    ],
)
def test_a_blank_switch_cannot_silently_change_the_default(
    tmp_path, setting, field
):
    given = tmp_path / "site.yaml"
    given.write_text(setting)
    with pytest.raises(ValueError, match=f"{field}.*true or false"):
        settings.site_overrides("site", ["-f", given], install=True)


def test_a_merge_can_replace_a_blank_answer(tmp_path):
    given = tmp_path / "site.yaml"
    given.write_text("models: {<<: {answer: }, answer: null}")
    values = settings.site_overrides("site", ["-f", given], install=True)
    assert "answer" not in values["models"]


def test_a_list_entry_cannot_move_the_line_of_its_parent_key(tmp_path, capsys):
    given = tmp_path / "site.yaml"
    given.write_text("page:\n  title: 5\n  examples:\n    - title: Other\n")
    locations = {}
    settings.site_yaml.checked_yaml(given, locations=locations)
    assert locations["page.examples[0].title"] == "site.yaml: line 4"
    assert "page.examples.title" not in locations
    with pytest.raises(ValueError):
        settings.main("--check-site", "site", "-f", str(given))
    assert "page.title: invalid setting (site.yaml: line 2)" in (
        capsys.readouterr().err
    )


def test_helm_that_cannot_start_is_not_a_settings_error(
    monkeypatch, tmp_path, capsys
):
    (tmp_path / "helm").touch(mode=0o600)
    monkeypatch.setenv("PATH", str(tmp_path))
    given = tmp_path / "site.yaml"
    given.write_text("page: {title: Search}\n")
    with pytest.raises(ValueError, match="helm template failed"):
        settings.main("--check-site", "site", "-f", str(given))
    err = capsys.readouterr().err
    assert "Cannot start helm" in err
    assert "rejected the settings" not in err
