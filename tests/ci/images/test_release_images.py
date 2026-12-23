"""Publish one scanned image per recipe, without a registry or Docker."""

import hashlib
import io
import json
import runpy
import subprocess
from email.message import Message
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from depositarai.operations import image_registry, recipe_hash
from scripts.ci.images import release_images

RECIPE = "a" * 64
IMAGE = "sha256:" + "b" * 64
REPOSITORY = "ghcr.io/threemonth03/depositarai-web"
TAG = f"{REPOSITORY}:{RECIPE}"
MISSING = (404, [("MANIFEST_UNKNOWN", "manifest unknown")])


def error_body(rows):
    fields = [{"code": code, "message": message} for code, message in rows]
    return json.dumps({"errors": fields}).encode()


class FakeRegistry:
    """Answer the registry's HTTP requests and Docker's commands."""

    def __init__(self):
        self.tags = {}
        self.refusals = {}
        self.missing = MISSING
        self.late_answers = 0
        self.pushed = None
        self.changes = []
        self.logins = []

    def open(self, request, *, timeout):
        assert timeout
        # An ordinary header follows a redirect and would leak the token.
        assert not request.headers
        path = request.full_url.removeprefix("https://ghcr.io/")
        kind = "token" if path.startswith("token?") else path.split("/")[3]
        if refusal := self.refusals.get(kind):
            self.refuse(request, *refusal)
        if kind == "token":
            self.logins.append(request.get_header("Authorization"))
            return io.BytesIO(b'{"token": "pull-token"}')
        assert request.get_header("Authorization") == "Bearer pull-token"
        name = "ghcr.io/" + path.split("/", 1)[1].split(f"/{kind}/")[0]
        reference = path.rsplit("/", 1)[1]
        if kind == "blobs":
            labels = json.loads(reference.split(":", 1)[1])
            return io.BytesIO(
                json.dumps({"config": {"Labels": labels}}).encode()
            )
        assert request.get_header("Accept").count("application/vnd.") == 4
        if f"{name}:{reference}" not in self.tags:
            self.refuse(request, *self.missing)
        if self.late_answers:
            self.late_answers -= 1
            self.refuse(request, *self.missing)
        return io.BytesIO(self.tags[f"{name}:{reference}"])

    def refuse(self, request, status, rows):
        body = rows if isinstance(rows, bytes) else error_body(rows)
        raise HTTPError(
            request.full_url, status, "refused", Message(), io.BytesIO(body)
        )

    def store(self, tag, recipe=RECIPE):
        # The digest carries the labels, so that the blob needs no lookup.
        labels = json.dumps({recipe_hash.LABEL: recipe} if recipe else None)
        manifest = {"config": {"digest": "sha256:" + labels.replace("/", "")}}
        self.tags[tag] = json.dumps(manifest).encode()
        return "sha256:" + hashlib.sha256(self.tags[tag]).hexdigest()

    def docker(self, command, **options):
        if command[1] == "login":
            assert command[-1] == "ghcr.io"
            assert options["input"] == "job-token"
            assert "job-token" not in command
            self.changes.append(("login", options["env"]["DOCKER_CONFIG"]))
        elif command[1] == "tag":
            self.changes.append(tuple(command[1:]))
        else:
            assert command[1:3] == ["image", "inspect"]
            assert command[-1] == IMAGE
            output = f"[other {REPOSITORY}@{self.pushed}]\n"
            return subprocess.CompletedProcess(command, 0, output, "")
        return subprocess.CompletedProcess(command, 0, "", "")

    def push(self, tag, *, timeout, environment):
        assert timeout
        login = self.changes.pop()
        assert login == ("login", environment["DOCKER_CONFIG"])
        assert Path(environment["DOCKER_CONFIG"]).is_dir()
        self.changes.append(("push", tag))
        digest = self.store(tag)
        self.pushed = self.pushed or digest
        return 0


@pytest.fixture
def fake(monkeypatch, tmp_path):
    registry = FakeRegistry()
    monkeypatch.setattr(image_registry, "urlopen", registry.open)
    monkeypatch.setattr(release_images.subprocess, "run", registry.docker)
    monkeypatch.setattr(release_images.registry, "push_image", registry.push)
    monkeypatch.setattr(release_images, "LOOKUP_PAUSE", 0)
    monkeypatch.setenv("GITHUB_ACTOR", "actor")
    monkeypatch.setenv("GITHUB_TOKEN", "job-token")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "Owner")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    (tmp_path / "scan").mkdir()
    (tmp_path / "image.id").write_text(IMAGE + "\n")
    report = tmp_path / "scan/web.json"
    report.write_text(json.dumps({"ArtifactName": IMAGE}))
    return registry


def test_the_scanned_image_is_pushed_under_its_recipe(fake):
    assert release_images.publish("web", RECIPE) == 0
    assert fake.changes == [("tag", IMAGE, TAG), ("push", TAG)]


def test_a_new_tag_can_appear_in_the_registry_later(fake):
    fake.late_answers = release_images.LOOKUPS_AFTER_PUSH - 1
    assert release_images.publish("web", RECIPE) == 0
    assert fake.changes == [("tag", IMAGE, TAG), ("push", TAG)]


def test_a_new_tag_that_never_appears_fails_the_job(fake):
    fake.late_answers = release_images.LOOKUPS_AFTER_PUSH
    with pytest.raises(ValueError, match="doesn't show the pushed tag"):
        release_images.publish("web", RECIPE)


def test_only_ci_signs_in_to_look_up_an_image(fake):
    digest = fake.store(TAG)
    assert release_images.published("web", RECIPE) == digest
    assert image_registry.published("web", RECIPE) == digest
    assert fake.logins == ["Basic YWN0b3I6am9iLXRva2Vu", None]


def test_a_release_names_the_published_image_of_every_recipe(
    fake, monkeypatch
):
    recipes = {"web": RECIPE, "reranker": "c" * 64}
    monkeypatch.setattr(recipe_hash, "published_recipes", lambda: recipes)
    web = fake.store(TAG)
    with pytest.raises(ValueError, match="has not published reranker for"):
        image_registry.release_images()
    tag = f"ghcr.io/threemonth03/depositarai-reranker:{'c' * 64}"
    reranker = fake.store(tag, "c" * 64)
    assert image_registry.release_images() == {
        "web": f"{TAG}@{web}",
        "reranker": f"{tag}@{reranker}",
    }


def test_a_registry_that_does_not_answer_gets_one_line(monkeypatch):
    silent = Mock(side_effect=TimeoutError("timed out"))
    monkeypatch.setattr("urllib.request.urlopen", silent)
    with pytest.raises(SystemExit, match="of this release: timed out"):
        runpy.run_path(image_registry.__file__, run_name="__main__")


def test_an_existing_tag_is_not_written_again(fake):
    digest = fake.store(TAG)
    assert release_images.published("web", RECIPE) == digest
    assert release_images.publish("web", RECIPE) == 0
    assert fake.changes == []


@pytest.mark.parametrize("recorded", ["d" * 64, None])
def test_a_tag_with_another_recipe_stops_the_run(fake, recorded):
    fake.store(TAG, recorded)
    with pytest.raises(ValueError, match="another recipe"):
        release_images.publish("web", RECIPE)
    assert fake.changes == []


@pytest.mark.parametrize(
    "answer",
    [
        MISSING,
        (404, [("NAME_UNKNOWN", "repository name not known to registry")]),
    ],
)
def test_the_registry_can_say_that_a_tag_is_missing(fake, answer):
    fake.missing = answer
    assert release_images.published("web", RECIPE) is None


@pytest.mark.parametrize(
    "answer",
    [
        # GitHub's answer for a tag that exists as a multi-platform index.
        (
            404,
            [
                (
                    "MANIFEST_UNKNOWN",
                    "OCI index found, but Accept header does not support "
                    "OCI indexes",
                )
            ],
        ),
        (404, b"404 page not found"),
        (404, []),
        (404, [MISSING[1][0], ("DENIED", "denied")]),
        (403, MISSING[1]),
        (503, b"upstream connect error"),
    ],
)
def test_no_other_answer_counts_as_missing(fake, answer):
    fake.missing = answer
    with pytest.raises(image_registry.RegistryError, match=str(answer[0])):
        release_images.publish("web", RECIPE)
    assert fake.changes == []


def test_a_tag_without_a_single_image_is_not_missing(fake):
    fake.tags[TAG] = b'{"manifests": []}'
    with pytest.raises(KeyError, match="config"):
        release_images.publish("web", RECIPE)
    assert fake.changes == []


@pytest.mark.parametrize("kind", ["token", "blobs"])
def test_only_the_manifest_request_can_find_a_tag_missing(fake, kind):
    fake.store(TAG)
    fake.refusals[kind] = MISSING
    with pytest.raises(image_registry.RegistryError, match="manifest unknown"):
        release_images.publish("web", RECIPE)
    assert fake.changes == []


def test_an_image_without_its_own_scan_is_not_pushed(fake, tmp_path):
    report = tmp_path / "scan/web.json"
    report.write_text(json.dumps({"ArtifactName": "sha256:" + "c" * 64}))
    with pytest.raises(ValueError, match="another image"):
        release_images.publish("web", RECIPE)
    report.unlink()
    with pytest.raises(FileNotFoundError):
        release_images.publish("web", RECIPE)
    assert fake.changes == []


def test_a_tag_that_names_another_image_fails(fake):
    fake.pushed = "sha256:" + "e" * 64
    with pytest.raises(ValueError, match="not the scanned image"):
        release_images.publish("web", RECIPE)


@pytest.mark.usefixtures("fake")
def test_a_failed_push_fails_the_job(monkeypatch):
    monkeypatch.setattr(
        release_images.registry, "push_image", lambda *_, **__: 1
    )
    assert release_images.publish("web", RECIPE) == 1


SOURCE = {"path": "Dockerfile", "line": 1, "platform": "linux/amd64"}
BUILD = {**SOURCE, "dockerfile": "Dockerfile"}
WEB = {"name": "web", "recipe": RECIPE, **BUILD}
API = {"name": "conversation-api", "recipe": RECIPE, **BUILD}
BASE = {"name": "reranker-base", **BUILD}
GRAFANA = {"name": "grafana", "pin": "grafana@" + IMAGE, **SOURCE}


def selected(event, images, monkeypatch, tmp_path):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("SELECTED_IMAGES", json.dumps(images))
    assert release_images.main("select") == 0
    rows = [line.split("=", 1) for line in output.read_text().splitlines()]
    return {name: json.loads(value) for name, value in rows}


def test_a_main_push_selects_only_the_images_the_registry_lacks(
    fake, monkeypatch, tmp_path
):
    monkeypatch.setattr(
        release_images.container_inventory,
        "inventory",
        lambda: [WEB, API, BASE, GRAFANA],
    )
    fake.store(TAG)
    images = [WEB, BASE, GRAFANA]
    assert selected("push", images, monkeypatch, tmp_path) == {
        "images": [BASE, GRAFANA],
        "releases": [API],
    }


def test_a_scheduled_run_scans_the_published_images(
    fake, monkeypatch, tmp_path
):
    digest = fake.store(TAG)
    images = [WEB, API, BASE, GRAFANA]
    # Without a Dockerfile in its row, the scan job builds nothing.
    published = {"name": "web", "pin": f"{TAG}@{digest}", **SOURCE}
    assert selected("schedule", images, monkeypatch, tmp_path) == {
        "images": [published, API, BASE, GRAFANA],
        "releases": [],
    }
