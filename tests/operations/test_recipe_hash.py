"""Published image recipes: what they cover and what they make public."""

import gzip
import json
import re
import shutil
import subprocess
from base64 import b85decode

import pytest

from scripts.ci import public_text
from search.operations import dockerfile, image_recipes, recipe_hash
from search.operations.deployment import source_bundle
from tests.deployment.images.fixtures import ROOT, blob

pytestmark = pytest.mark.integration

REVISION = "a" * 40
REDIS = "deploy/docker/redis/Dockerfile"
INSTALLER = "scripts/ci/install-os-packages.sh"
LOCAL_DATA = re.compile(
    r"/(?:home|Users)/\w|/var/tmp/|BEGIN [A-Z ]*(?:CERTIFICATE|PRIVATE KEY)"
)


def published_files():
    bake = json.loads((ROOT / recipe_hash.BAKE).read_bytes())
    sealed = image_recipes.reviewed_recipes()
    names = bake["group"]["k3s"]["targets"]
    return {name: recipe_hash.build_files(name, sealed) for name in names}


def test_sealed_images_keep_their_release_source_identity():
    listing = subprocess.check_output(
        ["git", "ls-files", "-s", "-z"], cwd=ROOT, text=True
    )
    modes = {
        path: entry.split()[0]
        for entry, _, path in (
            row.partition("\t") for row in listing.split("\0")[:-1]
        )
    }
    files = published_files()
    paths = set().union(*(files[name] for name in image_recipes.RECIPES))
    sources = {path: (ROOT / path).read_bytes() for path in paths}
    tree = {
        path: {"mode": modes[path], "type": "blob", "object": blob(raw)}
        for path, raw in sources.items()
    }
    plan = source_bundle.plan_source_bundle(REVISION, tree, sources)
    for name, service in plan["services"].items():
        assert (
            recipe_hash.source_sha256(files[name]) == service["source_sha256"]
        )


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


def public_lines(path):
    raw = (ROOT / path).read_bytes()
    if path.endswith(".b85"):
        raw = b85decode(raw.strip())
    if raw.startswith(b"\x1f\x8b"):
        raw = gzip.decompress(raw)
    return enumerate(raw.decode("utf-8").splitlines(), 1)


def test_published_images_contain_only_public_inputs():
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=ROOT, text=True
    ).split("\0")
    paths = set().union(*published_files().values())
    # OpenSearch keeps its ignore file in its own build context.
    paths.remove("deploy/docker/opensearch/Dockerfile.dockerignore")
    assert paths <= set(tracked)
    # This picture is the only input without text.
    paths.remove("web/public/social-preview.png")
    lines = [
        (path, number, line)
        for path in sorted(paths)
        for number, line in public_lines(path)
    ]
    reviewed = public_text.load_reviewed()
    assert not list(public_text.added_line_issues(lines, reviewed))
    assert not [
        f"{path}:{number}"
        for path, number, line in lines
        if LOCAL_DATA.search(line)
    ]
