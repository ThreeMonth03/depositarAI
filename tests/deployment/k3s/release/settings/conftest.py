"""Render the settings of the site's entry for a release."""

import json
from base64 import b64encode

import pytest

from depositarai.operations.deployment.release import (
    commands as release_commands,
)
from depositarai.operations.deployment.release import settings
from depositarai.operations.shared import openssl

from .site_values import VALUES


@pytest.fixture
def folder(tmp_path):
    """Make the certificates, and the files of the release script."""
    for name in ("public-edge", "public-entry"):
        subject = ("-subj", f"/CN={name}", "-keyout", tmp_path / "key")
        curve = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1")
        openssl.run(
            "req",
            "-x509",
            "-nodes",
            *curve,
            *subject,
            "-out",
            tmp_path / f"{name}.pem",
        )
    images = {
        "installed": {
            "web": "web:old",
            "frontMachineListener": "own",
            "api": "a@1",
            "retired": "old",
        },
        "images": {"web": "web:new", "api": "a@1"},
    }
    for name, rows in images.items():
        file = tmp_path / f"{name}.json"
        file.write_text(json.dumps({"images": rows}))
    return tmp_path


@pytest.fixture
def site(monkeypatch, folder):
    """Return a function that renders, and a log of what it reads."""
    texts = {
        r"jsonpath={.data.public-edge\.pem}": "public-edge.pem",
        r"jsonpath={.data.public-entry\.pem}": "public-entry.pem",
    }
    objects = {
        "entry-old": {"abuse.js": "old line\n"},
        "mode": {"open": "normal"},
    }
    reads, stored, empty = [], [], {}

    def kubectl(tool, scope, action, arguments, *, timeout, log_stderr=True):
        if action == "apply":
            assert (tool, arguments[0]) == ("kubectl", "--server-side")
            stored.append(json.loads(arguments[-1].read_text()))
            return b"applied\n"
        assert (tool, action) == ("kubectl", "get")
        kind, *name, _, _, output = arguments
        if kind == "secret":
            assert not log_stderr
        reads.append((kind, *name, output))
        if output == empty.get("output"):
            return b""
        if output in texts:
            return b64encode((folder / texts[output]).read_bytes())
        if kind == "service":
            return b"192.0.2.10"
        if kind == "nodes":
            return b"198.51.100.0/24"
        data = objects.get(name[0])
        return json.dumps({"data": data}).encode() if data else b""

    monkeypatch.setattr(release_commands, "_run", kubectl)

    def render(capsys, *options, missing=None, files=(), **changes):
        empty["output"] = missing
        stored.clear()
        values = VALUES | changes
        monkeypatch.setattr(settings, "merged_values", lambda *_: values)
        settings.main(*options, "site", folder, *files)
        values = json.loads((folder / "settings.json").read_text())
        rows = [row for objects in stored for row in objects["items"]]
        items = {row["metadata"]["name"]: row for row in rows}
        return items, values, capsys.readouterr().out

    return render, reads
