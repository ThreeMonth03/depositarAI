"""Exercise the operator examples with invented records and local files."""

import gzip
import json
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

from depositarai.trace.store import TraceStore
from tests.trace.fixtures import IDENTIFIER, event

GUIDE = Path("docs/guide/operations/visitor-data.md")
SESSION = "a" * 64
BROWSER = "b" * 32
UPSTREAM = "c" * 32
IDS = "|".join((SESSION, BROWSER, UPSTREAM))


def example(marker):
    for block in GUIDE.read_text().split("```")[1::2]:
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


def test_a_rollback_links_either_id_to_the_other(tmp_path):
    log = tmp_path / "events"
    rows = [
        {"request_id": BROWSER, "upstream_request_id": UPSTREAM},
        {"request_id": UPSTREAM, "question": "private"},
        {"request_id": "d" * 32, "upstream_request_id": "e" * 32},
    ]
    log.write_text("\n".join(map(json.dumps, rows)))
    for known in (BROWSER, UPSTREAM):
        result = run(example("jq -r --arg id"), known=known, lines=str(log))
        assert result.returncode == 0
        assert result.stdout == f"{BROWSER}\t{UPSTREAM}\n"


def test_both_ids_find_current_and_rotated_source_files(tmp_path):
    folder = tmp_path / "site_web"
    folder.mkdir()
    (folder / "0.log").write_text(f'{{"request_id":"{BROWSER}"}}')
    rotated = folder / "0.log.1.gz"
    with gzip.open(rotated, "wt") as stream:
        print(json.dumps({"upstream_request_id": UPSTREAM}), file=stream)
    (folder / "1.log").write_text("unrelated")
    script = (
        example("zgrep")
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


def test_the_front_machine_includes_stopped_containers_and_both_streams():
    script = example("docker logs").replace("docker ", "proxy_fixture ")
    fixture = """proxy_fixture() {
        if [[ $1 == ps ]]; then
            [[ $2 == --all ]] || exit 1
            echo stopped
        else
            [[ $2 == stopped ]] || exit 1
            echo "$first"
            echo "$second" >&2
        fi
    }
    """
    result = run(
        fixture + script,
        container="stopped",
        ids=IDS,
        first=BROWSER,
        second=UPSTREAM,
    )
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["stopped", "2"]


def test_both_loki_requests_keep_the_complete_range_and_ids():
    script = example("for port in").replace("curl ", "http_fixture ")
    fixture = """http_fixture() {
        printf '%s\\n' "$@"
    }
    """
    start = "2027-01-20T08:00:00Z"
    end = "2027-01-20T12:00:00Z"
    result = run(fixture + script, ids=IDS, from_utc=start, to_utc=end)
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


def test_loki_ports_and_processing_logs_are_paired():
    names = {"OBS_NAMESPACE": "metrics", "OBS_RELEASE": "sample"}
    for layer, port in (("qa", "3100"), ("access", "3101:3100")):
        script = example(f"obs-{layer}").replace("kubectl ", "echo ")
        result = run(script, **names)
        assert result.stdout.strip() == (
            f"--namespace metrics port-forward service/sample-obs-{layer} "
            f"{port}"
        )
    logs = example("marked as processed").replace("kubectl ", "fixture ")
    fixture = """fixture() {
        echo "$* marked as processed"
        echo unrelated
    }
    """
    result = run(fixture + logs, **names)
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
    script = example("search-traces delete").replace("python3", '"$python"')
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
