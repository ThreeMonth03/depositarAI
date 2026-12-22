"""Ratchet the direct install and download commands still in the repository."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import yaml

from scripts.ci import programs_in_strings
from scripts.ci.duplication import renamed_paths

BASELINE = Path("scripts/ci/remaining-install-sites.json")
BASELINE_VERSION = 2
INSTALLERS = {
    "scripts/ci/install-common.sh": {"download"},
    "deploy/docker/extractor/install-jars.sh": {"download"},
    "scripts/ci/install-checkout-tests.sh": {"pip"},
    "scripts/ci/install-npm.sh": {"npm"},
    "scripts/ci/install-os-packages.sh": {"apt", "apk"},
    "scripts/ci/install_python_profile.py": {"pip"},
}
# Bind probes with generated arguments to their reviewed source. The gateway
# config contains one URL and two headers. The antibot probe passes the
# authority as one Host header argument.
REVIEWED_PYTHON_PROBES = {
    "tests/integration/public_entry/preflight.py": (
        "curl",
        "c7c25a55ea8d33a64548d264ec0237338b3d5fb4f930e69662ce0f5ab4798a02",
    ),
    "tests/support/public_entry_antibot.py": (
        "wget",
        "c5bd0266cad9a47dd0c8bb5aa9d8fbc444e02e946bd453faa3b65383938327da",
    ),
}
DOCUMENT_SOURCE = "search/operations/documents/source.py"
# The runner captures bytes through bounded Python pipes with no shell.
DOCUMENT_FETCH_RUNNER = (
    "f27de7118419ae29159e890c8ce94e3fd2cb397aeac540124093512913eed14b"
)
DOCUMENT_FETCH_ARGS = (
    repr("curl"),
    *map(
        repr,
        shlex.split(
            "-q --globoff --silent --show-error --fail --include "
            "--proxy '' --noproxy '*' --proto =https --proto-redir =https "
            "--max-redirs 0 --connect-timeout 5 --max-time"
        ),
    ),
    "str(DEADLINE_SECONDS)",
    repr("--max-filesize"),
    "str(MAX_FILE_BYTES)",
    *map(
        repr,
        shlex.split(
            "--header 'Accept-Encoding: identity' "
            "--user-agent depositar-resource-profile/1"
        ),
    ),
    "resource['url']",
)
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
# Keep quoting until shell expansion has been ruled out.
WORD = r"""(?:'[^']*'|"[^"\\$`]*"|[^\s'"\\$`|<>&;(){}\[\]*?])+"""
SHELL_WORD = re.compile(rf"\s+({WORD})(?=\s|[|<>&;()]|$)")
SHELL_END = re.compile(rf"\s*(?:\d*>>?\s*{WORD}\s*)*(?=[|&;)]|#|$)")
SHELL_ARRAY_TOKENS = re.compile(
    r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|(?<!\S)#[^\n]*|"""
    r"""(?P<array>\b[A-Za-z_]\w*\+?=\()|[()]"""
)
APPENDS_ARGUMENTS = re.compile(
    r"""(?:^|[/\s'"])(?:xargs|-exec(?:dir)?)['"]?\s"""
)
INTERPRETER = r"(?:\S*/)?(?:bash|sh|eval|source)\b"
INTERPRETER_PIPE = re.compile(rf"\|&?\s*{INTERPRETER}")
INTERPRETER_SUBSTITUTION = re.compile(
    rf"(?:^|[;&|]\s*){INTERPRETER}[^;&|]*[<$]\(\s*$"
)
URL = re.compile(r"https?://\S+")
NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
TEXT = re.compile(r"[^@].*")
DEV_NULL = re.compile("/dev/null")
HEADER_OUTPUT = re.compile("/dev/null|-")
WRITE_OUT = re.compile(
    r"(?!@)(?:[^%]|%%|%\{(?:http_code|(?:time|size)_[a-z_]+)\})*"
)
HELM_ACTION = re.compile(
    r"""{{(?:[^}"`]|"(?:\\.|[^"\\])*"|`[^`]*`|}(?!}))*}}"""
)
HELM_DOWNLOAD = re.compile(r"""(?<![\w.-])(curl|wget)(?=[\s"'`]|$)""")
INFO = {"--version", "--help"}
PROBE_FLAGS = {
    "curl": re.compile(
        r"-[fsSkLIq]+|--(?:fail|silent|show-error|head|disable|globoff|location)"
    ),
    "wget": re.compile(r"-q+|--(?:spider|quiet)"),
}
PROBE_OPTIONS = {
    "curl": {
        "--max-time": NUMBER,
        "--connect-timeout": NUMBER,
        "--retry": NUMBER,
        "-H": TEXT,
        "--header": TEXT,
        "-w": WRITE_OUT,
        "--write-out": WRITE_OUT,
        "--cacert": TEXT,
        "--resolve": TEXT,
        "--connect-to": TEXT,
        "--cert": TEXT,
        "--key": TEXT,
        "--noproxy": TEXT,
        "-D": HEADER_OUTPUT,
        "--dump-header": HEADER_OUTPUT,
        "-X": re.compile(r"GET|HEAD"),
        "--request": re.compile(r"GET|HEAD"),
        "-o": DEV_NULL,
        "--output": DEV_NULL,
    },
    "wget": {
        "-T": NUMBER,
        "--timeout": NUMBER,
        "--header": TEXT,
        "-O": DEV_NULL,
        "--output-document": DEV_NULL,
        "-o": DEV_NULL,
        "--output-file": DEV_NULL,
        "-a": DEV_NULL,
        "--append-output": DEV_NULL,
    },
}
WGET_BODY_DISCARD = {"-O", "--output-document", "--spider"}
WGET_LOG_DISCARD = {"-o", "--output-file", "-a", "--append-output", "--quiet"}
QUOTED_VARIABLE = r'"\$[a-zA-Z_][a-zA-Z_0-9]*"'
# Match the whole line. The credential pipe requires /dev/stdin as netrc.
OPERATOR_JSON_READ = re.compile(
    r"(?P<stdin_netrc>printf\s+'machine %s login admin password %s\\n'\s+"
    rf"{QUOTED_VARIABLE}\s+{QUOTED_VARIABLE}\s+\|\s+)?"
    r"curl\s+--disable\s+--fail\s+--silent\s+--show-error\s+"
    r"--max-time\s+[1-9][0-9]*\s+--max-filesize\s+[1-9][0-9]*\s+"
    r"--noproxy\s+'\*'\s+--proto\s+'=https'\s+"
    rf"--cacert\s+{QUOTED_VARIABLE}\s+--netrc-file\s+"
    rf"(?(stdin_netrc)/dev/stdin|{QUOTED_VARIABLE})\s+"
    rf"(?:--connect-to\s+{QUOTED_VARIABLE}\s+)?"
    r"(?:--header\s+'Content-Type: application/json'\s+"
    rf"--data-raw\s+{QUOTED_VARIABLE}\s+)?"
    rf"--url\s+{QUOTED_VARIABLE}\s+\|\s+jq\s+-e\s+"
    rf"(?:--arg\s+[a-zA-Z_][a-zA-Z_0-9]*\s+{QUOTED_VARIABLE}\s+)*"
    r"'[^']+'\s+>/dev/null"
)
FENCE = re.compile(
    r"(?ms)^([ \t]*)(?P<fence>(?P<marker>\x60|~)(?P=marker){2,})"
    r"(?:sh|bash|shell|zsh|console|make|dockerfile)[^\n]*\n"
    r"(?P<body>.*?)^\1(?P=fence)(?P=marker)*[ \t]*$"
)
RUN = re.compile(r"(?i)^\s*RUN\s+(.*)$")
HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?")
DOCKER_FLAGS = re.compile(r"^(?:--\S+\s+)+")
ARGV_TOOLS = re.compile(r"^(?:pip[0-9.]*|npm|curl|wget|apt-get|apk|gh)$")


class Site(NamedTuple):
    path: str
    command: str
    fingerprint: str


class Argv(str):
    """Keep literal argument boundaries in a searchable command line."""

    words: list[str]
    literal: bool

    def __new__(cls, words: list[str], *, literal: bool = True):
        argv = super().__new__(cls, " ".join(words))
        argv.words = words
        argv.literal = literal
        return argv


def logical_lines(source: str, start: int = 1):
    parts = []
    first = start
    for lineno, line in enumerate(source.splitlines(), start):
        if not parts:
            first = lineno
        # A comment ends at its newline, even after a backslash.
        comment = not parts and line.lstrip().startswith("#")
        if line.endswith("\\") and not comment:
            parts.append(line[:-1])
            continue
        yield " ".join([*parts, line]), first
        parts.clear()
    if parts:
        yield " ".join(parts), first


def shell_args(tail: str) -> list[str]:
    args = []
    offset = 0
    while not (end := SHELL_END.match(tail, offset)):
        word = SHELL_WORD.match(tail, offset)
        if word is None:
            return []
        args.append(shlex.split(word[1])[0])
        offset = word.end()
    return [] if INTERPRETER_PIPE.match(tail, end.end()) else args


def probe_arguments(tool: str, argv: list[str]):
    words = iter(argv)
    for word in words:
        if not word.startswith("-") or word in INFO:
            yield word, ""
            continue
        if PROBE_FLAGS[tool].fullmatch(word):
            yield word, ""
            continue
        if word.startswith("--"):
            name, equals, value = word.partition("=")
        else:
            name, value = word[:2], word[2:]
            equals = ""
        if not equals and not value:
            value = next(words, "")
        pattern = PROBE_OPTIONS[tool].get(name)
        if pattern is None or not pattern.fullmatch(value):
            raise ValueError("unrecognized probe argument")
        yield name, value


def is_probe(tool: str, argv: list[str]) -> bool:
    try:
        arguments = list(probe_arguments(tool, argv))
    except ValueError:
        return False
    flags = {name for name, _ in arguments if name.startswith("-")}
    if flags & INFO:
        return True
    targets = [name for name, _ in arguments if not name.startswith("-")]
    if not targets or not all(URL.fullmatch(target) for target in targets):
        return False
    if tool == "wget":
        quiet = not flags.isdisjoint(WGET_LOG_DISCARD) or any(
            flag.startswith("-q") for flag in flags
        )
        return quiet and not flags.isdisjoint(WGET_BODY_DISCARD)
    # Both a regular transfer and HEAD can write a response to stdout.
    # Curl binds each output option to one URL argument.
    return len(targets) == 1 and bool(flags & {"-o", "--output"})


def site(path: str, command: str, line: str) -> Site:
    fingerprint = hashlib.sha256(" ".join(line.split()).encode()).hexdigest()
    return Site(path, command, fingerprint)


def command_sites(path: str, text: str, start: int):
    for line, lineno in logical_lines(text, start):
        line = line.strip()
        if path.endswith(".md") and OPERATOR_JSON_READ.fullmatch(line):
            continue
        if line and not line.startswith("#"):
            for command in site_commands(path, text, line):
                yield site(path, command, line), lineno


def shell_array_spans(text: str):
    opening = None
    depth = 0
    for token in SHELL_ARRAY_TOKENS.finditer(text):
        if token.lastgroup == "array":
            if opening is None:
                opening = token
            depth += 1
        elif opening is not None and token[0] in {"(", ")"}:
            depth += 1 if token[0] == "(" else -1
            if depth == 0:
                yield opening, token.start(), token.end()
                opening = None
    if opening is not None:
        yield opening, len(text), len(text)


def shell_array_sites(path: str, text: str, start: int):
    parts = []
    offset = 0
    for opening, close, end in shell_array_spans(text):
        lineno = start + text.count("\n", 0, opening.start())
        body = " ".join(
            line
            for line, _ in logical_lines(text[opening.end() : close])
            if not line.lstrip().startswith("#")
        )
        # Array elements may become only part of a later command.
        yield from command_sites(path, Argv([body], literal=False), lineno)
        parts.append(text[offset : opening.start()])
        parts.append(re.sub(r"[^\n]", " ", text[opening.start() : end]))
        offset = end
    return "".join([*parts, text[offset:]])


def site_commands(path: str, text: str, line: str):
    allowed = INSTALLERS.get(path, ())
    bare = line.strip("'\"")
    if not path.endswith(".py") and bare in {"curl", "wget"}:
        if "download" not in allowed:
            yield bare
        return
    for match in COMMANDS.finditer(line):
        kind = match.lastgroup
        assert kind is not None
        if kind in allowed:
            continue
        command = match[kind]
        if kind == "download" and is_probe(
            command, download_args(text, command, line, match)
        ):
            continue
        yield command


def download_args(
    text: str, tool: str, line: str, match: re.Match[str]
) -> list[str]:
    prefix = line[: match.start()]
    if APPENDS_ARGUMENTS.search(prefix) or INTERPRETER_SUBSTITUTION.search(
        prefix
    ):
        return []
    if isinstance(text, Argv):
        if text.literal:
            for index, word in enumerate(text.words):
                if word.rsplit("/", 1)[-1] == tool:
                    return text.words[index + 1 :]
        return []
    return shell_args(line[match.end("download") :].lstrip("'\""))


def python_argv(
    node: ast.List | ast.Tuple, parent: ast.AST, argv_tools: re.Pattern[str]
) -> Argv | None:
    args = [programs_in_strings.literal(el)[0] or "$value" for el in node.elts]
    if not any(argv_tools.fullmatch(arg.rsplit("/", 1)[-1]) for arg in args):
        return None
    literal = (
        isinstance(node, ast.List)
        and isinstance(parent, ast.Call)
        and all(
            isinstance(el, ast.Constant) and isinstance(el.value, str)
            for el in node.elts
        )
    )
    return Argv(args, literal=literal)


def python_text(node: ast.AST, parent: ast.AST | None) -> str:
    text, parameters = programs_in_strings.literal(node)
    if text in {"curl", "wget"}:
        return ""
    if parameters or isinstance(
        parent,
        (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.BinOp, ast.NamedExpr),
    ):
        return Argv([text], literal=False)
    return text


def python_commands(path: str, source: str, *, argv_tools):
    tree = ast.parse(source, filename=path)
    parents = {
        child: node
        for node in ast.walk(tree)
        for child in ast.iter_child_nodes(node)
    }
    for node, parent in parents.items():
        if isinstance(parent, (ast.JoinedStr, ast.Expr)):
            continue
        if isinstance(node, (ast.List, ast.Tuple)):
            owner = (
                parents[parent] if isinstance(parent, ast.keyword) else parent
            )
            text = python_argv(node, owner, argv_tools)
        elif isinstance(node, (ast.Constant, ast.JoinedStr)):
            text = python_text(node, parent)
        else:
            continue
        if text:
            yield text, node.lineno


def heredoc_body(
    lines: Iterator[tuple[str, int]], terminator: str, start: int
) -> str:
    parts = []
    previous = start
    for line, lineno in lines:
        if line.strip() == terminator:
            break
        parts.extend(("\n" * (lineno - previous), line))
        previous = lineno
    return "".join(parts)


def docker_commands(source: str):
    lines = logical_lines(source)
    for line, lineno in lines:
        match = RUN.match(line)
        if match is None:
            continue
        command = DOCKER_FLAGS.sub("", match[1])
        if script := HEREDOC.search(command):
            yield command[: script.start()], lineno
            yield heredoc_body(lines, script[1], lineno), lineno
        elif command.startswith("["):
            yield Argv(json.loads(command)), lineno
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
            yield match["body"], source.count("\n", 0, match.start("body")) + 1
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


def reviewed_probe_lines(path: str, source: str, digest: str) -> range:
    for node in ast.walk(ast.parse(source, filename=path)):
        if isinstance(node, (ast.FunctionDef, ast.List)):
            region = ast.get_source_segment(source, node)
            if region and (
                hashlib.sha256(region.encode()).hexdigest() == digest
            ):
                return range(node.lineno, (node.end_lineno or node.lineno) + 1)
    return range(0)


def document_fetch_call(node: ast.expr) -> tuple[Site, int] | None:
    if (
        not isinstance(node, ast.Call)
        or not isinstance(node.func, ast.Name)
        or node.func.id != "_run"
        or node.keywords
        or len(node.args) != 1
    ):
        return None
    (args,) = node.args
    if not isinstance(args, ast.List) or (
        tuple(map(ast.unparse, args.elts)) != DOCUMENT_FETCH_ARGS
    ):
        return None
    argv = python_argv(args, node, ARGV_TOOLS)
    assert argv is not None
    return site(DOCUMENT_SOURCE, "curl", argv), args.lineno


def document_fetch_site(source: str) -> tuple[Site, int] | None:
    functions = {
        node.name: node
        for node in ast.parse(source, filename=DOCUMENT_SOURCE).body
        if isinstance(node, ast.FunctionDef)
    }
    runner = functions.get("_run")
    fetch = functions.get("fetch")
    if runner is None or fetch is None:
        return None
    region = ast.get_source_segment(source, runner)
    if (
        region is None
        or hashlib.sha256(region.encode()).hexdigest() != DOCUMENT_FETCH_RUNNER
    ):
        return None
    sites = [
        finding
        for statement in fetch.body
        if isinstance(statement, ast.Assign)
        and (finding := document_fetch_call(statement.value)) is not None
    ]
    return sites[0] if len(sites) == 1 else None


def unreviewed_commands(path: str, source: str):
    data_fetch = (
        document_fetch_site(source) if path == DOCUMENT_SOURCE else None
    )
    tool, digest = REVIEWED_PYTHON_PROBES.get(path, ("", ""))
    reviewed = (
        reviewed_probe_lines(path, source, digest) if digest else range(0)
    )
    for block, lineno in command_blocks(path, source):
        if not isinstance(block, Argv):
            block = yield from shell_array_sites(path, block, lineno)
        for finding, line in command_sites(path, block, lineno):
            if (finding, line) == data_fetch:
                data_fetch = None
            elif finding.command != tool or line not in reviewed:
                yield finding, line


def scan(path: str, source: str):
    file = Path(path)
    if not (
        file.suffix in TEXT_SUFFIXES | {".py", ".md", ".tpl"}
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
    if "templates" in file.parts and "{{" in source:
        source = yield from template_downloads(path, source)
    yield from unreviewed_commands(path, source)


def template_downloads(path: str, source: str):
    # The renderer can assemble arguments across actions and variables.
    # A downloader in an action has no proven literal argument list.
    def mask(action: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", action[0])

    for action in HELM_ACTION.finditer(source):
        lineno = source.count("\n", 0, action.start()) + 1
        for match in HELM_DOWNLOAD.finditer(action[0]):
            yield site(path, match[1], action[0]), lineno
    return HELM_ACTION.sub(mask, source)


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True)


def inventory(repo: Path):
    for path in git(repo, "ls-files", "-z").split("\0"):
        file = repo / path
        if file.is_file() and not file.is_symlink():
            yield from scan(path, file.read_text(errors="replace"))


def baseline_document(source: str, *, legacy: bool = False):
    document = json.loads(source)
    if legacy and isinstance(document, list):
        return 1, document
    if (
        not isinstance(document, dict)
        or document.get("version") != BASELINE_VERSION
    ):
        raise ValueError(f"{BASELINE}: unsupported policy version")
    return document["version"], document["sites"]


def baseline_counts(rows) -> Counter[Site]:
    result: Counter[Site] = Counter()
    for path, command, fingerprint, count, phase in rows:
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
        version, rows = baseline_document(
            git(repo, "show", f"{base}:{BASELINE}"), legacy=True
        )
        if version == BASELINE_VERSION:
            return baseline_counts(rows)
    # When adopting the policy, count only exact sites present on the base.
    # Once both trees use the same version, the baseline can only shrink.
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
    _, rows = baseline_document((repo / BASELINE).read_text())
    listed = baseline_counts(rows)
    previous = inherited(
        repo, base or os.getenv("BASE_SHA") or "origin/main", listed
    )
    ref = base or os.getenv("BASE_SHA") or "origin/main"
    moved = renamed_paths(
        repo, git(repo, "merge-base", "--", ref, "HEAD").strip()
    )
    remapped = Counter(
        {
            site._replace(path=moved.get(site.path, site.path)): count
            for site, count in previous.items()
        }
    )
    yield from ratchet(inventory(repo), listed, remapped)


def prune(repo: Path) -> list[str]:
    path = repo / BASELINE
    source = path.read_text()
    version, previous_rows = baseline_document(source)
    listed = baseline_counts(previous_rows)
    sites = list(inventory(repo))
    observed = Counter(site for site, _ in sites)
    errors = list(ratchet(sites, listed & observed, listed))
    if errors:
        return errors
    rows = [
        [name, command, fingerprint, count, phase]
        for name, command, fingerprint, _, phase in previous_rows
        if (count := observed[Site(name, command, fingerprint)])
    ]
    entries = ",\n".join("    " + json.dumps(row) for row in rows)
    if entries:
        entries = f"\n{entries}\n  "
    path.write_text(
        f'{{\n  "version": {version},\n  "sites": [{entries}]\n}}\n'
    )
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prune", action="store_true", help="drop stale baseline entries"
    )
    args = parser.parse_args()
    repo = Path.cwd()
    errors = prune(repo) if args.prune else list(repository_errors(repo))
    for error in errors:
        print(error, file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
