"""Test the offline step shell and its socket filter."""

import ctypes
import os
import runpy
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci import offline
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit
ROOT = repository_root()
PROBE = Path(__file__).with_name("fixtures") / "socket_probe.py"
SOCKET_SYSCALL = 41
CONTEXT = 0x5EC
CALLS = [
    "seccomp_init",
    "seccomp_syscall_resolve_name",
    "seccomp_rule_add_array",
    "seccomp_load",
    "seccomp_release",
]


class FakeFunction:
    def __init__(self, name, result, calls):
        self.name, self.result, self.calls = name, result, calls

    def __call__(self, *args):
        self.calls.append((self.name, args))
        return self.result


class FakeSeccomp:
    """Record libseccomp calls without loading a filter into pytest."""

    def __init__(self):
        self.calls = []
        results = {
            "seccomp_init": CONTEXT,
            "seccomp_syscall_resolve_name": SOCKET_SYSCALL,
            "seccomp_rule_add_array": 0,
            "seccomp_load": 0,
            "seccomp_release": None,
        }
        for name, result in results.items():
            setattr(self, name, FakeFunction(name, result, self.calls))

    def names(self):
        return [name for name, _ in self.calls]


@pytest.fixture
def seccomp(monkeypatch):
    library, names = FakeSeccomp(), set()

    def load(name):
        names.add(name)
        return library

    monkeypatch.setattr(ctypes, "CDLL", load)
    yield library
    assert names <= {"libseccomp.so.2"}


def run_offline(*command, **env):
    return subprocess.run(
        [sys.executable, "-B", "-m", "scripts.ci.offline", *command],
        cwd=ROOT,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_filter_denies_every_socket_family_except_unix(seccomp):
    offline.restrict_sockets()
    assert seccomp.names() == CALLS
    calls = dict(seccomp.calls)
    assert calls["seccomp_init"] == (offline.ALLOW,)
    assert calls["seccomp_syscall_resolve_name"] == (b"socket",)
    context, action, syscall, count, rule = calls["seccomp_rule_add_array"]
    assert (context, action, syscall, count) == (
        CONTEXT,
        offline.DENY,
        SOCKET_SYSCALL,
        1,
    )
    comparison = rule._obj
    assert (comparison.argument, comparison.operator, comparison.value) == (
        0,
        offline.NOT_EQUAL,
        socket.AF_UNIX,
    )
    assert calls["seccomp_load"] == (CONTEXT,)
    assert calls["seccomp_release"] == (CONTEXT,)
    # A truncated context pointer would load a filter for the wrong object.
    assert seccomp.seccomp_init.restype is ctypes.c_void_p


@pytest.mark.parametrize(
    ("failure", "message", "names"),
    [
        ({"seccomp_init": None}, "initialize", CALLS[:1]),
        # A rejected rule skips loading but still releases the context.
        ({"seccomp_rule_add_array": -22}, "load", [*CALLS[:3], CALLS[4]]),
        ({"seccomp_load": -1}, "load", CALLS),
    ],
)
def test_filter_failures_raise_and_release_the_context(
    seccomp, failure, message, names
):
    for name, result in failure.items():
        getattr(seccomp, name).result = result
    with pytest.raises(RuntimeError, match=f"Could not {message}"):
        offline.restrict_sockets()
    assert seccomp.names() == names


def test_main_filters_before_replacing_the_process(seccomp, monkeypatch):
    executed = []

    def execvp(file, args):
        assert "seccomp_load" in seccomp.names()
        executed.append((file, args))

    monkeypatch.setattr(os, "execvp", execvp)
    offline.main(["bash", "step.sh"])
    assert executed == [("bash", ["bash", "step.sh"])]


def test_main_does_not_run_the_command_without_a_filter(seccomp, monkeypatch):
    seccomp.seccomp_load.result = -1
    monkeypatch.setattr(os, "execvp", pytest.fail)
    with pytest.raises(RuntimeError, match="Could not load"):
        offline.main(["bash", "step.sh"])


@pytest.mark.usefixtures("seccomp")
def test_main_reports_a_command_that_cannot_start(monkeypatch):
    def execvp(file, _args):
        raise FileNotFoundError(2, "No such file or directory", file)

    monkeypatch.setattr(os, "execvp", execvp)
    with pytest.raises(SystemExit) as raised:
        offline.main(["missing-step-shell"])
    assert raised.value.code == (
        "offline: cannot run missing-step-shell: No such file or directory"
    )


def test_main_requires_a_command(seccomp, capsys):
    with pytest.raises(SystemExit) as raised:
        offline.main([])
    assert raised.value.code == 2
    assert capsys.readouterr().err == offline.USAGE + "\n"
    assert seccomp.calls == []


def test_module_entry_passes_its_arguments(seccomp, monkeypatch):
    executed = []
    monkeypatch.setattr(os, "execvp", lambda *call: executed.append(call))
    monkeypatch.setattr(sys, "argv", ["offline.py", "bash", "-e", "step.sh"])
    runpy.run_path(offline.__file__, run_name="__main__")
    assert executed == [("bash", ["bash", "-e", "step.sh"])]
    assert "seccomp_load" in seccomp.names()


def test_wrapped_commands_lose_internet_sockets_and_keep_the_rest():
    probe = [sys.executable, "-B", str(PROBE)]
    unfiltered = subprocess.run(
        [*probe, "AF_UNIX", "AF_INET"],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    assert unfiltered.stdout.splitlines()[:2] == [
        "AF_UNIX allowed",
        "AF_INET allowed",
    ]
    # The filter survives exec into Bash and the processes it starts.
    result = run_offline(
        "bash",
        "-c",
        '"$@"; exit 7',
        "bash",
        *probe,
        "AF_UNIX",
        "AF_INET",
        "AF_INET6",
        OFFLINE_PROBE_MARKER="kept",
    )
    assert result.returncode == 7, result.stderr
    assert result.stdout.splitlines() == [
        "AF_UNIX allowed",
        "AF_INET EPERM",
        "AF_INET6 EPERM",
        "marker kept",
    ]


@pytest.mark.parametrize(
    ("command", "status", "message"),
    [
        ((), 2, offline.USAGE),
        (
            ("depositarai-missing-step-shell",),
            1,
            "offline: cannot run depositarai-missing-step-shell",
        ),
        (("bash", "-c", "exit 0"), 0, ""),
        (("bash", "-c", "exit 3"), 3, ""),
    ],
)
def test_module_exit_status(command, status, message):
    result = run_offline(*command)
    assert result.returncode == status
    assert message in result.stderr
