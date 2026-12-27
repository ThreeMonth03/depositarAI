"""Exercise the operator examples with invented records and local files."""

import gzip
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from textwrap import dedent

from depositarai.trace.store import TraceStore
from tests.trace.fixtures import IDENTIFIER, event

GUIDE = Path("docs/guide/operations/visitor-data.md")
OPENING = GUIDE.with_name("open-to-visitors.md")
STUBS = Path(__file__).parent / "fixtures/visitor_guide_stubs.sh"
SESSION = "a" * 64
BROWSER = "b" * 32
UPSTREAM = "c" * 32
IDS = "|".join((SESSION, BROWSER, UPSTREAM))


def example(marker, page=GUIDE):
    for block in page.read_text().split("```")[1::2]:
        if marker in block:
            return dedent(block.split("\n", 1)[1])
    raise AssertionError(marker)


def run(script, **env):
    return subprocess.run(
        ["bash", "-c", script],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_both_ids_find_current_and_rotated_source_files(tmp_path):
    folder = tmp_path / "site_web"
    folder.mkdir()
    stamp = "2026-12-26T00:00:00Z"
    (folder / "0.log").write_text(
        f'{stamp} stderr F {{"request_id":"{BROWSER}"}}\n'
    )
    rotated = folder / "0.log.1.gz"
    with gzip.open(rotated, "wt") as stream:
        print(
            f'{stamp} stdout P {{"upstream_request_id":"{UPSTREAM[:12]}',
            file=stream,
        )
        print(f'{stamp} stdout F {UPSTREAM[12:]}"}}', file=stream)
    (folder / "1.log").write_text("unrelated")
    script = (
        example("join='/")
        .replace("sudo find", "find")
        .replace("/var/log/pods", ".")
    )
    script = f'cd "$root"\n{script}'
    options = {"root": str(tmp_path), "SITE_NAMESPACE": "site"}
    result = run(script, ids=IDS, **options)
    assert result.returncode == 0
    assert set(result.stdout.splitlines()) == {
        "./site_web/0.log",
        "./site_web/0.log.1.gz",
    }
    assert run(script, ids=".*", **options).returncode != 0
    assert run(script, ids="d" * 32, **options).stdout == ""


def test_only_a_closed_log_file_can_be_removed(tmp_path):
    script = example("sudo rm --").replace("sudo rm", "rm")
    for name, stays in (("0.log", True), ("0.log.20270120-080000", False)):
        file = tmp_path / name
        file.touch()
        result = run(script, file=str(file))
        assert result.returncode == 0
        assert file.exists() == stays
        assert ("still in use" in result.stdout) == stays
    assert run(script).returncode != 0


def test_the_made_up_log_shows_that_the_timer_deletes(tmp_path):
    logs, unit = tmp_path / "pods", "depositarai-k3s-expiry.service"
    for name in ("site_web", "other_pod"):
        (logs / name / "part").mkdir(parents=True)
        (logs / name / "part/0.log").touch()
    real = logs / "site_web/part/0.log.20200101-000000"
    real.write_text("kept")
    install = example("depositarai-k3s-expiry.{", OPENING)
    install = install.replace("cd ~/depositarAI", ":")
    script = 'sudo() { "$@"; }\nsystemctl() { :; }\n' + install
    result = run(
        script.replace("/etc/systemd/system", str(tmp_path)),
        SITE_NAMESPACE="site",
    )
    assert result.returncode == 0, result.stderr
    (command,) = re.findall(
        "^ExecStart=(.*)$", (tmp_path / unit).read_text(), re.MULTILINE
    )
    trial = example("2 days ago", OPENING)
    kept = r"0\.log\n0\.log\.20200101-000000\n"
    for start, listed in (
        (command, kept),
        ("false", ""),
        (":", kept + r"(0\.log\.20200101-\w{6}\n)+"),
    ):
        # The unit runs this without a shell, so quote each word again.
        start = shlex.join(shlex.split(start))
        script = f'sudo() {{ "$@"; }}\nsystemctl() {{ {start}; }}\n{trial}'
        result = run(
            script.replace("/var/log/pods", str(logs)), SITE_NAMESPACE="site"
        )
        assert (result.returncode == 0) == (start != "false"), result.stderr
        assert re.fullmatch(listed, result.stdout)
        assert real.read_text() == "kept"


def test_the_deletion_of_the_monitoring_can_fail(tmp_path):
    volumes = [tmp_path / name for name in ("qa volume", "access")]
    chunks = [volume / "chunks/fake/one/chunk" for volume in volumes]
    for chunk in chunks:
        chunk.parent.mkdir(parents=True)
        chunk.touch()
    env = {
        "HOME": str(tmp_path),
        "qa_volume": str(volumes[0]),
        "access_volume": str(volumes[1]),
    }

    def shown(marker, **changed):
        script = example(marker).replace("sudo ", "")
        return sorted(run(script, **(env | changed)).stdout.splitlines())

    note, look = "| tee ~/test-records", "<~/test-records"
    deleted = ["The test records are deleted."]
    assert shown(look) == []
    names = sorted(map(str, chunks))
    assert shown(note) == names
    # Neither a file with a new time nor another record passes for a deletion.
    assert shown(look) == names
    shutil.rmtree(chunks[0].parents[1])
    (chunks[1].parent / "new").touch()
    assert shown(look) == [str(chunks[1])]
    chunks[1].unlink()
    assert shown(look) == deleted
    assert shown(look, qa_volume="") == []
    assert shown(look, access_volume=str(tmp_path / "gone")) == []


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

    with ThreadingHTTPServer(("127.0.0.1", 0), Listener) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        script = example("--parallel").replace(
            ":18443", f":{server.server_port}"
        )
        result = run(
            f"known=()\n{script}",
            PUBLIC_ORIGIN="http://search.example.test",
            TEST_SERVER_CA="/dev/null",
        )
        server.shutdown()
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["40", "200", "260", "429"]
    assert len(set(asked)) == 300
    assert {host for host, _ in asked} == {"search.example.test"}


def test_a_gateway_link_missing_from_loki_is_visible_on_the_host(tmp_path):
    log = tmp_path / "0.log.1.gz"
    with gzip.open(log, "wt") as stream:
        stamp = "2026-12-26T00:00:00Z"
        print(f'{stamp} stdout P {{"request_id":"{BROWSER}",', file=stream)
        print(f"{stamp} stderr F unrelated", file=stream)
        print(
            f'{stamp} stdout F "upstream_request_id":"{UPSTREAM}"}}',
            file=stream,
        )
        print(
            f'{stamp} stderr F {{"request_id":"{BROWSER}",'
            f'"upstream_request_id":"{SESSION}"}}',
            file=stream,
        )
        print(
            json.dumps({"request_id": "d" * 32, "question": "private"}),
            file=stream,
        )
    join = example("join='/").split("[[", 1)[0]
    script = join + example("sudo gzip").replace("sudo gzip", "gzip")
    result = run(script, ids=BROWSER, file=str(log))
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        f"{BROWSER}\t{UPSTREAM}",
        f"{BROWSER}\t{SESSION}",
    ]


def test_the_front_machine_includes_stopped_containers_and_both_streams():
    script = example("docker logs").replace("docker ", "proxy_fixture ")
    result = run(
        STUBS.read_text() + script,
        container="stopped",
        ids=IDS,
        first=BROWSER,
        second=UPSTREAM,
    )
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["stopped", "2"]


def test_both_loki_requests_keep_the_complete_range_and_ids():
    script = re.sub(r"\bcurl\b", "http_fixture", example("write-out"))
    start = "2027-01-20T08:00:00Z"
    end = "2027-01-20T12:00:00Z"
    result = run(
        STUBS.read_text() + script, ids=IDS, from_utc=start, to_utc=end
    )
    assert result.returncode == 0
    args = result.stdout.splitlines()
    for port in (3100, 3101):
        assert f"http://127.0.0.1:{port}/loki/api/v1/delete" in args
    for field in (
        f'query={{job=~".+"}} |~ "{IDS}"',
        f"start={start}",
        f"end={end}",
        "POST",
    ):
        assert args.count(field) == 2


def test_only_the_own_deletion_can_prove_processing():
    script = re.sub(r"\bcurl\b", "http_reply", example("map(select(.query"))
    own = {
        "query": f'{{job=~".+"}} |~ "{IDS}"',
        "status": "received",
        "start_time": 0,
        "end_time": 21600,
    }
    other = {"query": '{job=~".+"} |~ "other"', "status": "processed"}

    def check(*jobs, second='echo "$jobs"', script=script):
        return run(
            STUBS.read_text() + script,
            ids=IDS,
            jobs=json.dumps(jobs),
            second=second,
            from_utc="1970-01-01T00:00:00Z",
            to_utc="1970-01-01T06:00:00Z",
        )

    def printed(*jobs):
        return check(*jobs).stdout.split()

    assert printed(other) == []
    assert printed(own, other) == []
    own["status"] = "processed"
    other["status"] = "received"
    assert printed(own, other) == ["processed", "processed"]
    for second in ("return 1", "return 0", 'echo "$jobs"; return 1'):
        result = check(own, second=second)
        assert result.returncode == 1
        assert result.stdout.split() == ["processed"]
    # Pasted into a terminal, a deletion that isn't processed must not end
    # the shell with the names set before.
    open_shell = f"{script}\necho open"
    result = check(own | {"status": "received"}, script=open_shell)
    assert result.stdout.split() == ["open"]
    for change in (
        {"start_time": 1},
        {"end_time": 21599},
        {"query": own["query"] + " | json"},
    ):
        result = check(own | change)
        assert result.returncode == 1
        assert not result.stdout


def test_loki_ports_and_processing_logs_are_paired():
    names = {"OBS_NAMESPACE": "metrics", "OBS_RELEASE": "sample"}
    for layer, port in (("qa", "3100"), ("access", "3101:3100")):
        script = example(f"obs-{layer}").replace("kubectl ", "echo ")
        result = run(script, **names)
        assert result.stdout.strip() == (
            f"--namespace metrics port-forward service/sample-obs-{layer} "
            f"{port}"
        )
    logs = example("marked as processed").replace("kubectl ", "log_fixture ")
    result = run(STUBS.read_text() + logs, **names)
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        f"--namespace metrics logs statefulset/sample-obs-{layer} "
        f"--container {layer} --since 48h marked as processed"
        for layer in ("qa", "access")
    ]


def test_reading_the_journal_uses_the_day_in_the_example():
    script = example("journalctl").replace("sudo journalctl", "journal")
    script = script.replace("python3", '"$python"')
    entry = {"at": "2027-01-19T12:00:00+00:00", "commit": "c" * 40}
    fixture = """journal() {
        printf '%s\n' "$line"
    }
    """
    result = run(
        fixture + script,
        python=sys.executable,
        line=json.dumps({"visitor_data": entry}),
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == entry


def test_the_shared_record_commands_leave_the_other_search(tmp_path):
    store = TraceStore(tmp_path)
    store.append(event())
    other = "f" * 32
    store.append(event(identifier=other))
    script = example("shared-searches delete").replace("python3", '"$python"')
    result = run(
        script,
        python=sys.executable,
        trace_root=str(tmp_path),
        record_id=IDENTIFIER,
    )
    assert result.returncode == 0
    before, deleted, after = map(json.loads, result.stdout.splitlines())
    assert before["sessions"][0]["shared_search_id"] == IDENTIFIER
    assert deleted["removed"]
    assert [row["shared_search_id"] for row in after["sessions"]] == [other]
