"""Run make test or make format on the working tree in the CI image."""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.ci.runner import ci_image, ci_image_dev

WEB_SPEC = "scripts/ci/web/web-spec.sh"
WEB_CONTRACT = "scripts/ci/web/web-contract.sh"
NGINX_SPEC = "web/tests/gateway.spec.ts"
PYTEST = "python3 -B -m pytest -q -n auto --maxprocesses=4 --dist loadgroup"


def selected_command(target: str) -> list[str]:
    if target == "format":
        return ["bash", "scripts/ci/source/format.sh"]
    chosen = []
    for name in shlex.split(os.environ.get("TESTS", "")) or ["tests"]:
        path, colon, rest = name.partition(":")
        # The parallel workers would only report that no tests ran.
        if not (ci_image.ROOT / path).exists():
            raise ValueError(f"{name} does not exist")
        test = os.path.normpath(path) + colon + rest
        chosen.append(test)
        if test.startswith(NGINX_SPEC):
            raise ValueError(
                f"{NGINX_SPEC} tests nginx in the built images. Where Docker "
                "is allowed, run CI_DEV_DOCKER=1 make ci-dev "
                "LANES=private-website-nginx"
            )
    specs = [test for test in chosen if test.startswith("web/tests")]
    if not specs:
        return [*PYTEST.split(), *chosen]
    if len(specs) < len(chosen):
        raise ValueError("run Python tests and browser specs separately")
    if specs == ["web/tests"]:
        return ["bash", WEB_SPEC]
    names = [spec.removeprefix("web/") for spec in specs]
    return ["bash", WEB_SPEC, *names]


def copy_pictures(folder: Path) -> None:
    """Keep the pictures of a run, because the next run deletes them."""
    results = ci_image.ROOT / "web/test-results"
    pictures = list(results.rglob("*.png"))
    for picture in pictures:
        copy = folder / picture.relative_to(results)
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(picture, copy)
    print(f"Pictures: {len(pictures)} in {folder}")


def run(command: list[str], packages: Path, image: str) -> int:
    with TemporaryDirectory(
        prefix="ci-run-", dir=ci_image_dev.TEMP_ROOT
    ) as name:
        scratch = Path(name)
        temporary = scratch / "tmp"
        (temporary / "home").mkdir(parents=True)
        argv = ci_image_dev.container_command(
            ci_image.ROOT,
            packages,
            scratch,
            image,
            "web-specs" if "/web/" in command[1] else "working-tree",
            command,
            temporary=temporary,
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
        command = selected_command(target)
        image = ci_image_dev.dev_image(ci_image.tag(ci_image.ROOT))
        packages = ci_image.locked_packages(ci_image.ROOT, image)
        status = run(command, packages, image)
        if target == "format" and status == 0:
            status = run(["bash", WEB_CONTRACT], packages, image)
        if WEB_SPEC in command and (folder := os.environ.get("SHOTS")):
            copy_pictures(Path(folder).resolve())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"make {target}: {error}", file=sys.stderr)
        return 1
    return status


if __name__ == "__main__":
    sys.exit(main())
