"""Compare what `install` says when it stops with the pages about it."""

import ast
import json
import re
import shutil
import subprocess
import sys
import textwrap
from itertools import chain
from pathlib import Path

import pytest

from depositarai.operations.deployment.refresh.explain import _ADVICE
from depositarai.operations.deployment.refresh.record import JOURNAL_MISSING
from depositarai.operations.metadata_sync.failures import FAILURE_DESCRIPTIONS
from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
GUIDE = ROOT / "docs/guide"
SOURCE = ROOT / "src/depositarai"
# Each program of the installation that stops with a message of its own. The
# copy of the metadata has codes, and the release has a table of its own.
PROGRAMS = [
    *SOURCE.glob("operations/deployment/install/*.py"),
    *SOURCE.glob("operations/catalog/*.py"),
    SOURCE / "operations/deployment/opensearch_tls.py",
    SOURCE / "operations/shared/agent_files.py",
    SOURCE / "operations/shared/source_identity.py",
    SOURCE / "operations/shared/openssl.py",
    SOURCE / "private_io.py",
    SOURCE / "secrets.py",
]
# What a function adds to a message, or what needs no explanation
NOT_ALONE = {
    "…: …",
    "The installation stopped: …\n…\n",
    "\n… goes on from here.\n",
}
# What Helm, Kubernetes, Python and the functions for many programs say
OTHERS = {
    "Unknown setting",
    "invalid setting",
    "nameOverride: the commands set this. Delete it from your settings.",
    "agents: expected settings below this line. Without any, delete it.",
    "values don't meet the specifications of the schema",
    "storage.folder: write the full path in place of ~",
    "model_source_ancestor_unsafe",
    "model_destination_directory_unsafe",
    "site.… (…): expected …",
    "site.… is missing: …",
    "site (…): unknown key …",
    "site.fields (…): unknown field …",
    "… isn't on your PATH",
    "The reranker's files are missing or damaged in …",
    "the Secret … has no …",
    "helm … failed",
    "kubectl … failed",
    "returned non-zero exit status",
    "No such file or directory",
    "Permission denied",
    "No space left on device",
    "local_tls_peer_invalid",
    "invalid public metadata cache marker",
    "the timer stays off until you give the result of a passed comparison …",
    "public_entry_network_limits_invalid",
    "identity.embeddingManifest must be … or …",
    "catalog_embedding_mismatch: …",
    "The catalog needs a newer version of the program. …",
    JOURNAL_MISSING,
}


def text(node):
    """Return a message, with a sign for each part that can differ."""
    if isinstance(node, ast.JoinedStr):
        parts = (getattr(part, "value", "") for part in node.values)
        return "".join(p if isinstance(p, str) else "…" for p in parts)
    value = getattr(node, "value", None)
    return value if isinstance(value, str) else ""


def choices(node):
    """Return each value that an expression can have."""
    if isinstance(node, ast.IfExp):
        return choices(node.body) + choices(node.orelse)
    return [node]


def values(tree, name):
    """Yield what the file writes into a variable or a parameter."""
    nodes, places = [*ast.walk(tree)], {}
    for node in nodes:
        if isinstance(node, ast.FunctionDef):
            names = [argument.arg for argument in node.args.args]
            places |= {node.name: names.index(name)} if name in names else {}
        targets = getattr(node, "targets", [])
        if name in [getattr(target, "id", "") for target in targets]:
            yield from choices(node.value)
    for node in nodes:
        if isinstance(node, ast.Call):
            place = places.get(ast.unparse(node.func), len(node.args))
            yield from node.args[place : place + 1]


def stated(node):
    """Return the message with which this call stops, if it is such a call."""
    if not isinstance(node, ast.Call):
        return []
    name = ast.unparse(node.func)
    if name in {"_require", "parser.exit"}:
        return node.args[1:2]
    return node.args[:1] if name.endswith("Error") else []


def messages(sources=None):
    """Collect each message with which a program of the installation stops."""
    found = set()
    for source in sources or [file.read_text() for file in PROGRAMS]:
        tree = ast.parse(source)
        for message in chain.from_iterable(map(stated, ast.walk(tree))):
            found.add(text(message))
            if isinstance(message, ast.Name):
                found.update(map(text, values(tree, message.id)))
    return found - NOT_ALONE - {""}


def test_it_finds_a_message_in_each_form():
    source = """
        def check(valid, code):
            if not valid:
                raise ValueError(code)

        reason = f"a {b}" if c else "d"
        _require(e, "f")
        check(g, "h")
        try:
            raise OSError("i")
        except OSError:
            raise ValueError(reason) from None
        lock(busy=BlockingIOError("j"))
    """
    found = messages([textwrap.dedent(source)])
    assert found == {"a …", "d", "f", "h", "i", "j"}


def explained(page, heading):
    """Return the messages in the first column of the table there."""
    _, section = (GUIDE / page).read_text().split(f"# {heading}\n", 1)
    [table, *_] = re.findall(r"(?:^\|.*\n)+", section, re.M)
    rows = table.splitlines()[2:]
    return {
        name
        for row in rows
        for name in re.findall("`([^`]+)`", row.split(" | ")[0])
    }


def covers(row, message):
    pattern = ".*".join(map(re.escape, row.split("…")))
    return re.search(pattern, message, re.S)


STOPS = explained("operations/messages.md", "The installation stops")
RELEASE = explained("operations/messages.md", "A release refuses to start")
LOG = explained("operations/messages.md", "A line in a log")
CODES = explained("reference/catalog.md", "If the download fails")


MESSAGES = messages()


@pytest.mark.parametrize("message", sorted(MESSAGES))
def test_each_message_of_the_installation_is_explained(message):
    assert any(covers(row, message) for row in STOPS)


@pytest.mark.parametrize("row", sorted(STOPS))
def test_each_row_has_the_words_of_the_program(row):
    assert any(covers(row, message) for message in MESSAGES | OTHERS)


@pytest.mark.parametrize("code", sorted(FAILURE_DESCRIPTIONS))
def test_each_code_of_a_failed_copy_is_explained(code):
    assert any(covers(row, code) for row in CODES)


def test_each_message_of_the_release_script_is_explained():
    script = (ROOT / "scripts/operations/k3s-release.sh").read_text()
    stops = re.findall(r"\bstop ['\"]([A-Z][^'\"]*(?:'t [^\"]*)?)", script)
    assert len(stops) == script.count("stop '") + script.count('stop "H')
    # Only somebody who starts the script without install can see these.
    stops.remove("Start the release as yourself, not as root.")
    for message in stops:
        assert any(covers(row, message) for row in RELEASE), message


@pytest.mark.parametrize(
    ("file", "words"),
    [
        ("src/depositarai/operations/image_registry.py", "has not published "),
        *(
            (f"src/depositarai/operations/deployment/release/{file}.py", word)
            for file, word in (
                ("slot", "incumbent Helm status"),
                ("slot", "slot-sync resume target"),
                ("slot", "slot-sync render diff"),
                ("commands", "Service identity or selector"),
                ("run", "invalid release read-back"),
                ("run", "rollback Helm history"),
                ("rollout", "target Helm images"),
                ("run", "planned API image"),
                ("verify", "routed version mismatch"),
                ("verify", "routed version baseline unavailable"),
                ("units", "timer state"),
                (
                    "refresh_binding",
                    "Helm upgraded but refresh binding update failed",
                ),
                ("refresh_binding", "identity.embeddingManifest must be "),
                ("settings", "kube-dns has no IPv4 address"),
                ("settings", "Only install changes site.name"),
                ("settings", "Only install changes refresh.start"),
                ("preflight", "k3s_tls_release_input_invalid"),
            )
        ),
        ("src/depositarai/operations/image_registry.py", "didn't sign "),
        (
            "src/depositarai/operations/image_registry.py",
            "Can't find the published images",
        ),
        (
            "src/depositarai/operations/deployment/release/settings.py",
            "k3s_settings_failed",
        ),
        (
            "scripts/operations/image-filesystem.py",
            "Image filesystem usage",
        ),
    ],
)
def test_the_first_checks_of_a_release_are_explained(file, words):
    assert words in (ROOT / file).read_text()
    assert any(covers(row, words) for row in RELEASE)


@pytest.mark.parametrize(
    ("file", "words", "rows"),
    [
        ("public_entry/profile.py", "public_entry_", STOPS),
        *(
            (
                "release/refresh_binding.py",
                "The catalog needs a newer version of the program",
                rows,
            )
            for rows in (STOPS, RELEASE, LOG)
        ),
        ("front_proxy_config.py", "--allow-client-cidr: expected ", LOG),
        ("refresh/visibility.py", "datasets_left", LOG),
        ("refresh/visibility.py", "slot_pending", LOG),
        ("refresh/run.py", "k3s_refresh_blocked", LOG),
        ("refresh/status.py", "k3s_refresh_status_write_failed", LOG),
        ("refresh/recovery.py", "k3s_refresh_idle_api_failed", LOG),
        ("refresh/reader.py", "k3s_refresh_reader_failed", LOG),
        (
            "../documents/pending_extraction.py",
            "k3s_refresh_files_failed",
            LOG,
        ),
        (
            "../documents/pending_extraction.py",
            "k3s_refresh_files_list_damaged",
            LOG,
        ),
        ("refresh/export.py", "k3s_refresh_catalog_file_failed", LOG),
        ("refresh/export.py", "older_file_not_deleted", LOG),
        ("refresh/record.py", "k3s_refresh_initial_slot_invalid", LOG),
        (
            "refresh/retirement.py",
            "k3s_refresh_previous_manifest_changed",
            LOG,
        ),
    ],
)
def test_the_messages_about_visitors_are_explained(file, words, rows):
    assert words in (SOURCE / "operations/deployment" / file).read_text()
    assert any(covers(row, words) for row in rows)


def test_the_page_and_the_table_for_visitors_have_the_same_messages():
    _, section = (
        (GUIDE / "operations/messages.md")
        .read_text()
        .split("# A visitor asks about a message\n", 1)
    )
    section, *_ = section.split("\n## ", 1)
    sentences = [
        sentence
        for table in re.findall(r"(?:^\|.*\n)+", section, re.M)
        for row in table.splitlines()[2:]
        for sentence in row[2:].split(" | ")[0].split("<br>")
    ]
    page = ROOT / "web/src"
    texts = [
        "\n".join(
            path.read_text()
            for path in chain(
                [page / f"locale-{locale}.ts"],
                (page / f"locale-{locale}").glob("*.ts"),
            )
        )
        for locale in ("en", "zh-tw")
    ]
    for sentence in sentences:
        assert any(sentence in text for text in texts), sentence
    # The errors, without the parts that several of them share
    errors = re.findall(r"\bm\.(\w+)", (page / "api/errors.ts").read_text())
    for key in {*errors} - {"requestReference", "retryHint"}:
        for text in texts:
            [entry] = re.findall(
                rf"^  {key}:.*?;?(?=^  \w+[:,])", text, re.M | re.S
            )
            assert any(sentence in entry for sentence in sentences), entry


@pytest.mark.parametrize("advice", _ADVICE.values())
def test_each_answer_about_a_dataset_is_explained(advice):
    answers = explained("operations/messages.md", "A dataset doesn't appear")
    first, _, _ = advice.partition(".")
    assert any(
        re.fullmatch(re.escape(answer).replace("…", ".+"), first)
        for answer in answers
    )


def test_the_command_names_the_page_and_the_page_exists():
    run = (SOURCE / "operations/deployment/install/run.py").read_text()
    [page] = re.findall(r"docs/guide/\S+\.md", run)
    assert (ROOT / page) == GUIDE / "operations/messages.md"


def test_hosted_images_work_for_the_installer_offline(tmp_path: Path):
    setup = Path(__file__).with_name("setup.sh")
    shutil.copytree(SOURCE, tmp_path / "src/depositarai")
    shutil.copytree(ROOT / "deploy", tmp_path / "deploy")
    image = "example.org/api:base@sha256:" + "a" * 64
    images = {"conversation-api": image}
    (tmp_path / "images.json").write_text(json.dumps({"images": images}))
    env = {"HOME": str(tmp_path), "PYTHONPATH": "src"}
    subprocess.run(
        ["bash", "-c", 'source "$1" && stand_in_registry', "bash", setup],
        cwd=tmp_path,
        env=env,
        check=True,
        timeout=30,
    )
    subprocess.run(
        [sys.executable, "-B", setup.with_name("check_base_image.py"), image],
        cwd=tmp_path,
        env=env,
        check=True,
        timeout=30,
    )
