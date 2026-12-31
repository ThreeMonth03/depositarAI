"""Give each test a new machine, and the settings of a site for it."""

import os
import platform
import pwd
import shutil
import subprocess
import unittest
from unittest.mock import patch

import pytest
import yaml

from depositarai.catalog import embedding
from depositarai.operations import recipe_hash
from depositarai.operations.deployment.install import (
    catalog,
    inputs,
    models,
    network,
    nightly,
    run,
)
from depositarai.operations.deployment.release import commands
from depositarai.serialization import compact_json
from tests.deployment.k3s.chart.render import DEPLOY

from .stand_in_machine import (
    BASE_MANIFEST,
    EXAMPLE,
    OFF,
    R07_MANIFEST,
    RECIPE,
    REFRESH,
    RELEASE,
    REVISION,
    Machine,
    model_folder,
)


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "site"
    folder.mkdir(mode=0o700)
    return folder


@pytest.fixture
def file(tmp_path, folder):
    """The example settings, with a folder of this test and no refresh"""
    text = EXAMPLE.read_text().replace("/srv/depositarai", str(folder))
    text = text.replace(REFRESH, OFF)
    file = tmp_path / "my-site/site.yaml"
    file.parent.mkdir()
    file.write_text(text)
    return file


@pytest.fixture
def machine(file, tmp_path):
    machine = Machine()
    manifest = tmp_path / "deploy/models/serving-manifest.json"
    manifest.parent.mkdir(parents=True)
    shutil.copyfile(DEPLOY / "models/serving-manifest.json", manifest)
    result = tmp_path / "result/last-run.json"
    result.parent.mkdir()
    lingers = tmp_path / pwd.getpwuid(os.getuid()).pw_name
    lingers.touch()
    site = yaml.safe_load(file.read_text())["site"]
    site = compact_json(site).decode()
    # Some systems let the group change every new file.
    before = os.umask(0o002)
    with (
        patch.object(models, "ROOT", tmp_path),
        patch.dict(
            os.environ,
            DEPOSITAR_SITE=site,
            KUBECONFIG="fixture",
            XDG_CONFIG_HOME=str(tmp_path / "config"),
        ),
        patch.object(subprocess, "run", side_effect=machine.run),
        patch.object(commands, "_probe", return_value=""),
        patch.object(platform, "machine", return_value="x86_64"),
        patch.object(
            inputs,
            "import_embedding",
            side_effect=lambda _, folder: model_folder(folder),
        ),
        patch.object(
            recipe_hash,
            "published_recipes",
            return_value={"filtered-embedding": RECIPE},
        ),
        patch.object(embedding, "MODEL_DIGEST", BASE_MANIFEST),
        patch.object(embedding, "R07_MODEL_DIGEST", R07_MANIFEST),
        patch.object(
            shutil,
            "disk_usage",
            return_value=unittest.mock.Mock(free=60_000_000_000),
        ),
        patch.object(
            network,
            "_image",
            return_value=RELEASE["images"]["conversation-api"],
        ),
        patch.object(nightly, "LINGER", tmp_path),
        patch.object(nightly.status, "STATUS_FILE", result),
        patch.object(run, "require_clean_revision", return_value=REVISION),
        patch.object(
            catalog, "download", side_effect=machine.download
        ) as copied,
        patch.object(
            run.refresh_binding, "require_embedding"
        ) as check_embedding,
        patch.object(catalog, "build", side_effect=machine.build) as fill,
    ):
        machine.copy, machine.fill = copied, fill
        machine.check_embedding = check_embedding
        yield machine
    os.umask(before)


@pytest.fixture
def refresh_config(file):
    """The example settings as they are, so with the nightly refresh"""
    file.write_text(file.read_text().replace(OFF, REFRESH))
    return file
