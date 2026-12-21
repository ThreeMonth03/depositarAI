"""Ratchet the direct install and download commands still in the repository."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import yaml

from scripts.ci import programs_in_strings

BASELINE = Path("scripts/ci/remaining-install-sites.json")
INSTALLERS = {
    "scripts/ci/install-common.sh": {"download"},
    "scripts/ci/install-checkout-tests.sh": {"pip"},
    "scripts/ci/install-npm.sh": {"npm"},
    "scripts/ci/install-os-packages.sh": {"apt", "apk"},
    "scripts/ci/install_python_profile.py": {"pip"},
}
TEXT_SUFFIXES = {
    ".sh",
    ".bash",
    ".mk",
    ".yml",
    ".yaml",
    ".toml",
    ".json",
    ".js",
    ".cjs",
    ".mjs",
    ".ts",
    ".tsx",
}
OPTIONS = r"""['"]?(?:\s+-[^\s'"]+(?:\s+[^\s'";&|]+)?)*?"""
COMMANDS = re.compile(
    r"(?<![\w.-])(?:"
    rf"(?P<pip>pip(?:[0-9]+(?:\.[0-9]+)?)?){OPTIONS}\s+install\b|"
    rf"(?P<npm>npm){OPTIONS}\s+(?:ci|install)\b|"
    rf"(?P<apt>apt-get){OPTIONS}\s+install\b|"
    rf"(?P<apk>apk){OPTIONS}\s+add\b|"
    r"""(?P<release>gh)['"]?\s+release\s+download\b|"""
    r"""(?P<download>curl|wget)['"]?\s+"""
    r"""(?=['"]?(?:[-$/]|https?://|[\w.-]+\.[a-z]))"""
    r")"
)
DISCARD_OUTPUT = {
    "curl": r"""(?:-o['"]?\s*|--output(?:['"]?\s+|=))""",
    "wget": r"""(?:-O['"]?\s*|--output-document(?:['"]?\s+|=))""",
}
PROBE = {
    command: re.compile(
        rf"""(?<!\S)['"]?{option}['"]?/dev/null['"]?(?=\s|$)"""
    )
    for command, option in DISCARD_OUTPUT.items()
}
INFO = re.compile(r"(?<!\S)--(?:version|help)(?=\s|$)")
CURL_HEAD = re.compile(r"(?<!\S)(?:-I|--head)(?=\s|$)")
FENCE = re.compile(
    r"(?ms)^([ \t]*)\x60{3,}(?:sh|bash|shell|zsh|console|make|dockerfile)"
    r"[^\n]*\n(.*?)^\1\x60{3,}[ \t]*$"
)
RUN = re.compile(r"(?i)^\s*RUN\s+(.*)$")
HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?")
DOCKER_FLAGS = re.compile(r"^(?:--\S+\s+)+")
ARGV_TOOLS = re.compile(r"^(?:pip[0-9.]*|npm|curl|wget|apt-get|apk|gh)$")


class Site(NamedTuple):
    path: str
    command: str
    fingerprint: str


def logical_lines(source: str, start: int = 1):
    parts = []
    first = start
    for lineno, line in enumerate(source.splitlines(), start):
        if not parts:
            first = lineno
        if line.endswith("\\"):
            parts.append(line[:-1])
            continue
        yield " ".join([*parts, line]), first
        parts.clear()
    if parts:
        yield " ".join(parts), first


def is_probe(tool: str, args: str) -> bool:
    return bool(
        INFO.search(args)
        or (tool == "curl" and CURL_HEAD.search(args))
        or PROBE[tool].search(args)
    )


def command_sites(path: str, text: str, start: int):
    for line, lineno in logical_lines(text, start):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for match in COMMANDS.finditer(line):
            kind = match.lastgroup
            assert kind is not None
            command = match[kind]
            if kind in INSTALLERS.get(path, ()):
                continue
            if kind == "download":
                # Discarded responses and HEAD requests are runtime probes.
                args = re.split(r"\s+(?:&&|\|\||[|;])", line[match.end() :])[0]
                if is_probe(command, args):
                    continue
            fingerprint = hashlib.sha256(
                " ".join(line.split()).encode()
            ).hexdigest()
            yield Site(path, command, fingerprint), lineno


def python_commands(path: str, source: str, *, argv_tools):
    tree = ast.parse(source, filename=path)
    skip = {
        id(part)
        for node in ast.walk(tree)
        if isinstance(node, ast.JoinedStr)
        for part in node.values
    }
    skip.update(
        id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)
    )
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, (ast.List, ast.Tuple)):
            args = [programs_in_strings.literal(el)[0] for el in node.elts]
            if any(
                argv_tools.fullmatch(arg.rsplit("/", 1)[-1]) for arg in args
            ):
                yield " ".join(arg or "$value" for arg in args), node.lineno
        elif isinstance(node, (ast.Constant, ast.JoinedStr)):
            text, _ = programs_in_strings.literal(node)
            if text:
                yield text, node.lineno


def docker_commands(source: str):
    terminator = None
    for line, lineno in logical_lines(source):
        if terminator:
            if line.strip() == terminator:
                terminator = None
            else:
                yield line, lineno
        elif match := RUN.match(line):
            command = DOCKER_FLAGS.sub("", match[1])
            if script := HEREDOC.search(command):
                yield command[: script.start()], lineno
                terminator = script[1]
            elif command.startswith("["):
                yield " ".join(json.loads(command)), lineno
            else:
                yield command, lineno


def command_blocks(path: str, source: str, *, argv_tools=ARGV_TOOLS):
    file = Path(path)
    if file.suffix == ".py":
        yield from python_commands(path, source, argv_tools=argv_tools)
    elif programs_in_strings.is_github_yaml(path):
        for root in yaml.compose_all(source):
            limit = programs_in_strings.github_run_limit(path, root)
            for node, _ in programs_in_strings.github_runs(path, root, limit):
                yield node.value, node.start_mark.line + 1
    elif file.suffix == ".md":
        for match in FENCE.finditer(source):
            yield match[2], source.count("\n", 0, match.start(2)) + 1
    elif is_dockerfile(file):
        yield from docker_commands(source)
    else:
        yield source, 1


def is_dockerfile(path: Path) -> bool:
    return not path.name.endswith(".dockerignore") and (
        path.name == "Dockerfile"
        or path.name.startswith("Dockerfile.")
        or path.name.endswith(".Dockerfile")
    )


def scan(path: str, source: str):
    file = Path(path)
    if not (
        file.suffix in TEXT_SUFFIXES | {".py", ".md"}
        or file.name.lower() in {"makefile", "gnumakefile"}
        or is_dockerfile(file)
        or source.startswith(
            ("#!/bin/sh", "#!/bin/bash", "#!/usr/bin/env bash")
        )
    ):
        return
    if not re.search(
        r"\b(?:pip[0-9.]*|npm|curl|wget|apt-get|apk|gh)\b", source
    ):
        return
    for block, lineno in command_blocks(path, source):
        yield from command_sites(path, block, lineno)


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True)


def inventory(repo: Path):
    for path in git(repo, "ls-files", "-z").split("\0"):
        file = repo / path
        if file.is_file() and not file.is_symlink():
            yield from scan(path, file.read_text(errors="replace"))


def read_baseline(source: str) -> Counter[Site]:
    result: Counter[Site] = Counter()
    for path, command, fingerprint, count, phase in json.loads(source):
        site = Site(path, command, fingerprint)
        if (
            site in result
            or type(count) is not int
            or count < 1
            or phase not in {1, 2, 3, 4, 5}
            or not re.fullmatch("[0-9a-f]{64}", fingerprint)
        ):
            raise ValueError(f"{BASELINE}: invalid #1019 entry for {path}")
        result[site] = count
    return result


def inherited(repo: Path, ref: str, listed: Counter[Site]) -> Counter[Site]:
    base = git(repo, "merge-base", "--", ref, "HEAD").strip()
    if git(repo, "ls-tree", base, "--", str(BASELINE)):
        return read_baseline(git(repo, "show", f"{base}:{BASELINE}"))
    # Adoption can only register occurrences already present on the base.
    counts: Counter[Site] = Counter()
    for path in sorted({site.path for site in listed}):
        if git(repo, "ls-tree", base, "--", path):
            counts.update(
                site
                for site, _ in scan(path, git(repo, "show", f"{base}:{path}"))
            )
    return counts


def ratchet(sites, listed: Counter[Site], previous: Counter[Site]):
    observed: Counter[Site] = Counter()
    for site, lineno in sites:
        observed[site] += 1
        if observed[site] > listed[site]:
            yield (
                f"{site.path}:{lineno}: direct {site.command} command "
                "belongs in a shared installer"
            )
    for site in sorted(listed - observed):
        yield f"{site.path}: remove stale {site.command} entry from {BASELINE}"
    for site in sorted(listed - previous):
        yield f"{site.path}: {site.command} entry grew shrink-only {BASELINE}"


def repository_errors(repo: Path, base: str | None = None):
    listed = read_baseline((repo / BASELINE).read_text())
    previous = inherited(
        repo, base or os.getenv("BASE_SHA") or "origin/main", listed
    )
    yield from ratchet(inventory(repo), listed, previous)
