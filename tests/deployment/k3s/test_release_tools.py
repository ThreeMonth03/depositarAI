"""Install the programs of a release only when their pins change."""

import os
import shutil
import subprocess

import pytest

from depositarai.operations.shared.paths import repository_root

SCRIPT = "scripts/operations/k3s-release-tools.sh"
PINS = (
    "dependencies/pyproject.toml",
    "dependencies/uv.lock",
    "scripts/ci/install/tools.env",
    "scripts/ci/install/packages.sh",
    "scripts/ci/install/install-tool.sh",
    "scripts/ci/install/install-common.sh",
)
INSTALLERS = {
    # The stand-in for uv names the Python that it would install.
    "install-tool.sh": 'mkdir -p "$2" && ln -s "$(type -P echo)" "$2/$1"',
    "packages.sh": 'mkdir -p "$1/$2/bin"',
}
# First uv, then its packages, then Helm and gh.
INSTALLED = [*INSTALLERS, "install-tool.sh", "install-tool.sh"]


@pytest.fixture
def install(tmp_path):
    checkout, state = tmp_path / "checkout", tmp_path / "state"
    for name in (*PINS, SCRIPT):
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(repository_root() / name, checkout / name)
    log = tmp_path / "installers.log"
    for name, body in INSTALLERS.items():
        (checkout / "scripts/ci/install" / name).write_text(
            f'echo {name} >>"{log}"\n{body}\n'
        )

    scratch = tmp_path / "scratch"
    scratch.mkdir()

    def install():
        log.write_text("")
        command = ("bash", SCRIPT, state)
        try:
            subprocess.run(
                command,
                cwd=checkout,
                env={**os.environ, "TMPDIR": str(scratch)},
                check=True,
                timeout=30,
            )
        finally:
            assert not list(scratch.iterdir())
        return log.read_text().splitlines()

    return install, checkout, state


def test_the_tools_are_installed_once_for_the_same_pins(install):
    run, _, state = install
    assert run() == INSTALLED
    assert {path.name for path in (state / "tools/bin").iterdir()} == {
        "helm",
        "gh",
    }
    assert run() == []


@pytest.mark.parametrize("path", (*PINS, SCRIPT))
def test_a_changed_pin_or_installer_installs_the_tools_again(install, path):
    run, checkout, _ = install
    run()
    with (checkout / path).open("a") as changed:
        changed.write("# changed\n")
    assert run() == INSTALLED


@pytest.mark.parametrize("failing", INSTALLERS)
def test_the_old_tools_stay_until_the_new_ones_are_complete(install, failing):
    run, checkout, state = install
    run()
    (state / "tools/bin/old").touch()
    installer = checkout / "scripts/ci/install" / failing
    working = installer.read_text()
    with (checkout / "scripts/ci/install/tools.env").open("a") as pins:
        pins.write("helm_version=0\n")
    installer.write_text("exit 1\n")
    with pytest.raises(subprocess.CalledProcessError):
        run()
    assert {path.name for path in (state / "tools/bin").iterdir()} == {
        "helm",
        "gh",
        "old",
    }
    installer.write_text(working)
    assert run() == INSTALLED
    assert not (state / "tools/bin/old").exists()
    # The link and the folder of the new tools are all that remains.
    assert len(list(state.iterdir())) == 2
    assert run() == []
