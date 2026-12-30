"""Run the command on a stand-in for the cluster and all downloads."""

import copy
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from depositarai import private_io
from depositarai.conditions.found_facts import FOLDER
from depositarai.operations.deployment.install import (
    inputs,
    run,
)
from depositarai.operations.deployment.release import (
    commands,
    preflight,
    settings,
)
from depositarai.operations.deployment.release import run as release
from depositarai.operations.shared import kubernetes_yaml
from tests.deployment.k3s.chart.render import (
    CHART,
    KUBERNETES_VERSION,
    assert_restricted,
    validate,
)
from tests.support.handbook import commands_under
from tests.support.png import make_png

from .stand_in_machine import (
    FORMS,
    OFF,
    OUTSIDE,
    RECORD,
    REFRESH,
    RELEASE,
    REVISION,
    as_new,
    installed,
    invoke,
    later,
    pods,
    refused,
    render,
    tree,
)


def test_the_guides_choose_the_latest_release(tmp_path):
    source = tmp_path / "source"
    env = {**os.environ, "HOME": str(tmp_path), "GIT_ALLOW_PROTOCOL": "file"}

    def git(*args: str):
        return subprocess.check_output(
            ["git", *args], cwd=source, env=env, text=True
        ).strip()

    source.mkdir()
    git("init", "-q", "-b", "main")
    git("config", "user.name", "tests")
    git("config", "user.email", "tests@example.invalid")
    git("commit", "-q", "--allow-empty", "-m", "first")
    first = git("rev-parse", "HEAD")
    install = commands_under("install.md", "Get the code and the tools")
    update = commands_under("update-the-site.md", "Get a new version")

    def follow(commands: str, home: Path = tmp_path):
        env["HOME"] = str(home)
        lines = commands.split("bash scripts/operations/", 1)[0]
        lines = lines.rstrip().removesuffix("&&")
        lines = re.sub(r"https://[^ ]+\.git", str(source), lines)
        subprocess.run(["bash", "-eu", "-c", lines], env=env, check=True)
        return git("-C", str(home / "depositarAI"), "rev-parse", "HEAD")

    assert follow(install) == follow(update) == first
    git("tag", "v0.9.0")
    git("commit", "-q", "--allow-empty", "-m", "release")
    git("tag", "-a", "v0.10.0", "-m", "release")
    release = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "later")
    git("tag", "v0.11.0-rc.1")
    other = tmp_path / "other"
    other.mkdir()
    assert follow(update) == follow(install, other) == release


def test_it_builds_the_index_before_the_site(machine, folder, file, tmp_path):
    out = installed(file)
    (scope, first, _), (_, second, last) = machine.releases
    assert scope == ["depositarai", "depositarai", ""]
    # The settings of the person come last, so they win.
    assert last == str(file)
    assert first["onlyIndex"] and "onlyIndex" not in second
    assert set(pods(render(tmp_path, first, file))) == {
        "opensearch-search",
        "filtered-embedding",
    }
    site = render(tmp_path, second, file)
    assert set(pods(site)) == {
        "conversation-api",
        "filtered-embedding",
        "opensearch-search",
        "resource-extractor",
        "session-redis",
        "web",
        "web-nginx",
    }
    # It mounts the catalog that belongs to the index.
    assert f"subPath: tmp9te8j_z/bundles/{RECORD['bundle_id']}" in site
    assert "port-forward --address=127.0.0.1" in out


def test_repeated_install_pins_the_same_pod_templates(machine, file, tmp_path):
    visitors = commands_under(
        "open-to-visitors.md", "Turn on the entry", "yaml"
    )
    values = yaml.safe_load(file.read_text()) | yaml.safe_load(visitors)
    values["entry"]["proxy"].update(
        clientFingerprints=["a" * 64], tls="office-tls"
    )
    values["images"]["frontMachineListener"] = RELEASE["images"][
        "frontMachineListener"
    ]
    file.with_name("mark.png").write_bytes(make_png(192, bytes(193 * 192)))
    values["page"]["logo"] = "mark.png"
    file.write_text(yaml.safe_dump(values))
    runner = release.Release("depositarai", "depositarai", "")
    work = tmp_path / "release"
    work.mkdir()
    (work / "installed.json").write_text("{}")
    images = work / "images.json"
    images.write_text(json.dumps({"images": RELEASE["images"]}))

    def render_release(*flags):
        status, out, err = invoke(file, *flags)
        assert (status, err) == (0, "")
        if flags:
            assert out.endswith("The site now uses the new edge-key.\n")
        options = (
            "--set-string",
            f"sourceRevision={REVISION}",
            "-f",
            file.parent.parent / "site/values.json",
            "-f",
            file,
            "-f",
            images,
        )
        settings.main("depositarai", str(work), *map(str, options))
        files = ("-f", work / "normalized.json", "-f", work / "settings.json")
        args = (
            "depositarai",
            str(CHART),
            "--kube-version",
            KUBERNETES_VERSION,
            *map(str, files),
        )
        rows = preflight.release_workloads(
            runner.helm("template", *args), runner.namespace
        )
        pins = runner.pin_input_checksums(commands._deployments(rows))
        final = runner.helm("template", *args, *pins)
        return {
            row["metadata"]["name"]: row["spec"]["template"]
            for row in preflight.release_workloads(final, runner.namespace)
            if row["kind"] in {"Deployment", "StatefulSet", "Job"}
        }

    def lookup(action, kind, name, *args, **kwargs):
        assert action == "get" and args[0] == "-o"
        row = machine.objects.get((kind, name), {})
        # A server-side apply can change metadata even on immutable objects.
        version = len(machine.changes) if row.get("immutable") else 1
        identity = f"{name} {version}"
        if ".immutable" in args[1] and row.get("immutable"):
            identity += " true"
        return identity.encode()

    with patch.object(runner, "kube", side_effect=lookup):
        before = render_release()
        assert {
            "office-origin",
            "public-edge",
            "conversation-api",
        } <= before.keys()
        assert render_release() == before
        for _ in range(2):
            after = render_release("--rotate", "edge-key")
            assert after["web"] != before["web"]
            assert after["public-edge"] != before["public-edge"]
            before = after


def test_the_chart_takes_what_the_command_makes(
    machine, folder, file, tmp_path
):
    installed(file)
    case = unittest.TestCase()
    for _, made, _ in machine.releases:
        text = render(tmp_path, made, file)
        result = validate(text)
        assert result.returncode == 0, result.stdout
        for pod in pods(text).values():
            assert_restricted(case, pod)
        assert not [word for word in OUTSIDE if word in text.lower()]
        # Every object that a Pod reads is there.
        known = machine.of_kind("configmap") | {"gateway", "sessions"}
        known |= {
            row["metadata"]["name"]
            for row in kubernetes_yaml.objects(text)
            if row["kind"] == "ConfigMap"
        }
        for volume in itertools.chain.from_iterable(
            pod.get("volumes", []) for pod in pods(text).values()
        ):
            if "secret" in volume:
                name = volume["secret"]["secretName"]
                assert name in machine.of_kind("secret")
            if not volume.get("configMap", {"optional": True}).get("optional"):
                assert volume["configMap"]["name"] in known


def test_each_volume_is_a_folder_that_stays(machine, folder, file, tmp_path):
    installed(file)
    made = machine.releases[-1][1]
    rows = [*kubernetes_yaml.objects(render(tmp_path, made, file))]
    volumes = [row for row in rows if row["kind"] == "PersistentVolume"]
    # Only the public entry counts the searches of each visitor.
    assert len(volumes) == len(inputs.VOLUMES) - 1
    for row in volumes:
        path = Path(row["spec"]["local"]["path"])
        assert path.parent == folder and path.is_dir()
        assert row["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
        notes = row["metadata"]["annotations"]
        assert notes["helm.sh/resource-policy"] == "keep"


def test_a_second_run_makes_nothing_again(machine, folder, file):
    installed(file)
    before = dict(machine.objects)
    made = machine.releases[-1][1]
    files = {
        path: path.read_bytes()
        for path in (folder / "private").rglob("*")
        if path.is_file() and path.name != "objects.json"
    }
    # Somebody withdrew a dataset in the meantime.
    for name in inputs.LISTS.values():
        before["configmap", name] = {"data": {"changed": "later"}}
    machine.objects = dict(before)
    machine.programs.clear()
    installed(file)
    assert machine.objects == before
    assert machine.releases[-1][1] == made and len(machine.releases) == 3
    assert all(path.read_bytes() == files[path] for path in files)
    assert not [
        words for words in machine.programs if "install-common" in words
    ]


def test_it_goes_on_after_a_failed_build(machine, folder, file):
    machine.fill.side_effect = KeyboardInterrupt
    status, _, err = invoke(file)
    assert status == 130
    assert err.startswith("\nThe same command goes on from here.\n")
    assert "step=install.catalog outcome=interrupted" in err.splitlines()[-1]
    machine.fill.side_effect = machine.build
    installed(file)
    only_index = [made.get("onlyIndex") for _, made, _ in machine.releases]
    assert only_index == [True, True, None]


def test_the_site_runs_on_if_the_next_one_cannot_start(machine, folder, file):
    installed(file)
    site = dict(machine.objects)
    as_new(machine)
    machine.unpublished = True
    with later(machine, 366):
        for _ in range(2):
            status, out, err = invoke(file)
            assert status == 1 and "the release failed" in err
            assert "Removing" not in out
    assert "uninstall" not in machine.changes and not machine.releases
    assert site.items() <= machine.objects.items()
    machine.unpublished = False
    with later(machine, 366):
        installed(file)
    assert "uninstall" in machine.changes


def test_the_old_site_stays_whole_until_the_new_one_runs(
    machine, folder, file
):
    installed(file)
    before = {
        key: row for key, row in machine.objects.items() if key[0] != "service"
    }
    machine.record = {**RECORD, "bundle_id": "9" * 64}
    machine.fails = True
    status, _, err = invoke(file)
    assert status == 1 and "the release failed. The lines above" in err
    assert before.items() <= machine.objects.items()
    machine.fails = False
    installed(file)
    names = machine.releases[-1][1]["inputs"]
    old = [name for kind, name in before if name.startswith("query")]
    assert not {names["queryBinding"], names["queryCredentials"]} & {*old}


def test_it_knows_the_catalog_that_the_site_searches(machine, file):
    installed(file)
    assert machine.fill.call_args.args[-1] is None
    machine.record = {**RECORD, "bundle_id": "9" * 64}
    installed(file)
    assert machine.fill.call_args.args[-1] == RECORD["bundle_id"]


def replay_commands(real):
    """Reuse deterministic command output only within one restart test."""
    results = {}

    def replay(words, **options):
        if words[:4] == ["helm", *run.SCOPE, "template"]:
            # The checkout is fixed. The options chart and value files
            # are temporary, so compare their content, not their names.
            chart = Path(words[5])
            files = ()
            if chart != CHART:
                files = tuple(
                    (path.relative_to(chart), path.read_bytes())
                    for path in sorted(chart.rglob("*"))
                    if path.is_file()
                )
            arguments = tuple(
                (flag, Path(value).read_bytes() if flag == "-f" else value)
                for flag, value in zip(words[6::2], words[7::2], strict=True)
            )
            key = (tuple(words[:5]), files, arguments)
        elif words == ["openssl", "x509", "-noout", "-enddate"]:
            key = (tuple(words), options["input"])
        else:
            return real(words, **options)
        if key not in results:
            results[key] = real(words, **options)
        return results[key]

    return replay


@pytest.mark.parametrize("rebuild", [False, True])
def test_it_goes_on_from_every_step(machine, folder, file, tmp_path, rebuild):
    """A run can end before each step: what is there then is enough."""
    machine.real = replay_commands(machine.real)
    states = []
    if rebuild:
        machine.objects["secret", "password-of-the-old-site"] = {}
        inputs.write(folder / "mark", "new")
    else:
        file.write_text(file.read_text().replace(OFF, REFRESH))

    def keep():
        copied = tmp_path / f"copy-{len(states)}"
        shutil.copytree(folder, copied)
        states.append((copied, copy.deepcopy((machine.objects, machine.helm))))

    # Each program and each file or folder that gets its place is a step.
    machine.before = keep
    rename, make = Path.rename, Path.mkdir

    def step(real):
        def wrapped(path, *args, **options):
            if folder in path.parents:
                keep()
            return real(path, *args, **options)

        return wrapped

    with (
        patch.object(Path, "rename", step(rename)),
        patch.object(Path, "mkdir", step(make)),
        patch.object(inputs, "write", side_effect=step(inputs.write)),
    ):
        installed(file)
    machine.before = lambda: None

    def kinds():
        return {(kind, name.split("-")[0]) for kind, name in machine.objects}

    expected, files, pending = kinds(), {*tree(folder)}, set()
    for copied, (objects, helm) in states:
        shutil.rmtree(folder)
        shutil.copytree(copied, folder)
        machine.objects, machine.helm = objects, helm
        pending.update(helm)
        installed(file)
        assert kinds() == expected and machine.helm[-1] == "deployed"
        assert {*tree(folder)} == files
    assert {"pending-install", "pending-upgrade"} <= pending


def test_the_cluster_must_be_this_machine(machine, file):
    [node] = machine.nodes
    machine.nodes = [node, node]
    assert "must be this one machine" in refused(file, machine)
    machine.nodes = [{"metadata": {}, "status": {"nodeInfo": {}}}]
    machine.nodes[0]["status"]["nodeInfo"]["machineID"] = "another"
    assert "must be this one machine" in refused(file, machine)


def test_install_ends_with_only_public_fields(machine, file):
    private = "private input with spaces"
    versions = {
        "git": REVISION,
        "k3s": "k3s version v1.36.7+k3s1 (01234567)\ngo version go1.26",
        "helm": "v3.21.4+gabc1234",
        "nvidia-smi": "24576\n8192",
    }
    with (
        patch.object(
            commands,
            "_probe",
            side_effect=lambda *a: versions[a[0]],
        ),
        patch.object(
            run.settings, "site_overrides", side_effect=ValueError(private)
        ),
    ):
        status, _, err = invoke(file)
    assert status == 1
    assert err.splitlines()[-1] == (
        f"depositarAI step=install.settings outcome=failed commit={REVISION} "
        "k3s=v1.36.7+k3s1 helm=v3.21.4 cards=2 MiB=24576,8192"
    )

    with (
        patch.object(commands, "_probe", return_value=private),
        patch.object(
            run.settings, "site_overrides", side_effect=ValueError(private)
        ),
    ):
        status, _, err = invoke(file)
    assert status == 1
    assert err.splitlines()[-1] == (
        "depositarAI step=install.settings outcome=failed commit=? "
        "k3s=? helm=? cards=? MiB=?"
    )


def test_two_runs_never_work_in_one_folder(machine, folder, file):
    # AI holds the other lock while it looks for missing entries.
    answers = folder / "cache" / FOLDER
    answers.mkdir(mode=0o700, parents=True)
    for path, reason in (
        (folder, "Another install or the nightly refresh works"),
        (answers, "find-facts works in this folder"),
    ):
        with private_io.locked_directory(path):
            assert reason in refused(file, machine)


def test_it_never_runs_as_root(machine, file):
    with patch.object(os, "getuid", return_value=0):
        assert "not as root" in refused(file, machine)


def test_another_site_starts_the_program_again(machine, file):
    """The modules read the site when they load."""
    with (
        patch.dict(os.environ, DEPOSITAR_SITE=""),
        patch.object(os, "execv", side_effect=SystemExit(0)) as again,
    ):
        assert invoke(file)[0] == 0
        site = json.loads(os.environ["DEPOSITAR_SITE"])
    given = yaml.safe_load(file.read_text())["site"]
    # The catalog stays the same under another title, so nobody needs it here.
    assert given == site
    [(program, words)] = [call.args for call in again.call_args_list]
    assert (program, words) == (sys.executable, [program, *sys.orig_argv[1:]])
    assert not machine.releases


def test_install_reports_the_checked_site(machine, file):
    out = installed(file)
    assert "Site: reachable" in out
    assert "Search: words, meaning" in out
    assert "Summary: off (models.reranker.enabled=false)" in out
    assert len(machine.questions) == FORMS
