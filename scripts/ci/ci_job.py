"""Run a named CI job from the checkout's manifest."""

import argparse
import os
import shutil
import sys
from pathlib import Path

import tomllib

MANIFEST = Path("scripts/ci/jobs.toml")


def manifest(checkout: Path) -> dict:
    """Read the job entries from a source checkout."""
    with (checkout / MANIFEST).open("rb") as stream:
        return tomllib.load(stream)["jobs"]


def prepare_environment(job: dict, *, local: bool) -> None:
    prefix = os.environ.get("CI_ENV")
    if not prefix:
        return
    if not local and job.get("environment") == "ci-image":
        if "CI_VENV" not in os.environ:
            venv = Path(prefix) / job.get("profile", "checkout")
            os.environ["CI_VENV"] = str(venv)
            os.environ["PATH"] = f"{venv / 'bin'}:{os.environ['PATH']}"
        os.environ["UV_OFFLINE"] = "1"
    if job.get("prepare") == "web":
        modules = Path("web/node_modules")
        if modules.is_dir():
            return
        shutil.copytree(
            Path(prefix) / "npm/web/node_modules", modules, symlinks=True
        )
        modules.chmod(modules.stat().st_mode | 0o200)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--local", action="store_true", help="use ci-dev inputs"
    )
    parser.add_argument("id")
    args = parser.parse_args()
    try:
        jobs = manifest(Path(__file__).resolve().parents[2])
        if args.id not in jobs:
            raise ValueError(f"unknown CI job ID {args.id!r}")
        job = jobs[args.id]
        entry = job.get("local", job) if args.local else job
        command = entry.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ValueError(f"CI job {args.id!r} has no command")
        prepare_environment(job, local=args.local)
        print(f"{args.id}: {command}", flush=True)
        shell = ["bash", "-eo", "pipefail"] if args.local else ["bash", "-e"]
        os.execvp(shell[0], [*shell, "-c", command])
    except (OSError, ValueError) as error:
        print(f"ci.sh: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
