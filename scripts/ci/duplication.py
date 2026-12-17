"""Check added lines in committed source for jscpd clones."""

import argparse
import io
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

BASELINE = Path("scripts/ci/jscpd/baseline.json")
JSCPD = Path(__file__).resolve().with_name("jscpd") / (
    "node_modules/jscpd/run-jscpd.js"
)
MIN_TOKENS = 50
MIN_LINES = 8
SOURCE_ROOTS = ("search", "scripts", "web/src", "deploy")
SHELL_SUFFIXES = {".sh", ".bash"}
SOURCE_SUFFIXES = SHELL_SUFFIXES | {".py", ".ts", ".tsx", ".js", ".jsx"}
EXCLUDED_DIRS = {"test", "tests", "fixtures", "generated", "vendor", "schemas"}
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


def is_source(path: Path) -> bool:
    suffixes = SHELL_SUFFIXES if path.parts[0] == "deploy" else SOURCE_SUFFIXES
    return (
        path.suffix in suffixes
        and not EXCLUDED_DIRS.intersection(path.parts[:-1])
        and not path.name.startswith(("test_", "test-", "fixture_"))
        and not path.stem.endswith(("_test", ".test", ".spec", ".generated"))
    )


def snapshot(repo: Path, revision: str, destination: Path) -> set[str]:
    """Stage only regular source blobs from the given Git tree."""
    listing = git(repo, "ls-tree", "-rz", revision, "--", *SOURCE_ROOTS)
    sources = {}
    for row in listing.split(b"\0")[:-1]:
        metadata, name = row.split(b"\t", 1)
        mode, _, oid = metadata.split()
        path = os.fsdecode(name)
        if mode.startswith(b"100") and is_source(Path(path)):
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
    max_size: int,
) -> list[dict]:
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
            str(max_size),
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


def scan(
    repo: Path,
    revision: str,
    min_tokens: int = MIN_TOKENS,
    min_lines: int = MIN_LINES,
) -> tuple[list[dict], set[Occurrence]]:
    with TemporaryDirectory(prefix="duplication-") as temporary:
        root = Path(temporary)
        source = root / "source"
        paths = snapshot(repo, revision, source)
        if not paths:
            return [], set()
        largest = max((source / path).stat().st_size for path in paths)
        reports = run_jscpd(
            source, root / "report", min_tokens, min_lines, largest + 1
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


def edits_for(repo: Path, revisions: str, path: str) -> list[tuple[int, ...]]:
    diff = git(
        repo,
        "diff",
        "--unified=0",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--text",
        revisions,
        "--",
        path,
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
    repo: Path, revisions: str, occurrences: set[Occurrence]
) -> list[tuple[Occurrence, set[int]]]:
    paths = git(
        repo, "diff", "--name-only", "-z", "--no-renames", revisions, "--"
    )
    changed = {os.fsdecode(path) for path in paths.split(b"\0")[:-1]}
    edits = {
        path: edits_for(repo, revisions, path)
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


def read_baseline(data: bytes) -> Counter:
    baseline = Counter()
    paths = json.loads(data)
    if not isinstance(paths, dict):
        raise ValueError("Invalid baseline")
    for path, digests in paths.items():
        if not isinstance(digests, dict) or not digests:
            raise ValueError("Invalid baseline path")
        for digest, count in digests.items():
            if not re.fullmatch(r"[0-9a-f]{64}", digest) or (
                type(count) is not int or count < 1
            ):
                raise ValueError("Invalid baseline entry")
            baseline[path, digest] = count
    return baseline


def write_baseline(file: Path, baseline: Counter) -> None:
    paths = defaultdict(dict)
    for (path, digest), count in baseline.items():
        paths[path][digest] = count
    file.write_text(json.dumps(paths, indent=2, sort_keys=True) + "\n")


def new_occurrences(
    touched: list[tuple[Occurrence, set[int]]],
    base: set[Occurrence],
    head_counts: Counter,
    allowed: Counter,
) -> set[tuple[str, int, int]]:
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


def check(repo: Path, base: str, *, prune: bool) -> int:
    base = git(repo, "merge-base", "--", base, "HEAD").decode().strip()
    _, head = scan(repo, "HEAD")
    head_counts = Counter(clone.key for clone in head)
    touched = touched_occurrences(repo, f"{base}...HEAD", head)
    inherited_file = git(repo, "ls-tree", base, "--", BASELINE.as_posix())
    old = scan(repo, base)[1] if touched or not inherited_file else set()
    if inherited_file:
        inherited = read_baseline(git(repo, "show", f"{base}:{BASELINE}"))
    else:
        # The first baseline can only adopt clones from the merge base.
        inherited = Counter(clone.key for clone in old)

    file = repo / BASELINE
    listed = read_baseline(file.read_bytes())
    grew = not listed <= inherited
    allowed = listed & inherited
    remaining = allowed & head_counts
    stale = bool(allowed - remaining)
    if prune and remaining != listed:
        write_baseline(file, remaining)
    if grew and not prune:
        print(f"{BASELINE}:1-1")
    if stale and not prune:
        print(f"{BASELINE}:1-1")
        print("Remove stale clone exceptions with --prune.", file=sys.stderr)
    findings = new_occurrences(touched, old, head_counts, allowed)
    for path, start, end in sorted(findings):
        display_path = path.replace("\n", "\\n").replace("\r", "\\r")
        print(f"{display_path}:{start}-{end}")
    return int(bool(findings) or ((grew or stale) and not prune))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base", required=True, help="ref to compare with HEAD"
    )
    parser.add_argument(
        "--prune", action="store_true", help="remove stale entries"
    )
    args = parser.parse_args()
    try:
        return check(Path.cwd(), args.base, prune=args.prune)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError):
        print(
            "Could not read Git, the duplication baseline, or jscpd output.",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
