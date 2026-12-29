"""Close and open the entry of a site, and choose when it writes summaries."""

import json
import re
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from depositarai import private_io
from depositarai.operations import cli
from depositarai.operations.deployment.public_entry import mode
from depositarai.operations.deployment.release import (
    commands as release_commands,
)
from depositarai.operations.deployment.release import settings
from tests.deployment.k3s.release.settings.site_values import VALUES


def mount_switch(folder, data):
    for name in ("open", "previous", "summary"):
        path = folder / name
        if name in data:
            path.write_text(data[name])
        else:
            path.unlink(missing_ok=True)


def _move_switch(args, data, config, synced):
    test, move = json.loads(args[-1])
    assert test["value"] == config["metadata"]["resourceVersion"]
    if move["op"] == "add":
        if move["path"] == "/data/summary":
            data["summary"] = move["value"]
            synced.clear()
            return
        assert move["path"] == "/data"
        data.update(move["value"])
        return
    if move["op"] == "replace":
        data["open"] = move["value"]
        return
    assert move["op"] == "move"
    data[move["path"].split("/")[-1]] = data.pop(move["from"].split("/")[-1])
    synced.clear()


@pytest.fixture
def entry_switch(monkeypatch, tmp_path, start):
    data = {"open": start, "other": "keep"}
    config = {"metadata": {"resourceVersion": "1"}, "data": data}
    values = VALUES | {
        "entryPolicy": {"tightened_quotas": {"quota_global": 1}}
    }
    if start == "normal":
        values = VALUES
    values = values | {"storage": {"folder": str(tmp_path)}}
    pods = [
        {"metadata": {"name": a}, "status": {"phase": "Running"}}
        for a in ("old", "new")
    ]
    synced = set()
    mounted = tmp_path / "open"
    nginx = tmp_path / "nginx.conf"
    nginx.write_text(f"set $entry_open '{mounted}';\n")

    def run(tool, scope, action, args, **options):
        assert scope == ("--namespace", "site")
        if tool == "helm":
            return json.dumps(values).encode()
        if action == "get":
            row = config if args[0] == "configmap" else {"items": pods}
            return json.dumps(row).encode()
        if action == "patch":
            _move_switch(args, data, config, synced)
        if action == "annotate":
            synced.add(args[1])
            mount_switch(tmp_path, data)
        if action == "exec":
            assert args[0] in synced
            shell = list(args[4:])
            shell[2] = shell[2].replace("/etc/nginx/nginx.conf", str(nginx))
            subprocess.run(shell, check=True, timeout=5)
        return b""

    monkeypatch.setattr(release_commands, "_run", run)
    monkeypatch.setattr(mode, "MODE_OPEN_FILE", str(mounted))
    monkeypatch.setattr(mode, "SUMMARY_MODE_FILE", str(tmp_path / "summary"))
    monkeypatch.setenv("WEB_SUMMARY_MODE_FILE", str(tmp_path / "summary"))
    monkeypatch.setenv("SITE_NAMESPACE", "site")
    monkeypatch.setenv("HELM_RELEASE", "library")
    return data, synced


@pytest.mark.parametrize("start", ["normal", "tightened"])
def test_close_and_open_restore_the_selected_quotas(entry_switch, start):
    data, synced = entry_switch
    with patch("sys.argv", ["depositarai.py"]):
        for _ in range(2):
            assert cli.main(["entry", "close"]) == 0
            assert data == {"previous": start, "other": "keep"}
            assert synced == {"old", "new"}
        assert cli.main(["entry", "open"]) == 0
        assert data == {"open": start, "other": "keep"}
        assert synced == {"old", "new"}
        if start == "normal":
            with pytest.raises(SystemExit, match="1"):
                cli.main(["entry", "limit"])
            assert data["open"] == "normal"


@pytest.mark.parametrize("start", ["normal", "tightened"])
def test_summary_switch_keeps_quotas_and_syncs_the_website(
    entry_switch, start
):
    data, synced = entry_switch
    with patch("sys.argv", ["depositarai.py"]):
        for action, stored in (
            ("summaries-on-request", "manual"),
            ("summaries-automatic", "automatic"),
            ("manual", "manual"),
            ("automatic", "automatic"),
        ):
            assert cli.main(["entry", action]) == 0
            assert data == {"open": start, "other": "keep", "summary": stored}
            assert synced == {"old", "new"}


@pytest.mark.parametrize(
    ("models", "state"),
    [
        ({"answer": {"api": "ollama"}, "reranker": {"enabled": True}}, "on"),
        ({"answer": {"api": "ollama"}, "reranker": {"enabled": False}}, "off"),
        ({"reranker": {"enabled": True}}, "off"),
    ],
)
@pytest.mark.parametrize(
    ("action", "text"),
    [
        ("summaries-on-request", "Summaries only when a visitor asks"),
        ("summaries-automatic", "Summaries for each search"),
    ],
)
def test_entry_reports_summary_mode_and_availability(
    models, state, action, text, capsys
):
    with (
        patch.object(settings, "entry_mode", return_value={"data": {}}),
        patch.object(mode, "_write"),
        patch.object(mode, "_sync"),
    ):
        mode._apply(
            ("--namespace", "site"), VALUES | {"models": models}, action
        )
    out = capsys.readouterr().out
    assert out.startswith(text)
    assert ("writes no summaries" in out) == (state == "off")


@pytest.mark.parametrize("start", ["normal"])
def test_entry_lock(entry_switch, tmp_path, capsys):
    guide = Path("docs/guide/operations/open-to-visitors.md").read_text()
    at_once = 'echo unknown > "${EDGE_TLS_VM_DIR:?}/maintenance"'
    assert at_once in guide
    # Without the name, the shell would write below / and the site stay open.
    pages = [page.read_text() for page in Path("docs").rglob("*.md")]
    folders = re.findall(
        r'^ *(?:echo|date) .*> ?"(.+)/maintenance"$', "\n".join(pages), re.M
    )
    assert len(folders) == 5
    assert all(re.fullmatch(r"\$\{\w+:\?\}", name) for name in folders)
    for action in ("close", "open"):
        with (
            private_io.locked_directory(tmp_path),
            patch("sys.argv", ["entry", action]),
            pytest.raises(SystemExit, match="1"),
        ):
            mode.main()
        shown = capsys.readouterr().err
        assert "The site folder is locked" in shown
        # The way that needs no lock closes the site. It can't open it.
        assert (at_once in shown) == (action == "close")
    assert "open" in entry_switch[0]


@pytest.mark.parametrize("start", ["normal"])
def test_older_entry(entry_switch, capsys):
    data, _ = entry_switch
    data.clear()
    with patch("sys.argv", ["entry", "close"]):
        assert mode.main() == 0
    assert "closed" in capsys.readouterr().out
    with patch("sys.argv", ["entry", "open"]):
        assert mode.main() == 0
    assert data["open"] == "normal"
    data["previous"] = "tightened"
    with patch("sys.argv", ["entry", "open"]):
        assert mode.main() == 0
    assert "open" in capsys.readouterr().out


@pytest.mark.parametrize("start", ["normal"])
def test_gone_pod(entry_switch, monkeypatch):
    run = release_commands._run

    def gone(*args, **options):
        if args[2] == "annotate" and args[3][1] == "old":
            raise release_commands.ReleaseError("kubectl annotate failed")
        if args[2] == "get" and args[3][0] == "pod":
            return b""
        return run(*args, **options)

    monkeypatch.setattr(release_commands, "_run", gone)
    with patch("sys.argv", ["entry", "close"]):
        assert mode.main() == 0


@pytest.mark.parametrize("start", ["normal"])
def test_entry_lost_reply(entry_switch, monkeypatch, capsys):
    run = release_commands._run

    def lost(*args, **options):
        if args[2] == "annotate":
            raise release_commands.ReleaseError("kubectl annotate failed")
        return run(*args, **options)

    monkeypatch.setattr(release_commands, "_run", lost)
    with (
        patch("sys.argv", ["entry", "close"]),
        pytest.raises(SystemExit) as error,
    ):
        mode.main()
    assert error.value.code == 1
    assert mode.UNCONFIRMED in capsys.readouterr().err
    assert "open" not in entry_switch[0]


def test_entry_missing_names(monkeypatch, capsys):
    for key in ("SITE_NAMESPACE", "HELM_RELEASE"):
        monkeypatch.setenv("SITE_NAMESPACE", "site")
        monkeypatch.setenv("HELM_RELEASE", "library")
        monkeypatch.delenv(key)
        with patch("sys.argv", ["entry", "close"]), pytest.raises(SystemExit):
            mode.main()
        assert key in capsys.readouterr().err


def test_entry_names_a_missing_helm(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SITE_NAMESPACE", "site")
    monkeypatch.setenv("HELM_RELEASE", "library")
    monkeypatch.setenv("PATH", str(tmp_path))
    with patch("sys.argv", ["entry", "close"]), pytest.raises(SystemExit):
        mode.main()
    error = capsys.readouterr().err
    assert error.startswith("helm isn't on your PATH")
    assert "settings" not in error


@pytest.mark.parametrize("start", ["tightened"])
def test_entry_retries_and_mistakes(entry_switch, capsys):
    data, _ = entry_switch
    with patch("sys.argv", ["entry", "limt"]), pytest.raises(SystemExit):
        mode.main()
    for action in ("normal", "limit"):
        with patch("sys.argv", ["entry", action]):
            assert mode.main() == 0
            assert mode.main() == 0
        assert data["open"] in capsys.readouterr().out.lower()


@pytest.mark.parametrize("start", ["tightened"])
def test_entry_interrupt_and_retry(entry_switch, monkeypatch, capsys):
    run = release_commands._run

    def interrupt(*args, **options):
        result = run(*args, **options)
        if args[2] == "patch":
            raise KeyboardInterrupt
        return result

    for action in ("close", "open", "normal", "limit"):
        with patch("sys.argv", ["entry", action]):
            monkeypatch.setattr(release_commands, "_run", interrupt)
            with pytest.raises(KeyboardInterrupt):
                mode.main()
            monkeypatch.setattr(release_commands, "_run", run)
            assert mode.main() == 0
            assert mode.main() == 0
            assert capsys.readouterr().out
