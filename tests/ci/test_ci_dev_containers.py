"""Check how `make ci-dev` runs the checks that need Docker."""

import json
import re
import unittest
from pathlib import Path

import pytest

from scripts.ci import ci_dev_containers, ci_image_dev, ci_image_scope
from scripts.ci.ci_job import manifest
from search.operations.shared.paths import repository_root
from tests.integration import network_fixture

ROOT = repository_root()
REVISION = {"base": "a" * 40, "commit": "b" * 40, "event": "pull_request"}
JOBS = manifest(ROOT)
OUTPUT = re.compile(r"(steps|needs)\.([\w-]+)\.outputs\.(\w+)")
RENAMED = {**JOBS["core-api"], "step": "Renamed"}
CONTAINER_CHECKS = {
    name: job
    for name, job in JOBS.items()
    if job["container"] and "hosted" not in job
}


@pytest.fixture(scope="module")
def checks():
    """Expand each container check for the full image inventory."""
    images = ci_image_scope.container_inventory.inventory()
    checks = ci_image_scope.selected_checks(
        {**CONTAINER_CHECKS, "lint": JOBS["lint"]},
        {"ci": True, "container-images": True},
        {"workflow": True, "website": True},
        ci_image_scope.image_scopes(images),
    )
    for check in checks.values():
        check["hosted_env"] = ci_image_scope.hosted_env(ROOT, check)
    return checks


def test_every_hosted_variable_has_a_local_value(checks, tmp_path):
    values = {}
    for name in checks.keys() - {"lint"}:
        temp = ci_dev_containers.workspace(tmp_path, checks[name])
        (temp / "outputs").write_text("name=builder\nids=one two\nattempt=1\n")
        values[name] = ci_dev_containers.hosted_values(
            checks[name], temp, REVISION
        )
        assert not any("${{" in value for value in values[name].values()), name
    browser = values["private-website-browser"]
    assert browser["CI_WEB_VISUAL_BASE"] == REVISION["base"]
    assert values["scan-build-web"]["IMAGE_NAME"] == "web"
    assert values["scan-build-web"]["IMAGE_PIN"] == ""


def test_every_hosted_output_comes_from_a_needed_check(checks):
    """A wrong step ID would only read as an empty value."""
    for check in checks.values():
        path = ROOT / f".github/workflows/{check['workflow']}.yml"
        jobs = ci_image_scope.workflow(path)["jobs"]
        env = str(check["hosted_env"])
        for source, producer, field in OUTPUT.findall(env):
            job = jobs[check["job"] if source == "steps" else producer]
            step_id = producer
            if source == "needs":
                ((_, step_id, _),) = OUTPUT.findall(job["outputs"][field])
            (step,) = [row for row in job["steps"] if row.get("id") == step_id]
            assert step["name"] in {JOBS[n]["step"] for n in check["needs"]}


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"A": "${{ secrets.B }}"}, "no local value for secrets.B"),
        ({"A": "${{ matrix.name }}"}, "no local value for matrix.name"),
        (ci_image_scope.hosted_env(ROOT, RENAMED), "has no step 'Renamed'"),
    ],
)
def test_an_unknown_hosted_value_fails_the_check(tmp_path, env, message):
    check = {**RENAMED, "hosted_env": env}
    with pytest.raises(ValueError, match=message):
        ci_dev_containers.hosted_values(check, tmp_path, REVISION)


@pytest.fixture
def run_lanes(checks, tmp_path, monkeypatch):
    """Run the lanes on a real checkout, but replace each container."""
    git = ci_image_dev.git
    checkout = tmp_path / "ci-fixture/source"
    checkout.mkdir(parents=True)
    git(checkout, "init", "--quiet")
    identity = ("-c", "user.name=CI", "-c", "user.email=ci@example.test")
    git(checkout, *identity, "commit", "-q", "--allow-empty", "-m", "fixture")
    started = {}

    def container_command(source, *arguments, socket, extra_env, **_options):
        lane = arguments[3]
        started[lane] = (source, socket, extra_env)
        directory = Path(extra_env["CI_INVOCATION_DIR"])
        name = checks.get(lane, {}).get("id", lane)
        (directory / f"{name}.json").write_text(json.dumps({"argv": [name]}))
        if socket:
            # Later lanes read these. Never truncate what they may be reading.
            with Path(extra_env["GITHUB_OUTPUT"]).open("a") as output:
                output.write("name=builder\nids=one\nattempt=1\n")
        return ["true"]

    selection = {
        "checks": checks,
        "accounts": {"passwd": "", "group": ""},
        "cpu_affinity": [0, 1, 2, 3],
    }
    durations = ROOT / ci_image_dev.LANE_DURATIONS
    monkeypatch.setattr(ci_image_dev, "LANE_DURATIONS", durations)
    monkeypatch.setattr(ci_image_dev, "select", lambda *_: selection)
    monkeypatch.setattr(ci_image_dev, "container_command", container_command)
    # A check cannot write to the real directory.
    monkeypatch.setattr(ci_image_dev, "TEMP_ROOT", tmp_path)

    def run():
        report = dict(REVISION)
        paths = (checkout, tmp_path, checkout.parent)
        status = ci_image_dev.run_lanes(*paths, "image", report, tmp_path)
        return status, report["lanes"], started

    return run


@pytest.mark.parametrize("value", ["", "0", "true"])
def test_docker_checks_stay_hosted_without_the_variable(
    checks, run_lanes, monkeypatch, capsys, value
):
    monkeypatch.setenv("CI_DEV_DOCKER", value)
    status, lanes, started = run_lanes()
    assert status == 0
    assert started.keys() == {"network-probe", "lint"}
    assert all(socket is None for _, socket, _ in started.values())
    output = capsys.readouterr().out
    for name in checks.keys() - {"lint"}:
        assert name in output
        assert lanes[name]["result"] == "hosted"
        assert "set CI_DEV_DOCKER=1" in lanes[name]["reason"]


def test_the_variable_runs_every_docker_check(checks, run_lanes, monkeypatch):
    monkeypatch.setenv("CI_DEV_DOCKER", "1")
    status, lanes, started = run_lanes()
    assert status == 0
    assert started.keys() == {"network-probe", *checks}
    for name, check in checks.items():
        assert lanes[name]["result"] == "pass", name
        assert lanes[name]["invocation"]["argv"] == [check.get("id", name)]
        assert (started[name][1] is None) is (name == "lint")
    source = {name: row[0] for name, row in started.items()}
    assert source["core-api"] != source["lint"]
    extractor = "resource-extractor"
    assert (
        source[f"scan-extractor-{extractor}"]
        == source[f"scan-build-{extractor}"]
    )
    assert source["scan-build-web"] != source["scan-build-web-nginx"]
    website = {name for name in source if name.startswith("private-website-")}
    assert len({source[name] for name in website}) == len(website)
    temporary = Path(started["core-api"][2]["TMPDIR"])
    # nginx refuses a socket path of more than 107 bytes. A test adds 87.
    assert len(f"/var/tmp/{temporary.name}/") + 87 <= 107
    assert not temporary.exists()


def test_a_setup_runs_again_when_docker_networks_change():
    class Fixture(unittest.TestCase):
        @classmethod
        @network_fixture.retry_networks
        def setUpClass(cls):
            cls.addClassCleanup(removed.append, len(errors))
            if errors:
                raise AssertionError(errors.pop())

    errors, removed = ["Pool overlaps with x", "network aa not found"], []
    Fixture.addClassCleanup(removed.append, "images")
    Fixture.setUpClass()
    assert removed == [2, 1]
    Fixture.doClassCleanups()
    assert removed == [2, 1, 0, "images"]
    errors.append("cannot start")
    with pytest.raises(AssertionError, match="cannot start"):
        Fixture.setUpClass()
