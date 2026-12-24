"""Check the list of images without Docker, and how the CI image is built."""

import json

import pytest

from depositarai.operations import image_recipes
from scripts.ci.images import container_inventory
from scripts.ci.runner import ci_image
from scripts.ci.source import bake_policy

NEW_CONTEXT = {"python-base": "docker-image://example.test/base"}


@pytest.fixture
def bake(monkeypatch):
    """Let a test edit the list that every reader gets."""
    document = image_recipes.bake()
    monkeypatch.setattr(image_recipes, "bake", lambda: document)
    return document


def test_the_checkout_has_no_errors():
    assert list(bake_policy.errors()) == []


@pytest.mark.parametrize(
    ("name", "field", "value", "message"),
    [
        ("web", "contexts", NEW_CONTEXT, "web may not have contexts"),
        ("web", "inherits", ["reranker"], "web may not have inherits"),
        ("web", "output", ["type=registry"], "web may not have output"),
        ("web", "platforms", ["linux/arm64"], "web needs the platform"),
        ("web", "args", {"PYTHON_BASE": "x"}, "web may have no argument"),
        ("web-context", "tags", ["web:x"], "web-context may not have tags"),
        (
            "scope-model",
            "tags",
            ["depositar-session-redis:${IMAGE_TAG}"],
            "2 targets have the tag depositar-session-redis:",
        ),
    ],
)
def test_a_target_cannot_hide_what_it_builds(
    bake, name, field, value, message
):
    bake["target"][name][field] = value
    (error,) = bake_policy.errors()
    assert error.startswith(message)


def test_an_image_needs_its_revision_and_the_check_of_its_files(bake):
    del bake["target"]["web"]["args"]
    del bake["target"]["web-context"]
    first, second = bake_policy.errors()
    assert first.startswith("web needs the argument")
    assert second.startswith("web needs a target web-context")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda group: group.remove("web"), "k3s needs web, which is in"),
        (lambda group: group.append("reranker-base"), "k3s has reranker-base"),
    ],
)
def test_the_chart_and_the_group_name_the_same_images(
    bake, change, message, capsys
):
    change(bake["group"]["k3s"]["targets"])
    assert bake_policy.main() == 1
    error = capsys.readouterr().err
    assert error.startswith(f"{image_recipes.BAKE}: the group {message}")
    assert bake_policy.CHART in error


def test_a_chart_role_can_share_an_image_or_pin_a_published_one(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(bake_policy.dockerfile, "ROOT", tmp_path)
    monkeypatch.setattr(bake_policy, "CHART", "chart.yaml")
    chart = tmp_path / "chart.yaml"
    chart.write_text(
        "web: &application\n"
        "  env:\n"
        "    imageKey: ignored\n"
        "alias:\n"
        "  <<: *application\n"
        "  imageKey: web\n"
        "published:\n"
        "  image: example.test/fixture\n"
    )
    assert bake_policy.chart_images() == {"web"}
    chart.write_text("web:\n  image: example.test/web\n  imageKey: web\n")
    with pytest.raises(ValueError, match="an image and an imageKey"):
        bake_policy.chart_images()


def test_an_image_from_outside_needs_a_digest(tmp_path, monkeypatch):
    chart = tmp_path / "workloads.yaml"
    chart.write_text("cache:\n  image: example.test/cache\n")
    monkeypatch.setattr(container_inventory, "CHART", chart)
    with pytest.raises(ValueError, match="cache requires a digest-pinned"):
        container_inventory.inventory()


def test_a_name_can_stand_only_once_in_the_list(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bake_policy.dockerfile, "ROOT", tmp_path)
    path = tmp_path / image_recipes.BAKE
    path.parent.mkdir(parents=True)
    path.write_text('{"target": {"api-tests": {}, "api-tests": {}}}')
    assert bake_policy.main() == 1
    assert "duplicate JSON key" in capsys.readouterr().err


def test_the_ci_image_is_built_from_its_bake_target_in_the_ci_slice(
    tmp_path, monkeypatch
):
    target = {
        "context": "fixture",
        "dockerfile": "ci/Dockerfile",
        "platforms": ["linux/fixture"],
    }
    bake = tmp_path / image_recipes.BAKE
    bake.parent.mkdir(parents=True)
    bake.write_text(json.dumps({"target": {"ci": target}}))
    commands = []
    monkeypatch.setattr(ci_image, "ROOT", tmp_path)
    monkeypatch.setattr(ci_image, "image_id", lambda *_: None)
    monkeypatch.setattr(ci_image, "require_image", lambda *_: None)
    monkeypatch.setattr(
        ci_image.subprocess,
        "run",
        lambda command, **_: commands.append(command),
    )
    ci_image.build("depositarai-ci:fixture")
    context = f"{tmp_path}/fixture"
    assert commands == [
        [
            "docker",
            "build",
            f"--cgroup-parent={ci_image.CI_SLICE}",
            "--platform",
            "linux/fixture",
            "--file",
            f"{context}/ci/Dockerfile",
            "--tag",
            "depositarai-ci:fixture",
            context,
        ]
    ]
