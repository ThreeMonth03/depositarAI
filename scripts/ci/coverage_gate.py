"""Publish checkout coverage and enforce the changed-line minimum."""

import argparse
import json
import os
import subprocess
import sys
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree

from scripts.ci import exception_lifecycle as lifecycle
from scripts.ci.ci_job import manifest
from scripts.ci.exception_registry import Repository

MINIMUM = 80
INCLUDED = ("search/**/*.py", "scripts/**/*.py")
EXCLUDED = (
    "*/test/*",
    "*/tests/*",
    "*/__tests__/*",
    "test_*.py",
    "*_test.py",
    "conftest.py",
    "*/fixtures/*",
    "fixture_*.py",
    "*_fixture.py",
    "*/generated/*",
    "*.generated.py",
    "scripts/ci/web_fixture_config.py",
)


def require_coverage_sources():
    for pattern in INCLUDED:
        if not any(path.is_file() for path in Path().glob(pattern)):
            raise ValueError(f"Coverage include {pattern!r} matches no file")


def diff_report(directory, base, output, *, minimum, excluded=()):
    report = directory / output
    report.unlink(missing_ok=True)
    result = subprocess.run(
        [
            "diff-cover",
            str(directory / "cobertura.xml"),
            "--compare-branch",
            base,
            "--diff-range-notation=..",
            "--ignore-staged",
            "--ignore-unstaged",
            "--quiet",
            "--include",
            *INCLUDED,
            "--exclude",
            *EXCLUDED,
            *excluded,
            "--fail-under",
            str(minimum),
            "--format",
            f"json:{report}",
        ],
        check=False,
    )
    if result.returncode not in {0, 1} or not report.is_file():
        raise ValueError(f"diff-cover failed to produce {output}")
    return result.returncode, json.loads(report.read_bytes())


def changed_summary(report):
    changed = report["total_num_lines"]
    if changed == 0:
        return "Changed-line coverage: **N/A** (no executable changed lines)"
    covered = changed - report["total_num_violations"]
    return (
        f"Changed-line coverage: **{covered / changed:.2%}** "
        f"({covered}/{changed} executable changed lines)"
    )


def active_reviews(base, pull, today):
    repo = Repository(Path.cwd())
    source = next(
        (
            item
            for item in lifecycle.load_sources(repo)
            if item.name == "python-coverage"
        ),
        None,
    )
    if source is None:
        raise ValueError("register the python-coverage exception source")
    return {
        entry.key.split(" ", 1)[1]: (
            entry,
            source.reviews[entry.key]["reason"],
        )
        for entry in lifecycle.coverage_entries(
            repo, source, today, True, base
        )
        if entry.key.split(" ", 1)[0] == pull
    }


def apply_reviews(summary, directory, base, report, reviews):
    for path, (entry, reason) in reviews.items():
        if not report["src_stats"].get(path, {}).get("violation_lines"):
            raise ValueError(f"{path}: remove the unused coverage review")
        summary.write(
            f"- Coverage exception for `{path}` through {entry.expires} "
            f"(#{entry.issue}). {reason}\n"
        )
    status, gated = diff_report(
        directory, base, "gated.json", minimum=MINIMUM, excluded=tuple(reviews)
    )
    summary.write(f"\n{changed_summary(gated)} after exceptions\n")
    return status


def gate(directory, base, total, pull, today, summary):
    reviews = active_reviews(base, pull, today)
    status, report = diff_report(
        directory, base, "changed.json", minimum=0 if reviews else MINIMUM
    )
    summary.write(
        "### Python coverage from checkout unit and integration tests\n\n"
    )
    summary.write(f"Total line coverage: **{total}%**\n\n")
    summary.write(f"{changed_summary(report)}\n")
    if reviews:
        summary.write("\n")
        status = apply_reviews(summary, directory, base, report, reviews)
    if status:
        print(
            "Cover the changed Python lines with checkout tests, or record an "
            "file-specific review in scripts/ci/exception-registry.toml.",
            file=sys.stderr,
        )
    return status


def hosted_only_lines(checkout):
    for job in manifest(checkout).values():
        if not job["container"]:
            continue
        for entry in job.get("coverage_exclusions", ()):
            path = entry["path"]
            if not (checkout / path).is_file():
                continue
            blob = subprocess.check_output(
                ["git", "hash-object", "--", path], cwd=checkout, text=True
            ).strip()
            if blob == entry["blob"]:
                yield path, set(entry["lines"])


def omit_hosted_lines(cobertura, exclusions, summary):
    if not exclusions:
        return
    report = ElementTree.parse(cobertura)
    omitted = set()
    for source in report.iterfind(".//class"):
        path = source.attrib["filename"]
        numbers = exclusions.get(path)
        if not numbers:
            continue
        lines = source.find("lines")
        if lines is None:
            continue
        for line in list(lines):
            if (
                line.get("hits") == "0"
                and int(line.attrib["number"]) in numbers
            ):
                lines.remove(line)
                omitted.add(path)
    if omitted:
        report.write(cobertura, encoding="utf-8")
        for path in sorted(omitted):
            summary.write(f"- Hosted-only lines excluded in `{path}`\n")
        summary.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("base")
    parser.add_argument("total")
    parser.add_argument("--local", action="store_true")
    args = parser.parse_args()
    try:
        require_coverage_sources()
        with ExitStack() as stack:
            summary = sys.stdout
            if not args.local:
                summary = stack.enter_context(
                    Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a")
                )
            if args.local:
                omit_hosted_lines(
                    args.directory / "cobertura.xml",
                    dict(hosted_only_lines(Path.cwd())),
                    summary,
                )
            return gate(
                args.directory,
                args.base,
                args.total,
                os.environ.get("COVERAGE_PR", ""),
                datetime.now(UTC).date(),
                summary,
            )
    except (
        ValueError,
        TypeError,
        OSError,
        ElementTree.ParseError,
        subprocess.SubprocessError,
    ) as error:
        print(f"Python coverage: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
