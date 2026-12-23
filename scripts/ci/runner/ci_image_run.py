"""Run make test or make format on the working tree in the CI image.

They use the locked environment of make ci-dev. Its name contains a hash of
the lock files, so a changed lock file never meets an outdated environment.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.ci.runner import ci_cache, ci_image, ci_image_dev

PYTEST = "python3 -B -m pytest -q -n auto --maxprocesses=4 --dist loadgroup"


def selected_command(target: str) -> tuple[str, list[str]]:
    """Return the Python environment that CI uses for it, and the command."""
    if target == "format":
        return "lint", ["bash", "scripts/ci/source/python-lint.sh", "format"]
    tests = shlex.split(os.environ.get("TESTS", "")) or ["tests"]
    for test in tests:
        # The parallel workers would only report that no tests ran.
        if not (ci_image.ROOT / test.split("::")[0]).exists():
            raise ValueError(f"{test} does not exist")
    return "typecheck", [*PYTEST.split(), *tests]


def local_image(image_tag: str) -> str:
    """Ask the registry only for an image that this machine lacks."""
    pulled = f"{ci_image_dev.CI_REGISTRY}:{image_tag.split(':', 1)[1]}"
    return (
        ci_image.image_id(pulled)
        or ci_image.image_id(image_tag)
        or ci_image_dev.dev_image(image_tag)[0]
    )


def run(
    profile: str, command: list[str], environment: Path, image: str
) -> int:
    with TemporaryDirectory(
        prefix="ci-run-", dir=ci_image_dev.TEMP_ROOT
    ) as name:
        scratch = Path(name)
        temporary = scratch / "tmp"
        (temporary / "home").mkdir(parents=True)
        argv = ci_image_dev.container_command(
            ci_image.ROOT,
            environment,
            scratch,
            image,
            "working-tree",
            command,
            temporary=temporary,
            profile=profile,
            extra_env=ci_image_dev.CONTAINER_ENV,
            account_mounts=ci_image_dev.check_account_mounts(scratch, {}),
        )
        if sys.stdin.isatty() and sys.stdout.isatty():
            argv[2:2] = ["--interactive", "--tty"]
        return subprocess.call(argv)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="TESTS selects the tests that make test runs."
    )
    parser.add_argument("target", choices=("test", "format"))
    target = parser.parse_args().target
    ci_image_dev.stop_on_signals()
    try:
        profile, command = selected_command(target)
        image = local_image(ci_image.tag(ci_image.ROOT))
        with ci_image.provisioned_environment(
            ci_image.ROOT, ci_image.cache_dir(), image
        ) as environment:
            status = run(profile, command, environment, image)
            ci_cache.evict(environment)
            return status
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"make {target}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
