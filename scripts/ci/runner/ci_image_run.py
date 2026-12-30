"""Run make test or make format on the working tree in the CI image."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.ci.runner import ci_image, ci_image_dev

WEB_SPEC = "scripts/ci/web/web-spec.sh"
WEB_CONTRACT = "scripts/ci/web/web-contract.sh"
NGINX_SPEC = "web/tests/gateway.spec.ts"
PYTEST = "python3 -B -m pytest -q --make-test"
PARALLEL = "-n auto --maxprocesses=4 --dist loadgroup"


def existing_tests(names: list[str]) -> list[str]:
    """Return the named tests with short paths, or say what can't run."""
    chosen = []
    for name in names:
        path, colon, rest = name.partition(":")
        # The parallel workers would only report that no tests ran.
        if not (ci_image.ROOT / path).exists():
            raise ValueError(f"{name} does not exist")
        chosen.append(os.path.normpath(path) + colon + rest)
        if chosen[-1].startswith(NGINX_SPEC):
            raise ValueError(
                f"{NGINX_SPEC} tests nginx in the built images. Where Docker "
                "is allowed, run CI_DEV_DOCKER=1 make ci-dev "
                "LANES=website-nginx"
            )
    return chosen


def selected_command(target: str) -> list[str]:
    if target == "format":
        return ["bash", "scripts/ci/source/format.sh"]
    names = shlex.split(os.environ.get("TESTS", "")) or ["tests"]
    # Several browser cases can share a line. A rerun also filters by title.
    grep = [names.pop()] if names[-1].startswith("--grep=") else []
    chosen = existing_tests(names)
    specs = [test for test in chosen if test.startswith("web/tests")]
    if not specs:
        if grep:
            raise ValueError("give a browser spec with --grep")
        # Starting workers takes longer than running one file.
        one_file = len(chosen) == 1 and chosen[0].split(":")[0].endswith(".py")
        workers = "-n 0" if one_file else PARALLEL
        return [*PYTEST.split(), *workers.split(), *chosen]
    if len(specs) < len(chosen):
        raise ValueError("run Python tests and browser specs separately")
    if specs == ["web/tests"] and not grep:
        return ["bash", WEB_SPEC]
    names = [spec.removeprefix("web/") for spec in specs]
    return ["bash", WEB_SPEC, *names, *grep]


def print_summary(report: dict) -> None:
    if report["failed"]:
        # Make expands dollars before the launcher splits the selectors.
        names = shlex.join(report["failed"]).replace("$", "$$")
        print("make test TESTS:=" + shlex.quote(names))
    reasons = Counter(report["skipped"])
    details = ", ".join(
        f"{count} {reason}" for reason, count in sorted(reasons.items())
    )
    suffix = f" ({details})" if details else ""
    print(f"Skipped: {len(report['skipped'])}{suffix}", flush=True)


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
        report = scratch / "test-report.json"
        env = {**ci_image_dev.CONTAINER_ENV, "MAKE_TEST_REPORT": str(report)}
        argv = ci_image_dev.container_command(
            ci_image.ROOT,
            packages,
            scratch,
            image,
            "web-specs"
            if command[1] in (WEB_SPEC, WEB_CONTRACT)
            else "working-tree",
            command,
            temporary=temporary,
            extra_env=env,
            account_mounts=ci_image_dev.check_account_mounts(scratch, {}),
        )
        if sys.stdin.isatty() and sys.stdout.isatty():
            argv[2:2] = ["--interactive", "--tty"]
        status = subprocess.call(argv)
        if WEB_SPEC in command and (folder := os.environ.get("SHOTS")):
            copy_pictures(Path(folder).resolve())
        if report.is_file():
            summary = json.loads(report.read_text())
            print_summary(summary)
            if summary["skipped"]:
                # The image has everything that a test needs.
                return status or 1
        elif not status and (WEB_SPEC in command or "--make-test" in command):
            raise ValueError("missing test report")
        return status


def main() -> int:
    parser = argparse.ArgumentParser(
        description="TESTS selects the tests that make test runs."
    )
    parser.add_argument("target", choices=("test", "format"))
    target = parser.parse_args().target
    ci_image_dev.stop_on_signals()
    try:
        command = selected_command(target)
        if target == "test":
            mode = "browser"
            if command[0] == "python3":
                workers = command[command.index("-n") + 1]
                mode = "serial" if workers == "0" else "parallel"
            print(f"Working tree, {mode}: {shlex.join(command)}", flush=True)
        image = ci_image_dev.dev_image(ci_image.tag(ci_image.ROOT))
        packages = ci_image.locked_packages(ci_image.ROOT, image)
        status = run(command, packages, image)
        if target == "format" and status == 0:
            status = run(["bash", WEB_CONTRACT], packages, image)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"make {target}: {error}", file=sys.stderr)
        return 1
    return status


if __name__ == "__main__":
    sys.exit(main())
