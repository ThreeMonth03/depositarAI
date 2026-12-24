"""Check the sections and the closing words of a pull request."""

import json
import re
import subprocess
import sys
from pathlib import Path

REPOSITORY = "ThreeMonth03/depositarAI"
BOT = "dependabot[bot]"
SECTIONS = ("Issue", "Motivation", "Method", "Results")
EMPTY = re.compile(r"[\W_]*(?:to ?do|tbd|n/?a|none|no response)?[\W_]*", re.I)
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
# GitHub closes an Issue for each of these words, in a sentence too. Text from
# the description ends up in the commit, where code marks change nothing.
CLOSING = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b:?\s*[<(\[]*"
    r"(?:https?://github\.com/)?([\w.-]+/[\w.-]+)?(?:#|/issues/)(\d+)",
    re.IGNORECASE,
)


def read_sections(body):
    """Return the text under each heading, without comments."""
    sections, current, fence = [], None, None
    for line in re.sub(r"<!--.*?(?:-->|\Z)", "", body, flags=re.S).split("\n"):
        mark = FENCE.match(line)
        if fence is None and line.startswith("## "):
            current = [line[3:].strip().casefold(), []]
            sections.append(current)
        elif current:
            current[1].append(line)
        if mark and fence is None:
            fence = mark[1]
        elif mark and fence and mark[1].startswith(fence):
            fence = None
    return [(name, "\n".join(lines)) for name, lines in sections]


def declared(body):
    """Return the Issues that the Issue section closes, one line for each."""
    issue = dict(read_sections(body)).get("issue", "")
    return set(re.findall(r"^Closes #(\d+)\s*$", issue, re.M))


def section_problems(body, repository):
    sections = read_sections(body)
    texts = dict(sections)
    for name in map(str.casefold, SECTIONS):
        if [key for key, _ in sections].count(name) > 1:
            yield f"There are two sections with the name {name}."
        if EMPTY.fullmatch(texts.get(name, "")):
            yield f"The section {name} is missing or empty."
    link = rf"(?<![\w/#])#[1-9]|github\.com/{re.escape(repository)}/issues/\d+"
    issue = re.sub(
        r"(?im)^fixes regression from .*", "", texts.get("issue", "")
    )
    if not re.search(link, issue, re.I):
        yield "The section Issue names no Issue."


def closing_problems(texts, body, repository):
    """Find closing words for an Issue that has no line of its own."""
    allowed = declared(body)
    for text in texts:
        for match in CLOSING.finditer(text):
            other = match[1] and match[1].casefold() != repository.casefold()
            if other or match[2] not in allowed:
                yield (
                    f'GitHub reads "{match[0]}" as a request to close. Write '
                    f'"Closes #{match[2]}" on its own line under Issue, or '
                    "use other words."
                )


def bot_problems(labels, commits):
    """Check that only Dependabot wrote its pull request, and its labels."""
    for commit in commits:
        author = (commit["author"] or {}).get("login")
        signed = commit["commit"]["verification"]["verified"]
        if author != BOT or not signed:
            yield f"Dependabot did not write the commit {commit['sha']}."
    for start in ("dependencies", "area:", "priority:"):
        if not any(label["name"].startswith(start) for label in labels):
            yield f"The label {start} is missing."


def problems(event, repository, messages, bot_commits):
    pull = event["pull_request"]
    body = (pull["body"] or "").replace("\r\n", "\n")
    yield from closing_problems(
        [pull["title"], body, *messages], body, repository
    )
    if pull["user"]["login"] == BOT:
        yield from bot_problems(pull["labels"], bot_commits())
    # A person who edits or pushes has to describe the change.
    if not pull["user"]["login"] == event["sender"]["login"] == BOT:
        yield from section_problems(body, repository)


def output(*command):
    return subprocess.run(
        command, check=True, stdout=subprocess.PIPE, text=True
    ).stdout


def report(found):
    for problem in found:
        print(problem)
    return bool(found)


def main(path):
    text = Path(path).read_text(encoding="utf-8")
    if path.endswith(".md"):
        found = [
            *closing_problems([text], text, REPOSITORY),
            *section_problems(text, REPOSITORY),
        ]
        return report(found)
    event = json.loads(text)
    repository = event["repository"]["full_name"]
    pull = event["pull_request"]
    base, head = pull["base"]["sha"], pull["head"]["sha"]

    def bot_commits():
        path = f"repos/{repository}/compare/{base}...{head}?per_page=100"
        pages = json.loads(output("gh", "api", path, "--paginate", "--slurp"))
        return [commit for page in pages for commit in page["commits"]]

    log = output("git", "log", "-z", "--format=%B", f"{base}..{head}")
    found = list(problems(event, repository, log.split("\0"), bot_commits))
    return report(found)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
