"""Published image recipes: what they cover and what they make public."""

import gzip
import json
import os
import re
import shutil
import subprocess
from base64 import b85decode

import pytest

from depositarai.operations import dockerfile, image_recipes, recipe_hash
from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
REDIS = "deploy/docker/redis/Dockerfile"
INSTALLER = "scripts/ci/install/install-os-packages.sh"
LOCAL_DATA = re.compile(
    r"/(?:home|Users)/\w|/var/tmp/|BEGIN [A-Z ]*(?:CERTIFICATE|PRIVATE KEY)"
)


def published_files():
    bake = json.loads((ROOT / recipe_hash.BAKE).read_bytes())
    sealed = image_recipes.reviewed_recipes()
    names = bake["group"]["k3s"]["targets"]
    return {name: recipe_hash.build_files(name, sealed) for name in names}


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    # Keep the sealed recipes out: their inputs would need the whole tree.
    monkeypatch.setattr(image_recipes, "reviewed_recipes", dict)
    bake = json.loads((ROOT / recipe_hash.BAKE).read_bytes())
    bake["group"]["k3s"]["targets"] = ["session-redis"]
    paths = recipe_hash.build_files("session-redis", {})
    for path in paths:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / path, tmp_path / path)
    (tmp_path / recipe_hash.BAKE).write_text(json.dumps(bake))
    monkeypatch.setattr(dockerfile, "ROOT", tmp_path)
    return tmp_path


def change_bake(root, key, value):
    path = root / recipe_hash.BAKE
    bake = json.loads(path.read_bytes())
    bake["target"]["session-redis"][key] = value
    path.write_text(json.dumps(bake))


def append_line(root, path):
    with (root / path).open("a") as stream:
        stream.write("# changed\n")


@pytest.mark.parametrize(
    "change",
    [
        lambda root: append_line(root, REDIS),
        lambda root: append_line(root, REDIS + ".dockerignore"),
        lambda root: append_line(root, INSTALLER),
        lambda root: (root / INSTALLER).chmod(0o644),
        lambda root: change_bake(root, "target", "redis-base"),
        lambda root: change_bake(root, "args", {"LEVEL": "1"}),
        lambda root: change_bake(root, "platforms", ["linux/arm64"]),
    ],
)
def test_every_build_input_changes_the_recipe(checkout, change):
    before = recipe_hash.published_recipes()
    change(checkout)
    assert recipe_hash.published_recipes() != before


def test_tags_do_not_change_the_recipe(checkout):
    before = recipe_hash.published_recipes()
    change_bake(checkout, "tags", ["other:tag"])
    assert recipe_hash.published_recipes() == before


def admitted(ignore, context=""):
    first, *rules = (ROOT / ignore).read_text().split()
    assert first == "**"
    assert all(re.fullmatch(r"!([\w.-]+/)*[\w.-]+", rule) for rule in rules)
    return {context + rule[1:] for rule in rules}


def test_unsealed_recipes_list_every_context_file():
    # The four sealed recipes derive or check their inputs themselves.
    files = published_files()
    for name in ("filtered-embedding", "scope-model", "session-redis"):
        file = image_recipes.BUILD_RECIPES[name].dockerfile
        ignore = file + ".dockerignore"
        assert files[name] == admitted(ignore) | {file, ignore}

    context = "deploy/docker/opensearch/"
    assert files["opensearch-search"] == admitted(
        context + ".dockerignore", context
    ) | {context + ".dockerignore", context + "Dockerfile.dockerignore"}

    # The edge image stops at a stage that mounts only these files.
    edge = image_recipes.BUILD_RECIPES["public-edge"]
    source = (ROOT / edge.dockerfile).read_text()
    (stage,) = re.findall(rf"AS {edge.target}\n(.*?)\nFROM ", source, re.S)
    mounted = re.findall(r"type=bind,source=([^,\s]+)", stage)
    assert sorted(mounted) == sorted(edge.inputs)
    assert "COPY" not in stage


def public_text(path):
    raw = (ROOT / path).read_bytes()
    if path.endswith(".b85"):
        raw = b85decode(raw.strip())
    if raw.startswith(b"\x1f\x8b"):
        raw = gzip.decompress(raw)
    return raw.decode("utf-8")


def test_published_images_contain_only_public_inputs(tmp_path):
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=ROOT, text=True
    ).split("\0")
    paths = set().union(*published_files().values())
    # OpenSearch keeps its ignore file in its own build context.
    paths.remove("deploy/docker/opensearch/Dockerfile.dockerignore")
    assert paths <= set(tracked)
    # This picture is the only input without text.
    paths.remove("web/public/social-preview.png")
    texts = {path: public_text(path) for path in paths}
    assert not [path for path in texts if LOCAL_DATA.search(texts[path])]
    for path, text in texts.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    for name in ("gitleaks", "public-text"):
        rules = ROOT / f".github/security/{name}.toml"
        scan = [os.environ.get("GITLEAKS_BINARY", "gitleaks"), "dir", "."]
        scan += ["--config", rules, "--redact", "--verbose", "--no-banner"]
        subprocess.run(scan, cwd=tmp_path, check=True)
