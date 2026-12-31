"""Publish one scanned image per recipe, without a registry or Docker."""

import hashlib
import io
import json
import runpy
import subprocess
import sys
from email.message import Message
from http.client import HTTPResponse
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
# What GitHub writes into the certificate of a signature.
MAIN = {
    "repository": "ThreeMonth03/depositarAI",
    "workflow": "container-images.yml",
    "ref": "refs/heads/main",
}


def error_body(rows):
    fields = [{"code": code, "message": message} for code, message in rows]
    return json.dumps({"errors": fields}).encode()


def digest_of(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


class Answer(io.BytesIO):
    """A complete answer has no bytes left to read."""

    length = 0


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
        self.blobs = {}
        self.key_server = True
        self.during_check = lambda: None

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
            return Answer(b'{"token": "pull-token"}')
        assert request.get_header("Authorization") == "Bearer pull-token"
        name = "ghcr.io/" + path.split("/", 1)[1].split(f"/{kind}/")[0]
        reference = path.rsplit("/", 1)[1]
        if kind == "blobs":
            if reference not in self.blobs:
                self.refuse(request, 404, [("BLOB_UNKNOWN", "blob unknown")])
            return Answer(self.blobs[reference])
        assert request.get_header("Accept").count("application/vnd.") == 4
        if f"{name}:{reference}" not in self.tags:
            self.refuse(request, *self.missing)
        if self.late_answers:
            self.late_answers -= 1
            self.refuse(request, *self.missing)
        return Answer(self.tags[f"{name}:{reference}"])

    def refuse(self, request, status, rows):
        body = rows if isinstance(rows, bytes) else error_body(rows)
        raise HTTPError(
            request.full_url, status, "refused", Message(), io.BytesIO(body)
        )

    def store(self, tag, recipe=RECIPE, **signer):
        """Store an image that main signed, or that another signer signed."""
        digest = self.store_unsigned(tag, recipe)
        self.sign(tag, digest, {**MAIN, **signer})
        return digest

    def store_unsigned(self, tag, recipe=RECIPE):
        labels = {recipe_hash.LABEL: recipe} if recipe else None
        config = self.store_blob({"config": {"Labels": labels}})
        manifest = {"config": {"digest": config}}
        self.tags[tag] = json.dumps(manifest).encode()
        return digest_of(self.tags[tag])

    def store_blob(self, document):
        blob = json.dumps(document).encode()
        self.blobs[digest_of(blob)] = blob
        return digest_of(blob)

    def sign(self, tag, digest, *signers):
        """Store statements as actions/attest does with push-to-registry."""
        rows = [{"artifactType": "application/vnd.another.statement"}]
        for signer in signers:
            bundle = self.store_blob({"digest": digest, **signer})
            rows.append(self.entry(tag, {"layers": [{"digest": bundle}]}))
        self.list_signatures(tag, digest, {"manifests": rows})

    def entry(self, tag, statement):
        """Store a statement, and return its entry in the list."""
        content = json.dumps(statement).encode()
        digest = digest_of(content)
        self.tags[f"{tag.rpartition(':')[0]}:{digest}"] = content
        return {"digest": digest, "artifactType": image_registry.BUNDLE}

    def list_signatures(self, tag, digest, index):
        name = tag.rpartition(":")[0]
        content = json.dumps(index).encode()
        self.tags[f"{name}:{digest.replace(':', '-')}"] = content

    def gh(self, action, *arguments, **_):
        """Compare the signers with the policy, as gh does."""
        if action == "trusted-root":
            if not self.key_server:
                raise subprocess.CalledProcessError(1, "gh")
            return subprocess.CompletedProcess("gh", 0, b"root")
        assert action == "verify"
        self.during_check()
        image, *options = arguments
        assert options[::2][:2] == ["--bundle", "--custom-trusted-root"]
        assert options[3].read_bytes() == b"root"
        assert options[-1] == "--deny-self-hosted-runners"
        policy = dict(option.split("=", 1) for option in options[4:-1])
        accepted = {
            "digest": digest_of(image.read_bytes()),
            "repository": policy["--repo"],
            "ref": policy["--source-ref"],
        }
        # Like gh, fail on a file with anything other than a signed statement.
        signer = json.loads(options[1].read_text())
        if not isinstance(signer, dict) or signer.keys() - {"workflow"} != (
            accepted.keys()
        ):
            return subprocess.CompletedProcess("gh", 1)
        path = f"{signer['repository']}/.github/workflows/"
        identity = f"{path}{signer.pop('workflow')}@{signer['ref']}"
        valid = signer == accepted and (
            policy["--cert-identity"] == f"https://github.com/{identity}"
        )
        return subprocess.CompletedProcess("gh", 0 if valid else 1)

    def run(self, command, **options):
        assert options.get("timeout")
        if command[:2] == ("gh", "attestation"):
            return self.gh(*command[2:], **options)
        return self.docker(command, **options)

    def docker(self, command, **options):
        if command[1] == "login":
            assert command[-1] == "ghcr.io"
            assert options["input"] == "job-token"
            assert "job-token" not in command
            self.changes.append("login")
        elif command[1] == "tag":
            self.changes.append(tuple(command[1:]))
        else:
            assert command[1:3] == ["image", "inspect"]
            assert command[-1] == IMAGE
            output = f"[other {REPOSITORY}@{self.pushed}]\n"
            return subprocess.CompletedProcess(command, 0, output, "")
        return subprocess.CompletedProcess(command, 0, "", "")

    def push(self, tag, *, timeout):
        assert timeout
        assert self.changes.pop() == "login"
        self.changes.append(("push", tag))
        digest = self.store_unsigned(tag)
        self.pushed = self.pushed or digest
        return 0


@pytest.fixture
def fake(monkeypatch, tmp_path):
    registry = FakeRegistry()
    monkeypatch.setattr(image_registry, "urlopen", registry.open)
    monkeypatch.setattr(release_images.subprocess, "run", registry.run)
    monkeypatch.setattr(release_images.registry, "push_image", registry.push)
    monkeypatch.setattr(release_images, "LOOKUP_PAUSE", 0)
    monkeypatch.setenv("GITHUB_ACTOR", "actor")
    monkeypatch.setenv("GITHUB_TOKEN", "job-token")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "Owner")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    image_registry.trusted_root.cache_clear()
    (tmp_path / "scan").mkdir()
    (tmp_path / "image.id").write_text(IMAGE + "\n")
    report = tmp_path / "scan/web.json"
    report.write_text(json.dumps({"ArtifactName": IMAGE}))
    return registry


def test_the_scanned_image_is_pushed_and_its_digest_goes_to_the_signature(
    fake, tmp_path
):
    assert release_images.publish("web", RECIPE) == 0
    assert fake.changes == [("tag", IMAGE, TAG), ("push", TAG)]
    output = (tmp_path / "output").read_text()
    assert output == f"digest={fake.pushed}\n"
    # The next step signs. Until then, nobody accepts the image.
    assert image_registry.published("web", RECIPE) is None
    fake.sign(TAG, fake.pushed, MAIN)
    assert image_registry.published("web", RECIPE) == fake.pushed


REFUSED = [
    {"workflow": "ci-image.yml"},
    {"workflow": "container-images.yml@refs/heads/main/ci.yml"},
    {"ref": "refs/pull/1/merge"},
    {"ref": "refs/heads/main-2"},
    {"repository": "ThreeMonth03/another"},
    {"repository": "another/depositarAI"},
    {"digest": "sha256:" + "f" * 64},
]


@pytest.mark.parametrize("signer", REFUSED, ids=str)
def test_an_image_with_another_signature_counts_as_missing(
    fake, signer, capsys
):
    digest = fake.store(TAG, **signer)
    assert image_registry.published("web", RECIPE) is None
    assert f"didn't sign {digest}" in capsys.readouterr().err
    # One valid signature among others is enough.
    fake.sign(TAG, digest, {**MAIN, **signer}, MAIN)
    assert image_registry.published("web", RECIPE) == digest


def test_main_replaces_an_image_without_a_signature(fake, monkeypatch):
    fake.store_unsigned(TAG)
    monkeypatch.setattr(
        recipe_hash, "published_recipes", lambda: {"web": RECIPE}
    )
    with pytest.raises(ValueError, match="has not published web for"):
        image_registry.release_images()
    assert release_images.publish("web", RECIPE) == 0
    assert fake.changes == [("tag", IMAGE, TAG), ("push", TAG)]


def test_the_ci_image_has_a_workflow_of_its_own(fake):
    tag = f"ghcr.io/threemonth03/depositarai-ci:{RECIPE}"
    fake.store(tag)
    assert image_registry.published("ci", RECIPE) is None
    digest = fake.store(tag, workflow="ci-image.yml")
    assert image_registry.published("ci", RECIPE) == digest


def test_a_tag_that_moves_after_the_check_doesn_t_change_the_release(
    fake, monkeypatch
):
    monkeypatch.setattr(
        recipe_hash, "published_recipes", lambda: {"web": RECIPE}
    )
    signed = fake.store(TAG)
    fake.during_check = lambda: fake.store_unsigned(TAG, "c" * 64)
    release = image_registry.release_images()
    assert digest_of(fake.tags[TAG]) != signed
    assert release == {"web": f"{TAG}@{signed}"}
    with pytest.raises(ValueError, match="has not published web for"):
        image_registry.release_images()


def test_an_unreachable_key_server_is_not_a_missing_signature(fake):
    fake.store(TAG)
    fake.key_server = False
    with pytest.raises(subprocess.CalledProcessError):
        release_images.publish("web", RECIPE)
    assert fake.changes == []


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


def answered(text):
    stream = io.BytesIO(b"HTTP/1.1 200 OK\r\n" + text)
    response = HTTPResponse(Mock(makefile=lambda _mode: stream))
    response.begin()
    return response


@pytest.mark.parametrize(
    ("error", "line"),
    [
        (TimeoutError("private"), "ghcr.io didn't answer in time. Check"),
        (OSError("private"), "the lookup at ghcr.io failed."),
        # The registry answers, but without a token.
        (
            [answered(b'Content-Length: 14\r\n\r\n{"private": 1}')],
            "the lookup at ghcr.io failed.",
        ),
        (
            HTTPError("", 403, "", Message(), io.BytesIO(b"private")),
            "ghcr.io refused the request with HTTP 403.",
        ),
    ],
)
def test_a_registry_that_does_not_answer_gets_one_line(
    monkeypatch, error, line
):
    monkeypatch.setattr("urllib.request.urlopen", Mock(side_effect=error))
    monkeypatch.setattr(sys, "argv", ["image_registry.py"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(image_registry.__file__, run_name="__main__")
    message = str(stopped.value)
    assert message.startswith(f"Can't find the published images: {line}")
    assert "private" not in message


@pytest.mark.parametrize(
    "answer",
    [
        b"Content-Length: 9\r\n\r\n{}",
        b"Transfer-Encoding: chunked\r\n\r\n9\r\n{}",
    ],
    ids=["with a length", "in chunks"],
)
def test_a_truncated_answer_is_a_lost_connection(monkeypatch, answer):
    opened = Mock(return_value=answered(answer))
    monkeypatch.setattr(image_registry, "urlopen", opened)
    with pytest.raises(OSError, match="broken answer: IncompleteRead"):
        image_registry.fetch("token")


def test_an_existing_tag_is_not_written_again(fake):
    digest = fake.store(TAG)
    assert release_images.published("web", RECIPE) == digest
    assert release_images.publish("web", RECIPE) == 0
    assert fake.changes == []


@pytest.mark.parametrize("recorded", ["d" * 64, None])
def test_main_replaces_an_image_of_another_recipe(fake, recorded, capsys):
    fake.store(TAG, recorded)
    assert image_registry.published("web", RECIPE) is None
    assert "another recipe" in capsys.readouterr().err
    assert release_images.publish("web", RECIPE) == 0
    assert fake.changes == [("tag", IMAGE, TAG), ("push", TAG)]


def test_a_configuration_with_another_digest_is_not_read(fake):
    fake.store(TAG)
    config = json.loads(fake.tags[TAG])["config"]["digest"]
    fake.blobs[config] += b" "
    with pytest.raises(ValueError, match=f"other content for {config}"):
        image_registry.published("web", RECIPE)


BUNDLE = {"artifactType": image_registry.BUNDLE}


@pytest.mark.parametrize(
    "index",
    [
        [],
        {},
        {"manifests": None},
        {"manifests": 1},
        *(
            {"manifests": [row]}
            for row in (
                "text",
                None,
                BUNDLE,
                {**BUNDLE, "digest": None},
                {**BUNDLE, "digest": RECIPE},
                {**BUNDLE, "digest": "sha256:" + "e" * 64},
            )
        ),
    ],
    ids=str,
)
def test_a_list_that_is_malformed_counts_as_no_signature(fake, index):
    fake.list_signatures(TAG, fake.store_unsigned(TAG), index)
    assert image_registry.published("web", RECIPE) is None
    assert release_images.publish("web", RECIPE) == 0
    assert fake.changes == [("tag", IMAGE, TAG), ("push", TAG)]


def test_a_malformed_entry_doesn_t_hide_a_valid_signature(fake, monkeypatch):
    monkeypatch.setattr(image_registry, "MAX_BYTES", 50_000)
    digest = fake.store(TAG)
    name = f"{TAG.rpartition(':')[0]}:{digest.replace(':', '-')}"
    [*_, signed] = json.loads(fake.tags[name])["manifests"]
    blob = fake.store_blob({"another": "document"})
    large = fake.store_blob("x" * 50_000)
    nested = "[" * 20_000 + "]" * 20_000
    fake.blobs[digest_of(nested.encode())] = nested.encode()
    rows = [
        fake.entry(TAG, statement)
        for statement in (
            [],
            {"layers": []},
            {"layers": [{"digest": blob}] * 2},
            {"layers": [{"digest": blob}]},
            {"layers": [{"digest": large}]},
            {"layers": [{"digest": "sha256:" + "e" * 64}]},
            {"layers": [{"digest": digest_of(nested.encode())}]},
        )
    ]
    fake.list_signatures(TAG, digest, {"manifests": rows})
    assert image_registry.published("web", RECIPE) is None
    fake.list_signatures(TAG, digest, {"manifests": [*rows, signed]})
    assert image_registry.published("web", RECIPE) == digest


def test_a_registry_error_is_not_a_missing_signature(fake):
    fake.store(TAG)
    fake.refusals["blobs"] = (500, b"try again")
    with pytest.raises(image_registry.RegistryError, match="500"):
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


@pytest.mark.parametrize("part", ["token", "configuration"])
def test_only_the_manifest_request_can_find_a_tag_missing(fake, part):
    fake.store(TAG)
    if part == "token":
        fake.refusals[part] = MISSING
    else:
        del fake.blobs[json.loads(fake.tags[TAG])["config"]["digest"]]
    with pytest.raises(image_registry.RegistryError, match="unknown"):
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
