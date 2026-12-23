"""Check added lines in committed source for clones the merge base lacks."""

import argparse
import io
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

# The CI image keeps the locked packages outside the read-only checkout.
JSCPD = (
    Path(os.environ["CI_ENV"], "npm/jscpd")
    if "CI_ENV" in os.environ
    else Path(__file__).resolve().with_name("jscpd")
) / "node_modules/jscpd/run-jscpd.js"
MIN_TOKENS = 50
MIN_LINES = 8
TEST_MIN_TOKENS = 100
TEST_MIN_LINES = 16
SOURCE_CODE_ROOTS = ("src", "scripts")
YAML_SOURCE_ROOTS = (".github", "deploy")
WEB_SOURCE_ROOT = "web/src"
SOURCE_ROOTS = (*SOURCE_CODE_ROOTS, *YAML_SOURCE_ROOTS, WEB_SOURCE_ROOT)
TEST_ROOTS = ("tests", "web/acceptance", "web/tests")
SHELL_SUFFIXES = {".sh", ".bash"}
WEB_TEST_SUFFIXES = {".ts", ".tsx"}
SOURCE_SUFFIXES = SHELL_SUFFIXES | WEB_TEST_SUFFIXES | {".py", ".js", ".jsx"}
YAML_SUFFIXES = {".yaml", ".yml"}
EXCLUDED_DIRS = {"fixture_data", "fixtures", "generated", "vendor", "schemas"}
TEST_DIRS = {"test", "tests", "__tests__"}
TEST_STEMS = ("_test", ".test", ".spec")
DOCKERFILE_VARIANT = re.compile(r"Dockerfile\.[A-Za-z0-9_.-]+")
HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)


@dataclass(frozen=True)
class Occurrence:
    path: str
    digest: str
    lines: tuple[int, ...]

    @property
    def key(self) -> tuple[str, str]:
        return (self.path, self.digest)


def git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", "--literal-pathspecs", *args],
        cwd=repo,
        input=data,
        capture_output=True,
        check=True,
    ).stdout


def renamed_paths(repo: Path, base: str, head: str = "HEAD") -> dict[str, str]:
    """Return old-to-new paths for renames between two source snapshots."""
    diff = subprocess.check_output(
        [
            "git",
            "diff",
            "--no-ext-diff",
            "--find-renames",
            "--diff-filter=R",
            "--name-status",
            "-z",
            base,
            head,
            "--",
        ],
        cwd=repo,
    )
    fields = iter(os.fsdecode(diff).split("\0")[:-1])
    return {
        old: new for _, old, new in zip(fields, fields, fields, strict=True)
    }


def is_dockerfile_variant(path: Path) -> bool:
    return bool(
        DOCKERFILE_VARIANT.fullmatch(path.name)
        and not path.name.endswith(".dockerignore")
    )


def is_added_source(path: Path) -> bool:
    return (
        (path.parts[0] in YAML_SOURCE_ROOTS and path.suffix in YAML_SUFFIXES)
        or (path.is_relative_to(WEB_SOURCE_ROOT) and path.suffix == ".css")
        or path.name == "Dockerfile"
        or path.suffix.lower() == ".dockerfile"
        or is_dockerfile_variant(path)
    )


def is_source(path: Path) -> bool:
    if (
        (EXCLUDED_DIRS | TEST_DIRS).intersection(path.parts[:-1])
        or path.name.startswith(("test_", "test-", "fixture_"))
        or path.stem.endswith((*TEST_STEMS, ".generated"))
        or path.is_relative_to("web/acceptance")
    ):
        return False
    if is_added_source(path):
        return True
    if path.is_relative_to("deploy"):
        return path.suffix in SHELL_SUFFIXES
    return path.suffix in SOURCE_SUFFIXES and (
        # Before the rename, the package was in search/.
        # Delete this in the first pull request after the rename.
        path.parts[0] in (*SOURCE_CODE_ROOTS, "search")
        or path.is_relative_to(WEB_SOURCE_ROOT)
    )


def is_test_source(path: Path) -> bool:
    if EXCLUDED_DIRS.intersection(path.parts[:-1]) or path.stem.endswith(
        ".generated"
    ):
        return False
    if path.is_relative_to("tests"):
        return path.suffix == ".py"
    return path.suffix in WEB_TEST_SUFFIXES and (
        path.is_relative_to("web/tests")
        or path.is_relative_to("web/acceptance")
        or bool(TEST_DIRS.intersection(path.parts[:-1]))
        or path.name.startswith(("test_", "test-"))
        or path.stem.endswith(TEST_STEMS)
    )


def snapshot(
    repo: Path,
    revision: str,
    destination: Path,
    roots: tuple[str, ...],
    include: Callable[[Path], bool],
) -> set[str]:
    """Stage only regular source blobs from the given Git tree."""
    listing = git(repo, "ls-tree", "-rz", revision, "--", *roots)
    sources = {}
    for row in listing.split(b"\0")[:-1]:
        metadata, name = row.split(b"\t", 1)
        mode, _, oid = metadata.split()
        path = os.fsdecode(name)
        if mode.startswith(b"100") and include(Path(path)):
            sources[path] = oid

    batch = b"".join(oid + b"\n" for oid in sources.values())
    with io.BytesIO(git(repo, "cat-file", "--batch", data=batch)) as blobs:
        for path in sources:
            _, _, size = blobs.readline().split()
            target = destination / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blobs.read(int(size)))
            blobs.read(1)  # The newline separating consecutive blobs.
    return set(sources)


def run_jscpd(
    directory: Path,
    output: Path,
    min_tokens: int,
    min_lines: int,
    paths: set[str],
) -> list[dict]:
    largest = max((directory / path).stat().st_size for path in paths)
    docker_names = sorted(
        {
            Path(path).name
            for path in paths
            if is_dockerfile_variant(Path(path))
        }
    )
    format_options = (
        ["--formats-names", "docker:" + ",".join(docker_names)]
        if docker_names
        else []
    )
    subprocess.run(
        [
            "node",
            str(JSCPD),
            "--workers",
            "1",
            "--mode",
            "mild",
            "--kind",
            "exact",
            "--no-gitignore",
            "--cross-formats",
            "typescript,tsx",
            "--max-size",
            str(largest + 1),
            *format_options,
            "--reporters",
            "json",
            "--output",
            str(output),
            "--silent",
            "--min-tokens",
            str(min_tokens),
            "--min-lines",
            str(min_lines),
            ".",
        ],
        cwd=directory,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    report = output / "jscpd-report.json"
    return json.loads(report.read_bytes())["duplicates"]


def occurrence(member: dict, path: str, source: bytes) -> Occurrence:
    start = member["startLoc"]["position"]
    end = member["endLoc"]["position"]
    if not 0 <= start < end <= len(source):
        raise ValueError("Invalid jscpd byte range")
    # The start and end lines may contain tokens outside the match.
    parts = source[start:end].split(b"\n")
    significant = [
        (number, line.strip())
        for number, line in enumerate(parts, member["start"])
        if line.strip()
    ]
    lines, text = zip(*significant, strict=True)
    return Occurrence(path, sha256(b"\n".join(text)).hexdigest(), lines)


def scan_scope(
    source: Path, paths: set[str], min_tokens: int, min_lines: int
) -> tuple[list[dict], set[Occurrence]]:
    if not paths:
        return [], set()
    reports = run_jscpd(
        source,
        source.with_name(source.name + "-report"),
        min_tokens,
        min_lines,
        paths,
    )
    contents = {}
    occurrences = set()
    for report in reports:
        for side in ("firstFile", "secondFile"):
            member = report[side]
            path = Path(member["name"]).as_posix()
            if path not in paths:
                raise ValueError("Untracked jscpd result")
            if path not in contents:
                contents[path] = (source / path).read_bytes()
            occurrences.add(occurrence(member, path, contents[path]))
    return reports, occurrences


def validate_roots(paths: set[str], roots: tuple[str, ...]) -> None:
    missing = [
        root
        for root in roots
        if not any(path.startswith(root + "/") for path in paths)
    ]
    if missing:
        raise ValueError(
            f"No tracked duplication source in: {', '.join(missing)}"
        )


def scan(
    repo: Path, revision: str, *, require_roots: bool = False
) -> tuple[list[dict], set[Occurrence]]:
    with TemporaryDirectory(prefix="duplication-") as temporary:
        root = Path(temporary)
        source = root / "source"
        tests = root / "tests"
        source_paths = snapshot(repo, revision, source, (), is_source)
        # Source scanning already validates web/src. Co-located tests are
        # eligible when present, even when this checkout has none there.
        test_paths = snapshot(
            repo,
            revision,
            tests,
            (*TEST_ROOTS, WEB_SOURCE_ROOT),
            is_test_source,
        )
        if require_roots:
            validate_roots(source_paths, SOURCE_ROOTS)
            validate_roots(test_paths, TEST_ROOTS)
        reports, occurrences = scan_scope(
            source, source_paths, MIN_TOKENS, MIN_LINES
        )
        test_reports, test_occurrences = scan_scope(
            tests, test_paths, TEST_MIN_TOKENS, TEST_MIN_LINES
        )
    return reports + test_reports, occurrences | test_occurrences


def edits_for(
    repo: Path, revisions: str, path: str, old_path: str | None = None
) -> list[tuple[int, ...]]:
    diff = git(
        repo,
        "diff",
        "--unified=0",
        "--find-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--text",
        revisions,
        "--",
        *sorted({old_path or path, path}),
    )
    edits = []
    for old, removed, new, added in HUNK.findall(diff):
        old_start, new_start = int(old), int(new)
        old_count, new_count = int(removed or b"1"), int(added or b"1")
        # Git describes an empty range by the preceding line number.
        old_next = old_start + (old_count or 1)
        new_start += new_count == 0
        edits.append((old_next, new_start, new_start + new_count))
    return edits


def original_line(line: int, edits: list[tuple[int, ...]]) -> int | None:
    offset = 0
    for old_next, new_start, new_next in edits:
        if line < new_start:
            break
        if line < new_next:
            return None
        offset = old_next - new_next
    return line + offset


def touched_occurrences(
    repo: Path, revisions: str, occurrences: set[Occurrence], old_names=None
) -> list[tuple[Occurrence, set[int]]]:
    paths = git(
        repo, "diff", "--name-only", "-z", "--no-renames", revisions, "--"
    )
    changed = {os.fsdecode(path) for path in paths.split(b"\0")[:-1]}
    edits = {
        path: edits_for(repo, revisions, path, (old_names or {}).get(path))
        for path in changed & {clone.path for clone in occurrences}
    }
    touched = []
    for clone in occurrences:
        if clone.path in edits:
            original = {
                original_line(n, edits[clone.path]) for n in clone.lines
            }
            if None in original:
                original.remove(None)
                touched.append((clone, original))
    return touched


def new_occurrences(
    touched: list[tuple[Occurrence, set[int]]],
    base: set[Occurrence],
    head: set[Occurrence],
) -> set[tuple[str, int, int]]:
    """Find touched clones that the base lacks or holds fewer times."""
    allowed = Counter(clone.key for clone in base)
    head_counts = Counter(clone.key for clone in head)
    base_lines = defaultdict(list)
    for clone in base:
        base_lines[clone.key].append(set(clone.lines))
    return {
        (clone.path, clone.lines[0], clone.lines[-1])
        for clone, original in touched
        if head_counts[clone.key] > allowed[clone.key]
        or not original
        or not any(original <= lines for lines in base_lines[clone.key])
    }


def check(repo: Path, base: str) -> int:
    base = git(repo, "merge-base", "--", base, "HEAD").decode().strip()
    _, head = scan(repo, "HEAD", require_roots=True)
    moved = renamed_paths(repo, base)
    old_names = {new: old for old, new in moved.items()}
    touched = touched_occurrences(repo, f"{base}...HEAD", head, old_names)
    if not touched:
        return 0
    old = {
        replace(clone, path=moved.get(clone.path, clone.path))
        for clone in scan(repo, base)[1]
    }
    findings = new_occurrences(touched, old, head)
    for path, start, end in sorted(findings):
        display_path = path.replace("\n", "\\n").replace("\r", "\\r")
        print(f"{display_path}:{start}-{end}")
    return int(bool(findings))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base", required=True, help="ref to compare with HEAD"
    )
    args = parser.parse_args()
    try:
        return check(Path.cwd(), args.base)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    except (OSError, subprocess.CalledProcessError, KeyError):
        print("Could not read Git or jscpd output.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
