"""Validate contribution metadata and scan text as bounded data."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

if __name__ == "__main__":
    # The workflow launches the script with isolated mode and site disabled.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ci import public_text

MAX_INPUT_BYTES = 1024**2
DEPENDABOT = "dependabot[bot]"
DENY_LIST_ENV = "DEPOSITAR_PUBLIC_TEXT_DENY_LIST"
PR_SECTIONS = {
    name.lower(): name.lower()
    for name in ("Issue", "Motivation", "Method", "Results")
}
ISSUE_SECTIONS = {
    "work type": "work_type",
    "motivation": "motivation",
    "example / bug reproduction": "example",
    "expected outcome": "expected_outcome",
    "scope and coordination": "scope",
    "acceptance criteria": "acceptance",
    "parent issue": "parent",
}
PLACEHOLDERS = {
    "todo",
    "tbd",
    "n/a",
    "na",
    "none",
    "no response",
    "...",
    "…",
    "",
    "-",
    "[ ]",
}
REPOSITORY_NAME = r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}"
REPOSITORY = re.compile(REPOSITORY_NAME)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,31}://[^\s<>()]+")
MARKDOWN_LINK = re.compile(r"!?\[[^\[\]\n]*\]\(([^()\[\]\n]*)\)")
CLOSING_KEYWORD = r"(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)"
ISSUE_NUMBER = r"[1-9][0-9]*(?!\w)"
GITHUB_ISSUE = (
    r"https?://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/"
    + ISSUE_NUMBER
)
ISSUE_SYNTAX = (
    rf"(?:(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#{ISSUE_NUMBER}|{GITHUB_ISSUE})"
)
CLOSING = re.compile(
    rf"(?<!\w){CLOSING_KEYWORD}\b:?\s*"
    rf"(?P<target>{ISSUE_SYNTAX}|<{GITHUB_ISSUE}>|{MARKDOWN_LINK.pattern})",
    re.IGNORECASE,
)
EXPLICIT_CLOSING = re.compile(
    r"[ ]{0,3}"
    + rf"{CLOSING_KEYWORD}:?[ \t]+(?:#{ISSUE_NUMBER}|{GITHUB_ISSUE})\.?[ \t]*",
    re.IGNORECASE,
)
# https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/linking-a-pull-request-to-an-issue#linking-a-pull-request-to-an-issue-using-a-keyword
_COMMIT_CLOSING = re.compile(
    rf"\b(?P<keyword>{CLOSING_KEYWORD})\b(?::\s*|\s+)"
    rf"(?P<target>(?:{REPOSITORY_NAME})?#{ISSUE_NUMBER}"
    rf"|{GITHUB_ISSUE}|<{GITHUB_ISSUE}>)",
    re.IGNORECASE,
)
COMMIT_SHA = re.compile(r"[0-9a-f]{40}")
REGRESSION_PHRASE = re.compile(
    r"\bfixes:?[ \t]+regression\b(?=[ \t]*(?:from\b|#|$))", re.IGNORECASE
)
REGRESSION_DIRECTIVE = re.compile(
    rf" {{0,3}}Fixes[ \t]+regression[ \t]+from[ \t]+#({ISSUE_NUMBER})[ \t]*",
    re.IGNORECASE,
)


def _visible(line, comment):
    parts, position = [], 0
    while position < len(line):
        if comment:
            end = line.find("-->", position)
            if end < 0:
                return "".join(parts), True
            position, comment = end + 3, False
        else:
            start = line.find("<!--", position)
            if start < 0:
                parts.append(line[position:])
                break
            parts.append(line[position:start])
            position, comment = start + 4, True
    return "".join(parts), comment


def _block_lines(body):
    """Yield visible lines and raw fenced content without fence delimiters."""
    fence, comment = None, False
    for raw in body.splitlines():
        if fence is not None:
            marker = FENCE.fullmatch(raw)
            if (
                marker
                and marker[1][0] == fence[0]
                and len(marker[1]) >= fence[1]
                and not marker[2].strip()
            ):
                fence = None
            else:
                yield raw, True
            continue
        line, comment = _visible(raw, comment)
        marker = FENCE.fullmatch(line)
        if marker:
            fence = (marker[1][0], len(marker[1]))
        else:
            yield line, False


def _sections(body, level):
    sections, current, duplicate = {}, None, False
    prose = []
    for line, literal in _block_lines(body):
        if literal:
            if current is not None:
                sections[current][0].append(line)
            continue
        title = line.lstrip(" ")
        prefix = "#" * level
        if len(line) - len(title) <= 3 and title.startswith(
            (prefix + " ", prefix + "\t")
        ):
            prose.append((None, line))
            title = title[len(prefix) :].strip()
            without_hashes = title.rstrip("#")
            if without_hashes and without_hashes[-1].isspace():
                title = without_hashes.rstrip()
            current = title.casefold()
            duplicate = duplicate or current in sections
            sections.setdefault(current, ([], []))
        else:
            if not line.startswith(("    ", "\t")):
                prose.append((current, line))
            if current is not None:
                sections[current][0].append(line)
                if not line.startswith(("    ", "\t")):
                    sections[current][1].append(line)
    return sections, duplicate, prose


def _field(lines):
    return "\n".join(lines).strip().strip("*_` ")


def _nonempty(lines):
    for line in lines:
        text = re.sub(r"^\s*(?:[-*+]\s+)?(?:\[[ xX]\]\s*)?", "", line)
        if text.strip("*_` ").casefold() not in PLACEHOLDERS:
            return True
    return False


def _without_inline_code(text):
    # Only matching backtick runs close a span; unmatched spans hide
    # references.
    parts, position, delimiter = [], 0, None
    while position < len(text):
        if text[position] == "`":
            end = position + 1
            while end < len(text) and text[end] == "`":
                end += 1
            length = end - position
            if delimiter is None:
                delimiter = length
            elif length == delimiter:
                delimiter = None
            parts.append(" ")
            position = end
        else:
            if delimiter is None:
                parts.append(text[position])
            position += 1
    return "".join(parts)


def _references(lines, repository):
    text = _without_inline_code("\n".join(lines))
    references = set()
    pattern = re.compile(
        r"https://github\.com/"
        + re.escape(repository)
        + r"/issues/([1-9][0-9]*)\Z",
        re.IGNORECASE,
    )

    def record(url):
        match = pattern.fullmatch(url.rstrip(".,;:"))
        if match:
            references.add(match[1])

    def markdown(match):
        if not match[0].startswith("!"):
            target = match[1].strip().split()
            if target:
                record(target[0])
        return " "

    text = MARKDOWN_LINK.sub(markdown, text)
    text = re.sub(r"\[[^\[\]\n]*\]\[[^\[\]\n]*\]", " ", text)
    for match in URL.finditer(text):
        record(match[0])
    text = URL.sub(" ", text)
    references.update(re.findall(r"(?<![\w/#])#([1-9][0-9]*)(?!\w)", text))
    return references


def _closing_line(line):
    # Only definite same-line code spans hide hazards. An unmatched or escaped
    # opener is literal; pairing across Markdown blocks could hide real prose.
    runs = list(re.finditer(r"`+", line))
    following, latest = {}, {}
    for index in range(len(runs) - 1, -1, -1):
        length = len(runs[index][0])
        if length in latest:
            following[index] = latest[length]
        latest[length] = index
    parts, position, index = [], 0, 0
    while index < len(runs):
        opener = runs[index].start()
        before = opener - 1
        while before >= 0 and line[before] == "\\":
            before -= 1
        if (opener - before - 1) % 2 or index not in following:
            index += 1
            continue
        end = runs[following[index]].end()
        parts.extend((line[position:opener], " " * (end - opener)))
        position, index = end, following[index] + 1
    parts.append(line[position:])
    return "".join(parts)


def _explicit_closing_references(section, line, repository):
    if section == "issue" and EXPLICIT_CLOSING.fullmatch(line):
        return _references([line], repository)
    return set()


def _invalid_closing(prose, repository, *, allow_explicit=True):
    text = "\n".join(_closing_line(line) for _, line in prose)
    row = offset = 0
    for match in CLOSING.finditer(text):
        if not re.search(
            r"(?:#|/issues/)" + ISSUE_NUMBER, match["target"], re.IGNORECASE
        ):
            continue
        if not allow_explicit:
            return True
        while match.start() >= offset + len(prose[row][1]) + 1:
            offset += len(prose[row][1]) + 1
            row += 1
        section, line = prose[row]
        if not _explicit_closing_references(section, line, repository):
            return True
    return False


def _regression_metadata(prose):
    references, invalid = set(), False
    for section, line in prose:
        if not REGRESSION_PHRASE.search(line) or not REGRESSION_PHRASE.search(
            _closing_line(line)
        ):
            continue
        match = REGRESSION_DIRECTIVE.fullmatch(line)
        if section == "issue" and match:
            references.add(match[1])
        else:
            invalid = True
    return references, invalid


def regression_references(body):
    """Return PR numbers recorded by standalone regression directives."""
    _, _, prose = _sections(body, 2)
    return _regression_metadata(prose)[0]


def planned_closures(body):
    """Return issue numbers on standalone Closes lines in the Issue section."""
    _, _, prose = _sections(body, 2)
    pattern = re.compile(rf" {{0,3}}Closes[ \t]+#({ISSUE_NUMBER})[ \t]*")
    return {
        int(match[1])
        for section, line in prose
        if section == "issue" and (match := pattern.fullmatch(line))
    }


def _pr_directive_issues(prose, repository, dependabot):
    issues = []
    if _invalid_closing(prose, repository, allow_explicit=not dependabot):
        issues.append("pr_closing_directive_invalid")
    if _regression_metadata(prose)[1]:
        issues.append("pr_regression_directive_invalid")
    return issues


def _validate(
    body, repository, kind, deny_literals, source, *, dependabot=False
):
    if (
        type(repository) is not str
        or REPOSITORY.fullmatch(repository) is None
        or repository.split("/")[1] in {".", ".."}
    ):
        return ["repository_invalid"], {}
    if type(body) is not str:
        return ["body_invalid"], {}
    try:
        if len(body.encode("utf-8", "strict")) > MAX_INPUT_BYTES:
            return ["body_invalid"], {}
    except UnicodeError:
        return ["body_invalid"], {}
    names = PR_SECTIONS if kind == "pr" else ISSUE_SECTIONS
    sections, duplicate, prose = _sections(body, 2 if kind == "pr" else 3)
    issues = [kind + "_duplicate_section"] if duplicate else []
    if kind == "pr":
        issues.extend(_pr_directive_issues(prose, repository, dependabot))
    issues.extend(public_text.body_issues(body, deny_literals, source=source))
    if dependabot:
        return issues, sections
    for name, code in names.items():
        content = sections.get(name, ([], []))[0]
        if not _nonempty(content) and not (
            kind == "issue"
            and name == "parent issue"
            and _field(content).casefold() == "none"
        ):
            issues.append(kind + "_" + code + "_missing")
    return issues, sections


def validate_pr(body, repository, *, deny_literals=(), source=None):
    """Return fixed metadata issues for a pull-request body, without fetching
    it.
    """
    issues, sections = _validate(body, repository, "pr", deny_literals, source)
    if not issues or sections:
        issue_lines = sections.get("issue", ([], []))[1]
        issue_links = [
            line
            for line in issue_lines
            if not REGRESSION_DIRECTIVE.fullmatch(line)
        ]
        if not _references(issue_links, repository):
            issues.append("pr_issue_link_missing")
    return sorted(set(issues))


def validate_issue(
    body, repository, number=None, *, deny_literals=(), source=None
):
    """Check issue structure and a same-repository parent for sub-issues."""
    issues, sections = _validate(
        body, repository, "issue", deny_literals, source
    )
    if not sections:
        return sorted(set(issues))
    work_type = _field(sections.get("work type", ([], []))[0])
    if work_type not in {"Bug", "Change", "Sub-issue"}:
        issues.append("issue_work_type_invalid")
    parent = sections.get("parent issue", ([], []))
    references = _references(parent[1], repository)
    if not references and (
        work_type == "Sub-issue" or _field(parent[0]).casefold() != "none"
    ):
        issues.append("issue_parent_link_missing")
    if number is not None:
        if type(number) is not int or number <= 0:
            issues.append("issue_number_invalid")
        elif str(number) in references:
            issues.append("issue_parent_self")
    return sorted(set(issues))


def _dependabot_commit_issues(head_sha):
    """Check GitHub's complete comparison for the event's base and head."""
    path = os.environ.get("DEPENDABOT_COMMITS_PATH")
    if not path:
        return ["pr_dependabot_commits_unverified"]
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError
        comparison = json.loads(
            raw, object_pairs_hook=_object, parse_constant=_invalid_constant
        )
        commits = comparison["commits"]
        if (
            not commits
            or len(commits) != comparison["total_commits"]
            or commits[-1]["sha"] != head_sha
        ):
            return ["pr_dependabot_commits_unverified"]
        # A Git author name or email alone can be supplied by any committer.
        if any(
            commit["author"] != DEPENDABOT
            or commit["committer"] != "web-flow"
            or commit["verified"] is not True
            for commit in commits
        ):
            return ["pr_dependabot_commit_invalid"]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return ["pr_dependabot_commits_unverified"]
    return []


def _dependabot_label_issues(labels):
    names = {label["name"] for label in labels}
    issues = []
    if "dependencies" not in names:
        issues.append("pr_dependabot_dependencies_label_missing")
    issues.extend(
        f"pr_dependabot_{prefix}_label_missing"
        for prefix in ("area", "priority")
        if not any(
            name.startswith(prefix + ":") and name.split(":", 1)[1].strip()
            for name in names
        )
    )
    return issues


def _commit_messages(base, head):
    if not all(COMMIT_SHA.fullmatch(sha) for sha in (base, head)):
        raise ValueError
    shallow = subprocess.check_output(
        ["git", "rev-parse", "--is-shallow-repository"],
        stderr=subprocess.DEVNULL,
    )
    if shallow != b"false\n":
        raise ValueError
    command = [
        "git",
        "log",
        "-z",
        "--format=%H%x00%B",
        "--encoding=UTF-8",
        "--no-notes",
        "--no-show-signature",
        f"{base}..{head}",
        "--",
    ]
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as git:
        assert git.stdout is not None
        raw = git.stdout.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            git.kill()
            raise ValueError
        if git.wait():
            raise ValueError
    fields = raw.decode("utf-8", errors="replace").split("\0")
    if fields.pop() != "" or len(fields) % 2:
        raise ValueError
    commits = list(zip(fields[::2], fields[1::2]))
    if not all(COMMIT_SHA.fullmatch(sha) for sha, _ in commits):
        raise ValueError
    return commits


def commit_closing_targets(text):
    """Yield the keyword, literal target, repository and issue number."""
    for match in _COMMIT_CLOSING.finditer(text):
        target = match["target"]
        repository, separator, number = target.partition("#")
        if not separator:
            path = urlsplit(target.strip("<>")).path
            owner, name, _, number = path[1:].split("/")
            repository = f"{owner}/{name}"
        yield match["keyword"], target, repository, number


def _commit_closing_issues(payload, repository, deny_literals):
    if (
        "base" not in payload
        and os.environ.get("REQUIRE_PR_COMMIT_RANGE") != "1"
    ):
        return []
    try:
        commits = _commit_messages(
            payload["base"]["sha"], payload["head"]["sha"]
        )
    except (
        KeyError,
        TypeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
    ):
        return [
            "pr_commit_messages_unverified: "
            "Could not read the complete PR commit range."
        ]

    body = payload["body"]
    _, _, prose = _sections(body if type(body) is str else "", 2)
    allowed = {
        number
        for section, line in prose
        for number in _explicit_closing_references(section, line, repository)
    }
    issues = []
    for sha, message in commits:
        for keyword, target, owner_repo, number in commit_closing_targets(
            message
        ):
            if number in allowed and (
                not owner_repo
                or owner_repo.casefold() == repository.casefold()
            ):
                continue
            if any(public_text.categories(target, deny_literals)):
                target = f"<redacted repository>#{number}"
            issues.append(
                f"pr_commit_closing_directive_invalid at {sha}: "
                f"{keyword} {target}. Reword the commit message."
            )
    return issues


def _validate_pr_event(event, repository, deny_literals, source):
    payload = event["pull_request"]
    body = payload["body"]
    head = payload.get("head", {})
    if payload.get("user", {}).get("login") != DEPENDABOT or not head.get(
        "ref", ""
    ).startswith("dependabot/"):
        return validate_pr(
            body, repository, deny_literals=deny_literals, source=source
        )

    issues = _dependabot_commit_issues(head["sha"])
    if event.get("sender", {}).get("login") != DEPENDABOT:
        issues.extend(
            validate_pr(
                body, repository, deny_literals=deny_literals, source=source
            )
        )
        return sorted(set(issues))

    description_issues, _ = _validate(
        body, repository, "pr", deny_literals, source, dependabot=True
    )
    issues.extend(description_issues)
    issues.extend(_dependabot_label_issues(payload.get("labels", [])))
    return sorted(set(issues))


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError
        value[key] = item
    return value


def _invalid_constant(_value):
    raise ValueError


def _read_bounded(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError
    return raw


def _event_issues(args, deny_literals):
    path = args.input or args.event or Path(os.environ["GITHUB_EVENT_PATH"])
    event = json.loads(
        _read_bounded(path),
        object_pairs_hook=_object,
        parse_constant=_invalid_constant,
    )
    if type(event) is not dict:
        raise ValueError
    metadata = event.get("repository", {})
    repository = (
        args.repository
        or os.environ.get("GITHUB_REPOSITORY")
        or metadata.get("full_name")
    )
    if (
        type(repository) is not str
        or REPOSITORY.fullmatch(repository) is None
        or repository.split("/")[1] in {".", ".."}
    ):
        raise ValueError
    if type(metadata) is not dict or (
        metadata.get("full_name") is not None
        and metadata["full_name"].casefold() != repository.casefold()
    ):
        raise ValueError
    kind = args.kind or "pull_request"
    payload = event[kind]
    if type(payload) is not dict or "body" not in payload:
        raise ValueError
    source = f"{path.name} ({kind}.body)"
    if kind == "pull_request":
        issues = _validate_pr_event(event, repository, deny_literals, source)
        issues.extend(
            _commit_closing_issues(payload, repository, deny_literals)
        )
        return sorted(set(issues))
    return validate_issue(
        payload["body"],
        repository,
        payload.get("number"),
        deny_literals=deny_literals,
        source=source,
    )


def _deny_literals():
    path = os.environ.get(DENY_LIST_ENV)
    if not path:
        return ()
    lines = _read_bounded(Path(path)).decode("utf-8").splitlines()
    return tuple(line.casefold() for line in lines if line.strip())


def _scan_issues(args):
    deny_literals = _deny_literals()
    if args.text is None and args.diff is None:
        return _event_issues(args, deny_literals)
    issues = []
    if args.text is not None:
        body = _read_bounded(args.text).decode("utf-8")
        issues.extend(
            public_text.body_issues(body, deny_literals, source=args.text.name)
        )
    if args.diff is not None:
        base, head = args.diff
        issues.extend(
            public_text.diff_issues(
                base, head, public_text.load_reviewed(), deny_literals
            )
        )
    return issues


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--input", type=Path)
    inputs.add_argument("--event", type=Path)
    inputs.add_argument("--text", type=Path, help="scan a raw text draft")
    parser.add_argument(
        "--diff",
        nargs=2,
        metavar=("BASE", "HEAD"),
        help="scan added lines from the merge base to HEAD",
    )
    parser.add_argument("--repository")
    parser.add_argument("--kind", choices=("issue", "pull_request"))
    args = parser.parse_args(argv)
    if args.diff is not None and (
        args.input is not None or args.event is not None
    ):
        parser.error("--diff cannot be combined with --input or --event")
    if (
        args.text is None
        and args.diff is None
        and args.kind is None
        and os.environ.get("GITHUB_EVENT_NAME") != "pull_request"
    ):
        print(json.dumps({"status": "skipped", "issues": []}))
        return 0
    try:
        issues = _scan_issues(args)
    except (
        OSError,
        UnicodeError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ):
        print(
            json.dumps(
                {
                    "status": "invalid_input",
                    "issues": [
                        "scan_input_invalid"
                        if args.text or args.diff
                        else "event_invalid"
                    ],
                }
            )
        )
        return 2
    print(
        json.dumps(
            {"status": "failed" if issues else "passed", "issues": issues}
        )
    )
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
