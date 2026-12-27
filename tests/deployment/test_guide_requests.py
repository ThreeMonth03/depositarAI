"""Send the requests of the operator examples to a server on this machine.

The tests of the k3s folder run without a network, also on this machine.
"""

from http.server import BaseHTTPRequestHandler

from tests.deployment.guide_examples import example, run
from tests.support.loopback import serve_loopback


def test_enough_requests_for_a_refusal_reach_the_listener():
    asked = []

    class Listener(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append((self.headers["Host"], self.path))
            self.send_response(200 if len(asked) <= 40 else 429)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_):
            pass

    server, cleanup = serve_loopback(Listener)
    script = example("--parallel").replace(":18443", f":{server.server_port}")
    result = run(
        f'{script}\necho "${{known[@]}}"',
        PUBLIC_ORIGIN="http://search.example.test",
        TEST_SERVER_CA="/dev/null",
        TEST_CLIENT_CRT="known.crt",
        TEST_CLIENT_KEY="known.key",
    )
    cleanup()
    assert result.returncode == 0, result.stderr
    # A new shell doesn't know the client from the page before.
    known = ["--cert", "known.crt", "--key", "known.key"]
    assert result.stdout.split() == ["40", "200", "260", "429", *known]
    assert len(set(asked)) == 300
    assert {host for host, _ in asked} == {"search.example.test"}
