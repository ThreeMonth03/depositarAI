"""An invented server answers here. No test starts Ollama."""

import json
from pathlib import Path

import pytest

from depositarai.api.shared.stage_contract import MAX_FORMS
from depositarai.catalog import embedding
from depositarai.operations.catalog import writer
from depositarai.operations.deployment.release import units
from depositarai.operations.evaluation import vectors
from depositarai.transport.http import HTTPResponse, UrllibTransport

ADDRESS = "http://embedding.test:11434"


class Server:
    def __init__(self, version="1.2.3", digest=embedding.MODEL_DIGEST):
        self.version = version
        self.digest = digest
        self.requests = []
        self.change = lambda reply: None

    def send(self, request, *, timeout, max_bytes):
        route = request.url.removeprefix(ADDRESS)
        if route == "/api/version":
            reply = {"version": self.version}
        elif route == "/api/tags":
            row = {"name": embedding.MODEL, "digest": self.digest}
            reply = {"models": [row]}
        else:
            assert route == "/api/embed"
            payload = json.loads(request.body)
            self.requests.append(payload)
            count = len(payload["input"])
            reply = {
                "model": embedding.MODEL,
                "embeddings": [[1.0] + [0.0] * 767 for _ in range(count)],
            }
            self.change(reply)
        return HTTPResponse(200, (), json.dumps(reply).encode(), request.url)


def record(monkeypatch, server, path, image):
    monkeypatch.setattr(UrllibTransport, "send", server.send)
    digest = "sha256:" + image * 64
    return vectors.main(
        ["record", "--address", ADDRESS, "--image-digest", digest, str(path)]
    )


def compare(*paths):
    return vectors.main(["compare", *map(str, paths)])


@pytest.fixture
def runs(tmp_path, monkeypatch):
    old, new = tmp_path / "old", tmp_path / "new"
    assert record(monkeypatch, Server(), old, "a") == 0
    assert record(monkeypatch, Server("1.2.4"), new, "b") == 0
    return old, new, tmp_path / "result"


def read(path: Path):
    return json.loads(path.read_bytes())


def edit(path: Path, change):
    data = read(path)
    change(data)
    path.write_text(json.dumps(data))


def test_the_requests_are_those_of_the_search_and_of_the_refresh(
    tmp_path, monkeypatch
):
    server = Server()
    path = tmp_path / "run"
    assert record(monkeypatch, server, path, "a") == 0
    texts = [text for r in server.requests for text in r["input"]]
    assert texts == read(path)["texts"]
    alone = [r["input"][0] for r in server.requests if len(r["input"]) == 1]
    assert set(alone) == set(texts)
    sizes = {True: [], False: []}
    for request in server.requests:
        group = request["input"]
        expected = (
            embedding.request_payload(group, truncate=True)
            if request["truncate"]
            else embedding.query_payload(group)
        )
        assert request == expected
        sizes[request["truncate"]].append(len(group))
    # The search asks for up to four forms of one question at once.
    questions = len(vectors.QUESTIONS)
    assert sizes[False] == (
        [1] * questions
        + [2] * (questions // 2)
        + [3] * (questions // 3)
        + [4] * (questions // 4)
    )
    assert max(sizes[False]) == MAX_FORMS
    assert {1, writer.INPUTS_PER_REQUEST} <= set(sizes[True])
    # A night can fill a request with long parts, which takes the longest.
    [full] = [
        r["input"]
        for r in server.requests
        if len(r["input"]) == writer.INPUTS_PER_REQUEST
    ]
    assert all(len(text) > 600 for text in full)


@pytest.mark.parametrize("size", [2, 3, 4])
def test_a_change_in_one_size_of_group_is_noticed(
    runs, monkeypatch, capsys, size
):
    old, new, result = runs
    new.unlink()
    server = Server("1.2.4")

    def change(reply):
        payload = server.requests[-1]
        if len(payload["input"]) == size and not payload["truncate"]:
            reply["embeddings"][-1][:2] = [0.0, 1.0]

    server.change = change
    assert record(monkeypatch, server, new, "b") == 0
    assert compare(old, new, result) == 1
    report = json.loads(capsys.readouterr().out.splitlines()[-2])
    assert report["alone"] is False
    assert not result.exists()


def test_the_refresh_builds_the_same_requests(tmp_path, monkeypatch):
    """The program and the nightly refresh share the grouping."""
    server = Server()
    assert record(monkeypatch, server, tmp_path / "run", "a") == 0
    _, documents = vectors.inputs()
    asked = []

    def request(route, payload):
        if payload is None:
            row = {"name": embedding.MODEL, "digest": embedding.MODEL_DIGEST}
            return {"models": [row]}
        asked.append(json.loads(json.dumps(payload)))
        rows = [[1.0] * 768 for _ in payload["input"]]
        return {"model": embedding.MODEL, "embeddings": rows}

    list(writer.SlotEmbedding(request)(documents))
    assert server.requests[-len(asked) :] == asked


@pytest.mark.parametrize(
    ("change", "status"), [(0, 0), (0.00001, 0), (0.0000101, 1)]
)
def test_only_a_pass_writes_the_result(runs, capsys, change, status):
    old, new, result = runs
    edit(new, lambda d: d["vectors"][-1].__setitem__(767, change))
    assert compare(*runs) == status
    line, sentence = capsys.readouterr().out.splitlines()[-2:]
    report = json.loads(line)
    assert report["max_difference"] == change
    assert report["min_cosine"] == pytest.approx(1)
    assert result.exists() is (status == 0)
    if status:
        assert report["text"] == read(new)["texts"][-1][:80]
        assert report["alone"] is False
        assert "Go back" in sentence
    else:
        assert read(result) == report
        assert report["new"]["version"] == "1.2.4"
        assert "vectors are the same" in sentence


def test_the_smallest_cosine_can_belong_to_another_text(runs, capsys):
    _, new, _ = runs

    def change(data):
        data["vectors"][0][0] = 2.0
        data["vectors"][1][:2] = [0.6, 0.8]

    edit(new, change)
    assert compare(*runs) == 1
    report = json.loads(capsys.readouterr().out.splitlines()[-2])
    assert report["max_difference"] == 1
    assert report["alone"] is True
    assert report["min_cosine"] == pytest.approx(0.6)


def test_the_release_accepts_the_result(runs, monkeypatch):
    old, new, result = runs
    assert compare(*runs) == 0
    images = [read(path)["image_digest"] for path in (old, new)]
    binding = {"root": result.parent, "kubeconfig": "unused"}
    # The same result serves the release and the way back.
    record = result.parent / units.COMPARED
    record.write_text(images[0])
    for after in reversed(images):
        container = {"image": f"embedding@{after}"}
        live = {"spec": {"template": {"spec": {"containers": [container]}}}}
        monkeypatch.setattr(
            units, "_run", lambda *a, _=live, **kw: json.dumps(_).encode()
        )
        units.confirm_embedding_image(binding, result)
        assert record.read_text() == after


@pytest.mark.parametrize(
    "damage",
    [
        lambda d: d["texts"].pop(),
        lambda d: d["texts"].__setitem__(0, d["texts"][1]),
        lambda d: d["texts"].reverse(),
        lambda d: d["vectors"].pop(),
        lambda d: d["vectors"][0].pop(),
        lambda d: d["vectors"][0].__setitem__(0, float("nan")),
        lambda d: d["vectors"][0].__setitem__(0, 0),
        lambda d: d["vectors"][0].__setitem__(1, True),
        lambda d: d.update(version=""),
        lambda d: d.update(image_digest="b" * 64),
    ],
)
def test_a_damaged_recording_is_refused(runs, capsys, damage):
    _, new, result = runs
    edit(new, damage)
    assert compare(*runs) == 2
    assert "new isn't a whole recording" in capsys.readouterr().err
    assert not result.exists()


def test_a_file_that_ends_early_is_refused(runs, capsys):
    _, new, result = runs
    new.write_bytes(new.read_bytes()[:-10])
    assert compare(*runs) == 2
    assert "new isn't a whole recording" in capsys.readouterr().err
    assert not result.exists()


def test_two_images_and_one_model_are_required(runs, capsys):
    old, new, result = runs
    assert compare(old, old, result) == 2
    assert "same image" in capsys.readouterr().err
    edit(new, lambda d: d.update(model_digest=embedding.R07_MODEL_DIGEST))
    assert compare(*runs) == 2
    assert "different models" in capsys.readouterr().err
    assert not result.exists()


def test_an_image_can_change_without_the_version_of_ollama(runs):
    """An update of the system packages builds a new image too."""
    _, new, _ = runs
    edit(new, lambda d: d.update(version="1.2.3"))
    assert compare(*runs) == 0


@pytest.mark.parametrize(
    "change",
    [
        lambda reply: reply["embeddings"].pop(),
        lambda reply: reply["embeddings"][0].pop(),
        lambda reply: reply["embeddings"][0].__setitem__(0, float("nan")),
        lambda reply: reply.update(model="other"),
    ],
)
def test_a_wrong_reply_ends_the_recording(
    tmp_path, monkeypatch, capsys, change
):
    server, path = Server(), tmp_path / "run"
    server.change = change
    assert record(monkeypatch, server, path, "a") == 2
    assert f"No recording of {ADDRESS}" in capsys.readouterr().err
    assert not path.exists()


@pytest.mark.parametrize(
    "change", [{"version": "1.2.4"}, {"digest": embedding.R07_MODEL_DIGEST}]
)
def test_a_server_that_changes_ends_the_recording(
    tmp_path, monkeypatch, change
):
    server, path = Server(), tmp_path / "run"
    server.change = lambda reply: vars(server).update(change)
    assert record(monkeypatch, server, path, "a") == 2
    assert not path.exists()


def test_another_model_gets_no_question(tmp_path, monkeypatch):
    server = Server(digest="f" * 64)
    assert record(monkeypatch, server, tmp_path / "run", "a") == 2
    assert not server.requests


def test_a_site_with_r07_can_record_its_vectors(tmp_path, monkeypatch):
    server = Server(digest=embedding.R07_MODEL_DIGEST)
    path = tmp_path / "run"
    assert record(monkeypatch, server, path, "a") == 0
    recorded = json.loads(path.read_text())
    assert recorded["model_digest"] == embedding.R07_MODEL_DIGEST


def test_an_open_folder_stops_before_the_first_question(
    tmp_path, monkeypatch, capsys
):
    server = Server()
    tmp_path.chmod(0o755)
    assert record(monkeypatch, server, tmp_path / "run", "a") == 2
    assert "mode 0700" in capsys.readouterr().err
    assert not server.requests


@pytest.mark.parametrize(
    ("damage", "status"),
    [
        (lambda data: data["vectors"][0].__setitem__(1, 0.5), 1),
        (lambda data: data["vectors"].pop(), 2),
        (lambda data: data.update(image_digest="sha256:" + "a" * 64), 2),
    ],
)
def test_a_repeated_comparison_replaces_the_earlier_pass(runs, damage, status):
    _, new, result = runs
    assert compare(*runs) == 0
    assert compare(*runs) == 0
    assert result.exists()
    edit(new, damage)
    assert compare(*runs) == status
    assert not result.exists()


def test_only_a_result_can_be_replaced(runs, monkeypatch, capsys):
    """Nobody can record the old image again after the release."""
    old, new, result = runs
    before = old.read_bytes()
    assert compare(new, new, old) == 2
    assert "old isn't a result" in capsys.readouterr().err
    for text in ("before", "[]", "1"):
        result.write_text(text)
        assert compare(*runs) == 2
        assert "result isn't a result" in capsys.readouterr().err
        assert result.read_text() == text
    assert record(monkeypatch, Server(), old, "a") == 2
    assert "exists already" in capsys.readouterr().err
    assert old.read_bytes() == before
