"""Give a second version of the search the model replies of the first one."""

import json
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from depositarai.operations.evaluation import model_replay
from depositarai.transport.http import HTTPResponse

PROMPT = {"role": "system", "content": "Say what the\nmessage asks for."}
ASKED = {"messages": [PROMPT, {"role": "user", "content": "private question"}]}
ASK = json.dumps(ASKED).encode()
KIND = "/api/chat Say what the message asks for."


@pytest.fixture
def model():
    """Serve prepared replies: a status, a body, and how much of it is lost."""

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            server.asked.append((self.path, self.rfile.read(size)))
            status, body, lost = server.replies.pop(0)
            self.send_response(status)
            self.send_header("X-Model", "a")
            self.send_header("Content-Length", str(len(body) + lost))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Model)
    server.asked, server.replies = [], []
    thread = Thread(target=server.serve_forever)
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Run the program, send it these bodies, and press Ctrl+C."""
    original = model_replay.Server

    def run(mode, *model, bodies=()):
        replies = []

        class Server(original):
            def serve_forever(self):
                thread = Thread(target=super().serve_forever)
                thread.start()
                for body in bodies:
                    client = HTTPConnection(*self.server_address, timeout=30)
                    client.request("POST", "/api/chat", body)
                    reply = client.getresponse()
                    header = reply.getheader("X-Model")
                    replies.append((reply.status, header, reply.read()))
                    client.close()
                self.shutdown()
                thread.join()
                raise KeyboardInterrupt

        monkeypatch.setattr(model_replay, "Server", Server)
        file = str(tmp_path / "run")
        status = model_replay.main([mode, file, *model, "--port", "0"])
        printed = capsys.readouterr()
        assert "private" not in printed.out + printed.err
        return status, json.loads(printed.out), replies

    return run


def test_the_second_version_gets_the_replies_of_the_first(
    run, model, tmp_path
):
    address = f"http://127.0.0.1:{model.server_port}/v1"
    model.replies = [(200, b"private reply", 0), (200, b"other", 0)]
    status, counts, first = run("record", address, bodies=[ASK, ASK])
    assert model.asked == [("/v1/api/chat", ASK)]
    assert first == [(200, "a", b"private reply")] * 2
    assert (status, counts) == (
        0,
        {"new": 1, "replayed": 1, "failed": 0, "new_by_kind": {KIND: 1}},
    )
    recording = tmp_path / "run"
    assert recording.stat().st_mode & 0o777 == 0o600
    saved = recording.read_bytes()

    # Other datasets in the results make another request.
    changed = ASK.replace(b"question", b"results")
    status, counts, second = run("replay", bodies=[ASK, changed])
    assert second[0] == first[0] and second[1][0] == 409
    assert (status, counts) == (
        1,
        {"new": 1, "replayed": 1, "failed": 1, "new_by_kind": {KIND: 1}},
    )
    assert len(model.asked) == 1
    # Only this one goes to the model, and the recording stays as it is.
    status, counts, third = run("replay", address, bodies=[ASK, changed])
    assert third == [first[0], (200, "a", b"other")]
    assert (status, counts["new"], counts["replayed"]) == (0, 1, 1)
    assert model.asked[1:] == [("/v1/api/chat", changed)]
    assert recording.read_bytes() == saved


@pytest.mark.parametrize("broken", [(503, b"busy", 0), (200, b"cut", 5)])
def test_a_failed_reply_is_asked_again_and_never_recorded(run, model, broken):
    address = f"http://127.0.0.1:{model.server_port}"
    model.replies = [broken, (200, b"whole", 0)]
    status, counts, replies = run("record", address, bodies=[ASK, ASK])
    assert replies[0][0] in (502, 503) and replies[1][2] == b"whole"
    assert (status, counts["new"], counts["failed"]) == (1, 2, 1)
    assert run("replay", bodies=[ASK])[2] == replies[1:]


def test_a_recording_with_two_replies_to_one_request_is_refused():
    row = ["POST", "/v1/api/chat", "", []]
    rows = json.dumps([[*row, "YQ=="], [*row, "Yg=="]])
    with pytest.raises(ValueError, match="twice"):
        model_replay.decode(rows.encode())


def test_non_text_instructions_do_not_leave_a_pending_request():
    replay = model_replay.ModelReplay()
    body = b'{"messages":[{"role":"system","content":[]}]}'
    key = "POST", "/api/chat", body
    assert replay.ask(key).status == 409
    assert replay.report()["new_by_kind"] == {"/api/chat": 1}
    assert not replay.calls
    assert model_replay.decode(model_replay.encode(replay)) == {}


def test_an_unexpected_send_failure_wakes_waiters_and_allows_retry():
    class Model:
        def send(self, request, **_):
            if not pending:
                pending.append(replay.calls[key])
                raise RuntimeError("interrupted")
            return HTTPResponse(200, (), b"reply", request.url)

    key = "POST", "/rerank", b"{}"
    pending = []
    replay = model_replay.ModelReplay("http://model.test", Model())
    with pytest.raises(RuntimeError, match="interrupted"):
        replay.ask(key)
    assert pending[0].done()
    with pytest.raises(RuntimeError, match="interrupted"):
        pending[0].result()
    assert not replay.calls
    assert replay.ask(key).body == b"reply"


def test_the_same_request_at_the_same_time_asks_the_model_once():
    class Model:
        def send(self, request, **_):
            assert not pool_calls
            pool_calls.append(pool.submit(replay.ask, key))
            return HTTPResponse(200, (), b"reply", request.url)

    key = "POST", "/rerank", b"{}"
    pool_calls = []
    replay = model_replay.ModelReplay("http://model.test", Model())
    with ThreadPoolExecutor(1) as pool:
        assert replay.ask(key).body == b"reply"
        assert pool_calls[0].result().body == b"reply"
    assert replay.report()["new_by_kind"] == {"/rerank": 1}
    assert replay.counts["replayed"] == 1


def test_a_recording_is_complete_private_and_never_replaced(
    run, tmp_path, capsys
):
    file = tmp_path / "run"
    run("record", "http://model.test")
    with pytest.raises(SystemExit):
        run("record", "http://model.test")
    assert "exists already" in capsys.readouterr().err
    file.write_bytes(b'[["POST","/api/chat","e30="')
    with pytest.raises(SystemExit):
        run("replay")
    assert "cut off" in capsys.readouterr().err
    file.chmod(0o644)
    with pytest.raises(ValueError):
        run("replay")
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError):
        run("record", "http://model.test")
