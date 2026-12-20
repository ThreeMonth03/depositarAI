"""Check version literals at package and tool consumption sites."""

import json
import os
import re
from collections import Counter
from pathlib import Path

from scripts.ci import dependency_versions, install_policy

BASELINE = Path("scripts/ci/remaining-pin-literals.json")
TOOLS = "scripts/ci/tools.env"
PYTHON_OWNER = "dependencies/pyproject.toml and dependencies/uv.lock"
NPM_MANIFESTS = {
    name.replace("-lock", "") for name in dependency_versions.NPM_LOCKS
}
OWNERS = {
    "python": PYTHON_OWNER,
    "npm": "the two npm lock scopes",
    "os": "a shared distro patch list",
    "tool": TOOLS,
    "helm": "Chart.yaml",
}

# These are executable dependency specifications. Versions in prose, the
# product's own metadata, and runtime compatibility declarations are separate.
VERSION = r"v?\d[\w.+:~!*-]*"
NAME = r"[a-zA-Z0-9_][\w.+-]*"
BOUNDARY = r"""(?<![^\s'"=])"""
PYTHON_PIN = re.compile(
    rf"{BOUNDARY}{NAME}(?:\[[\w,.-]+\])?\s*"
    rf"(?:===?|!=|~=|[<>]=?)\s*{VERSION}"
    rf"|{BOUNDARY}(?:https?|git\+https)://[^\s'\";]*"
    rf"(?:\.whl|@(?:{VERSION}|[a-f0-9]{{40}}))"
)
NPM_PIN = re.compile(
    rf"{BOUNDARY}(?:{NAME}@npm:)?(?:@[\w.-]+/)?{NAME}@[~^<>=]*{VERSION}"
)
OS_PIN = re.compile(rf"{BOUNDARY}{NAME}(?::[\w-]+)?(?:[<>~]?=|[<>~]){VERSION}")
OS_ARCHIVE = re.compile(rf"https?://[^\s'\"]*[_-]{VERSION}\.(?:deb|apk|rpm)\b")
HELM_PIN = re.compile(rf"""--version(?:=|\s+)['"]?[~^<>=]*{VERSION}""")
RELEASE_URL = re.compile(
    rf"(?:https?://(?:[^\s/'\"]+/)+releases/download/|"
    rf"https?://(?:get\.helm\.sh/helm-|nodejs\.org/dist/))"
    rf"{VERSION}[^\s'\"]*"
)
RELEASE_ARG = re.compile(rf"\bgh\s+release\s+download\s+({VERSION})")
OPTIONS = install_policy.OPTIONS
PIN_COMMANDS = (
    (
        "python",
        rf"\b(?:pip[\d.]*|pipx|uv\s+(?:pip|tool)){OPTIONS}\s+install\b",
        PYTHON_PIN,
    ),
    (
        "npm",
        rf"\b(?:npx|npm{OPTIONS}\s+(?:install|i|add|exec|x|update))\b",
        NPM_PIN,
    ),
    (
        "os",
        rf"\b(?:apt(?:-get)?{OPTIONS}\s+install|apk{OPTIONS}\s+add)\b",
        OS_PIN,
    ),
    (
        "helm",
        rf"\bhelm{OPTIONS}\s+(?:pull|fetch|install|upgrade|template|show)\b",
        HELM_PIN,
    ),
)
COMMANDS = tuple(
    (kind, re.compile(command), literal)
    for kind, command, literal in PIN_COMMANDS
)
ARGV_TOOLS = re.compile(
    r"^(?:pip[\d.]*|pipx|uv|npm|npx|apt(?:-get)?|apk|helm|gh)$"
)
LOOKS_RELEVANT = re.compile(
    r"\b(?:pip[\d.]*|pipx|uv|npm|npx|apt(?:-get)?|apk|helm|gh)\b|https?://"
)
PYTHON_REQUIREMENTS = re.compile(r"(?:requirements|constraints).*\.(?:txt|in)")
NPM_FIELDS = (
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "peerDependencies",
)
SHELL_SEPARATOR = re.compile(r"\s+(?:&&|\|\||[|;])|;\s*")


def line_pins(line):
    for command in SHELL_SEPARATOR.split(line):
        for kind, pattern, literal in COMMANDS:
            if match := pattern.search(command):
                for pin in literal.finditer(command, match.end()):
                    yield kind, pin[0].strip()
    for match in OS_ARCHIVE.finditer(line):
        yield "os", match[0]
    for match in RELEASE_URL.finditer(line):
        yield "tool", match[0]
    for match in RELEASE_ARG.finditer(line):
        yield "tool", match[1]


def executable_pins(path, source):
    for block, start in install_policy.command_blocks(
        path, source, argv_tools=ARGV_TOOLS
    ):
        for line, lineno in install_policy.logical_lines(block, start):
            if line.lstrip().startswith("#"):
                continue
            for kind, pin in line_pins(line):
                yield kind, pin, lineno


def npm_manifest_pins(path, manifest):
    if path not in NPM_MANIFESTS:
        for field in NPM_FIELDS:
            for name, spec in manifest.get(field, {}).items():
                pin = f"{name}@{spec}"
                if NPM_PIN.match(pin) or RELEASE_URL.search(spec):
                    yield "npm", pin, 1
    for script in manifest.get("scripts", {}).values():
        yield from executable_pins(path, script)


def scan(path, source):
    file = Path(path)
    if path in {TOOLS, str(BASELINE), *dependency_versions.NPM_LOCKS}:
        return
    if file.name == "package.json":
        yield from npm_manifest_pins(path, json.loads(source))
    elif PYTHON_REQUIREMENTS.fullmatch(file.name):
        for lineno, line in enumerate(source.splitlines(), 1):
            if match := PYTHON_PIN.match(line.lstrip()):
                yield "python", match[0], lineno
    elif LOOKS_RELEVANT.search(source) and (
        file.suffix in install_policy.TEXT_SUFFIXES | {".py", ".md"}
        or file.name.lower() in {"makefile", "gnumakefile"}
        or install_policy.is_dockerfile(file)
        or source.startswith(
            ("#!/bin/sh", "#!/bin/bash", "#!/usr/bin/env bash")
        )
    ):
        yield from executable_pins(path, source)


def inventory(repo):
    for path in filter(
        None, install_policy.git(repo, "ls-files", "-z").split("\0")
    ):
        file = repo / path
        if file.is_file() and not file.is_symlink():
            for kind, pin, line in scan(
                path, file.read_text(errors="replace")
            ):
                yield (path, kind, pin), line


def base_counts(repo, ref, listed):
    if install_policy.git(repo, "ls-tree", ref, "--", str(BASELINE)):
        return read_baseline(
            install_policy.git(repo, "show", f"{ref}:{BASELINE}")
        )
    # On first adoption, every exception must have existed in the base tree.
    result = Counter()
    for path in sorted({path for path, _, _ in listed}):
        if install_policy.git(repo, "ls-tree", ref, "--", path):
            source = install_policy.git(repo, "show", f"{ref}:{path}")
            result.update(
                (path, kind, pin) for kind, pin, _ in scan(path, source)
            )
    return result


def read_baseline(source):
    counts = Counter()
    for path, kind, pin, count in json.loads(source):
        key = (path, kind, pin)
        if (
            kind not in OWNERS
            or not pin
            or type(count) is not int
            or count < 1
            or key in counts
        ):
            raise ValueError(f"{BASELINE}: invalid pin entry for {path}")
        counts[key] = count
    return counts


def ratchet(sites, listed, previous):
    observed = Counter()
    for key, lineno in sites:
        path, kind, pin = key
        observed[key] += 1
        if observed[key] > listed[key]:
            yield (
                f"{path}:{lineno}: {kind} literal {pin} "
                f"belongs in {OWNERS[kind]}"
            )
    for path, kind, pin in sorted(listed - observed):
        yield f"{path}: remove stale {kind} literal {pin} from {BASELINE}"
    for path, kind, pin in sorted(listed - previous):
        yield f"{path}: {kind} literal {pin} grew shrink-only {BASELINE}"


def repository_errors(repo):
    listed = read_baseline((repo / BASELINE).read_text())
    requested = os.getenv("BASE_SHA") or "origin/main"
    base = install_policy.git(
        repo, "merge-base", "--", requested, "HEAD"
    ).strip()
    yield from ratchet(
        inventory(repo), listed, base_counts(repo, base, listed)
    )
