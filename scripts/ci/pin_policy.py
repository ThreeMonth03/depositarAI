"""Check version literals at package and tool consumption sites."""

import json
import re
from pathlib import Path

from scripts.ci import dependency_versions, install_policy

TOOLS = "scripts/ci/tools.env"
OS_PACKAGE_DIR = "scripts/ci/os-packages/"
OS_PACKAGE_LISTS = {
    OS_PACKAGE_DIR + "alpine.packages": ("redis", "nginx"),
    OS_PACKAGE_DIR + "bookworm.packages": ("runtime",),
    OS_PACKAGE_DIR + "noble.packages": ("ci", "runtime"),
}
PYTHON_OWNER = "dependencies/pyproject.toml and dependencies/uv.lock"
NPM_MANIFESTS = {
    name.replace("-lock", "") for name in dependency_versions.NPM_LOCKS
}
OWNERS = {
    "python": PYTHON_OWNER,
    "npm": "the two npm lock scopes",
    "os": OS_PACKAGE_DIR,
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
OS_SPEC = re.compile(r"([a-z0-9][a-z0-9_.+-]*)(>=|=)([0-9][\w.+:~-]*)")
SNAPSHOT = r"[0-9]{8}T[0-9]{6}Z"
SNAPSHOT_ASSIGNMENT = re.compile(rf"snapshot={SNAPSHOT}")
SNAPSHOT_URL = re.compile(rf"https://snapshot\.ubuntu\.com/ubuntu/{SNAPSHOT}/")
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
        rf"\b(?:apt(?:-get)?{OPTIONS}\s+install|apk{OPTIONS}\s+add"
        r"|apt_install|install-os-packages\.sh)\b",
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
    r"\b(?:pip[\d.]*|pipx|uv|npm|npx|apt(?:-get)?|apk|helm|gh|apt_install)\b"
    r"|https?://|install-os-packages\.sh|snapshot="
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
    for pattern in (OS_ARCHIVE, SNAPSHOT_URL, SNAPSHOT_ASSIGNMENT):
        for match in pattern.finditer(line):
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


def os_data_pins(source):
    for lineno, line in enumerate(source.splitlines(), 1):
        spec = line.strip()
        if OS_PIN.fullmatch(spec) or SNAPSHOT_ASSIGNMENT.fullmatch(spec):
            yield "os", spec, lineno


def scan(path, source):
    file = Path(path)
    if path in {
        TOOLS,
        *dependency_versions.NPM_LOCKS,
        *OS_PACKAGE_LISTS,
    }:
        return
    if file.suffix == ".packages":
        yield from os_data_pins(source)
    elif file.name == "package.json":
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
                yield path, line, kind, pin


def pin_errors(pins):
    for path, lineno, kind, pin in pins:
        yield (
            f"{path}:{lineno}: {kind} literal {pin} belongs in {OWNERS[kind]}"
        )


def os_profile_errors(path, profile, lines):
    expected = "=" if profile == "ci" else ">="
    if profile == "ci":
        if not lines or not SNAPSHOT_ASSIGNMENT.fullmatch(lines[0]):
            yield f"{path}: start [ci] with an Ubuntu snapshot timestamp"
        else:
            lines = lines[1:]
    if not lines:
        yield f"{path}: [{profile}] has no packages"
    names = set()
    for line in lines:
        match = OS_SPEC.fullmatch(line)
        if not match or match[2] != expected or match[1] in names:
            yield f"{path}: invalid [{profile}] package specification {line}"
        else:
            names.add(match[1])
    if profile == "ci" and "ca-certificates" not in names:
        yield f"{path}: [ci] requires ca-certificates to bootstrap HTTPS"


def os_list_errors(path, source):
    profiles = {}
    lines = None
    for line in source.splitlines():
        if not line or line.startswith("#"):
            continue
        if re.fullmatch(r"\[[a-z]+\]", line) and line[1:-1] not in profiles:
            lines = profiles.setdefault(line[1:-1], [])
        elif lines is None:
            yield f"{path}: expected a package profile before {line}"
        else:
            lines.append(line)
    if set(profiles) != set(OS_PACKAGE_LISTS[path]):
        yield f"{path}: expected package profiles {OS_PACKAGE_LISTS[path]}"
    for profile, lines in profiles.items():
        yield from os_profile_errors(path, profile, lines)


def repository_errors(repo):
    for path in OS_PACKAGE_LISTS:
        yield from os_list_errors(path, (repo / path).read_text())
    yield from pin_errors(inventory(repo))
