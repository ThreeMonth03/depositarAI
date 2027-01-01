"""Commands for the operator of a site. They never print passwords or keys."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from contextlib import suppress
from importlib import import_module
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
# These commands read their own options. A module loads only when it is chosen.
MODULES = {
    "agents": (
        "depositarai.operations.agents.cli",
        "check and try your own agents, tools and search steps",
    ),
    "catalog-report": (
        "depositarai.operations.deployment.refresh.catalog_report",
        "show how complete descriptions are, or list possible advertising",
    ),
    "check-search-quality": (
        "depositarai.operations.evaluation.quality",
        "check captured search replies",
    ),
    "explain-search": (
        "depositarai.operations.deployment.refresh.explain",
        "explain one dataset's place in a new search",
    ),
    "file-problems": (
        "depositarai.operations.deployment.refresh.file_problems",
        "show file problems from the saved catalog",
    ),
    "find-facts": (
        "depositarai.operations.deployment.refresh.find_facts",
        "let AI look for missing entries of descriptions",
    ),
    "edge-tls": (
        "depositarai.operations.deployment.edge_tls_cli",
        "set up the HTTPS entry of the site on another machine",
    ),
    "entry": (
        "depositarai.operations.deployment.public_entry.mode",
        "close or open the entry, or change its limits or summaries",
    ),
    "install": (
        "depositarai.operations.deployment.install.run",
        "install the site on this machine, or give it new settings",
    ),
    "k3s-difference": (
        "depositarai.operations.deployment.refresh.difference",
        "show or accept a large change that stopped the refresh",
    ),
    "k3s-refresh": (
        "depositarai.operations.deployment.refresh.run",
        "refresh the catalog or restore the previous one",
    ),
    "try-fields": (
        "depositarai.operations.deployment.try_fields",
        "try the settings of a site on a saved page of its datasets",
    ),
    "site": (
        "depositarai.operations.deployment.site",
        "show the running site and its nightly refresh",
    ),
    "request": (
        "depositarai.operations.deployment.request",
        "find a request in JSON logs on stdin or in the site’s Pods",
    ),
    "visitor-data": (
        "depositarai.operations.deployment.release.visitor_data",
        "print the settings for visitor data, of now or of a day",
    ),
    "withdrawals": (
        "depositarai.operations.deployment.refresh.visibility",
        "check, list, withdraw or restore datasets in search",
    ),
    "measure-search-capacity": (
        "depositarai.operations.capacity",
        "measure how many searches a test site can serve",
    ),
    "prepare-search-models": (
        "depositarai.operations.models.cli",
        "fetch, copy or verify the pinned search models",
    ),
    "shared-searches": (
        "depositarai.trace.cli",
        "inspect, export, replay or delete shared searches",
    ),
}
# The host's own Python can be older. It then runs only some commands.
PYTHON = (3, 12)
# What the settings of the refresh say about the site. The rest of a site is
# checked where it is read.
SITE_NAMES = {
    "SITE_NAMESPACE": r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?",
    "DEPOSITAR_SITE": r"(\{[^\x00-\x1f]*\})?",
}
# Check the exact module name against the registry before loading the owner.
_ERROR_OWNERS = {
    "depositarai.operations.metadata_sync.errors": "ProductLifecycleError",
    "depositarai.operations.metadata_sync.receipts": "ProductStateError",
}


def _diagnostic_argument(error: Exception):
    arguments = error.args
    if type(arguments) is not tuple or len(arguments) != 1:
        return None
    candidate = arguments[0]
    return candidate if type(candidate) is str else None


def _operator_error_code(error: Exception):
    error_type = type(error)
    owner = error_type.__module__
    if type(owner) is not str or owner not in _ERROR_OWNERS:
        return None
    class_name = _ERROR_OWNERS[owner]
    module = import_module(owner)
    if error_type is not getattr(module, class_name):
        return None
    candidate = _diagnostic_argument(error)
    return candidate if candidate in module.ERROR_CODES else None


def _real_path(text: str):
    path = Path(text)
    if not path.is_absolute() or path.resolve() != path:
        raise argparse.ArgumentTypeError(
            "expected an absolute path without links and .."
        )
    return path


def _existing(text: str):
    path = _real_path(text)
    try:
        path.stat()
    except OSError as error:
        raise argparse.ArgumentTypeError(
            f"can't read this path: {error.strerror}"
        ) from None
    return path


def _ttl(text: str):
    # Imported here to keep the start of the CLI light.
    from depositarai.environment import number_fault
    from depositarai.operations.metadata_sync.options import MAX_TTL_SECONDS

    value = int(text) if text.isdecimal() else text
    if fault := number_fault(value, 0, MAX_TTL_SECONDS):
        raise argparse.ArgumentTypeError(fault)
    return value


def _index_tls_parser(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
):
    # Defined here so CLI startup does not import the deployment package.
    parser = commands.add_parser(
        "index-tls",
        help="issue and inspect the internal k3s index certificates",
        description=(
            "Make the certificates of the search index, or show when they "
            "end.\n\nThis only writes new files. The site goes on with the "
            "old ones\nuntil you put the new ones into its Secret."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "%(prog)s create-ca /srv/certificates/index-ca\n"
            "%(prog)s issue-node /srv/certificates/index-ca \\\n"
            "  /srv/certificates/node --dns-name opensearch-search \\\n"
            "  --loopback-ip 127.0.0.1\n\n"
            "Here, /srv/certificates is yours and has mode 0700. Write full\n"
            "paths without links."
        ),
    )
    actions = parser.add_subparsers(dest="tls_action", required=True)
    create = actions.add_parser("create-ca", help="make a CA for ten years")
    create.add_argument(
        "directory", type=Path, help="new folder in one with mode 0700"
    )
    issue = actions.add_parser(
        "issue-node", help="make the certificate of the index for one year"
    )
    issue.add_argument(
        "ca", type=Path, help="folder of create-ca, with mode 0700"
    )
    issue.add_argument(
        "directory", type=Path, help="new folder in one with mode 0700"
    )
    issue.add_argument(
        "--dns-name",
        required=True,
        help=(
            "name of the index in the cluster, opensearch-search. Nothing "
            "here checks that it is right"
        ),
    )
    issue.add_argument(
        "--loopback-ip",
        required=True,
        help="loopback address for the certificate: 127.0.0.1",
    )
    bundle = actions.add_parser(
        "bundle", help="put an old and a new CA into one file for a change"
    )
    bundle.add_argument("old", type=Path, help="root-ca.pem of the old CA")
    bundle.add_argument("new", type=Path, help="root-ca.pem of the new CA")
    bundle.add_argument(
        "output", type=Path, help="new file in a folder with mode 0700"
    )
    expiry = actions.add_parser("expiry", help="show when certificates end")
    expiry.add_argument(
        "input", type=Path, help="file with certificates in PEM format"
    )
    expiry.add_argument(
        "--secret-json",
        action="store_true",
        help="read a Kubernetes Secret in JSON format",
    )


def _notice_parser(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
):
    notice = commands.add_parser(
        "notice", help="manage a website announcement"
    )
    notice.add_argument(
        "--kubeconfig", required=True, help="kubeconfig for the k3s site"
    )
    notice.add_argument(
        "--namespace", required=True, help="namespace of the k3s web site"
    )
    actions = notice.add_subparsers(dest="notice_action", required=True)
    publish = actions.add_parser("set")
    for field, description in (
        ("start", "start time with a time zone, in ISO 8601"),
        ("end", "end time with a time zone, in ISO 8601"),
        ("kind", "scheduled (planned work) or degraded (slower than usual)"),
        ("text", "plain text of up to 120 characters"),
    ):
        publish.add_argument("--" + field, required=True, help=description)
    actions.add_parser("show")
    actions.add_parser("clear")


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    for name, (_, description) in MODULES.items():
        commands.add_parser(name, help=description)
    _notice_parser(commands)
    _index_tls_parser(commands)
    # Remove after 2027-03-31: older scripts call sync.
    sync = commands.add_parser(
        "stage-catalog",
        aliases=["sync"],
        help="stage a local catalog without changing the live index",
    )
    sync.set_defaults(command="stage-catalog")
    sync.add_argument(
        "--state-root",
        type=_real_path,
        required=True,
        help="absolute private folder for the cache and the receipts",
    )
    sync.add_argument(
        "--cache-ttl-seconds",
        type=_ttl,
        default=0,
        help="reuse a download that is at most this old",
    )
    sync.add_argument(
        "--snapshot", type=_existing, help="absolute JSONL(.gz), no network"
    )
    sync.add_argument(
        "--baseline-bundle",
        type=_existing,
        help="earlier bundle for comparison",
    )
    sync.add_argument(
        "--baseline-manifest-sha256",
        help="SHA-256 of the earlier bundle manifest",
    )
    return result


def _command_report(options: argparse.Namespace):
    from depositarai.operations.metadata_sync import stage_catalog

    baseline = (
        (options.baseline_bundle, options.baseline_manifest_sha256)
        if options.baseline_bundle
        else None
    )
    return stage_catalog.sync_metadata(
        options.state_root,
        cache_ttl_seconds=options.cache_ttl_seconds,
        snapshot=options.snapshot,
        baseline=baseline,
    )


def _validate_options(
    arguments: argparse.ArgumentParser, options: argparse.Namespace
):
    if options.command in MODULES:
        arguments.error(f"put {options.command} before all options")
    if options.command == "notice" and not (
        options.kubeconfig and options.namespace
    ):
        arguments.error("k3s notice requires --kubeconfig and --namespace")
    if options.command != "stage-catalog":
        return
    if bool(options.baseline_bundle) != bool(options.baseline_manifest_sha256):
        arguments.error(
            "--baseline-bundle and --baseline-manifest-sha256 belong together"
        )


def _handled_error(error: Exception):
    # Match the actual exception type, including when __class__ is forged.
    if issubclass(
        type(error),
        (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError),
    ):
        return True
    from depositarai.catalog.errors import CatalogError

    return issubclass(type(error), CatalogError)


def _operation_failed(error: Exception):
    return {
        "schema_version": 1,
        "status": "failed",
        "code": "product_operation_failed",
        "error_type": type(error).__name__,
        "active_changed": False,
    }


def _failure_report(error: Exception):
    from depositarai.operations.metadata_sync.failures import (
        known_failure_diagnostic,
    )

    report = {**_operation_failed(error), **known_failure_diagnostic(error)}
    error_code = _operator_error_code(error)
    if error_code is not None:
        report["error_code"] = error_code
    return report


def _print_report(report: Mapping[str, Any]):
    print(
        json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False)
    )


def _run_k3s_notice(options: argparse.Namespace):
    from depositarai.operations.deployment import notice
    from depositarai.website_backend import site_notice

    try:
        _print_report(notice.command(options))
    except Exception as error:
        if not _handled_error(error):
            raise
        failure = _operation_failed(error)
        if type(error) is site_notice.NoticeError:
            code = _diagnostic_argument(error)
            if code in site_notice.ERROR_CODES:
                failure["error_code"] = code
        print(json.dumps(failure), file=sys.stderr)
        return 1
    return 0


def _name_site(arguments: Sequence[str]):
    """Let a command of the refresh work on the site that its settings name.

    The modules read these two variables when they load. No other one counts,
    because root can start the command too. If the settings can't be read, the
    command itself says so.
    """
    for argument in arguments:
        with suppress(OSError, ValueError, LookupError, TypeError):
            named = json.loads(Path(argument).read_bytes())["environment"]
            break
    else:
        return
    _set_site(named)


def _set_site(named: object):
    for name, form in SITE_NAMES.items():
        value = named.get(name) if isinstance(named, dict) else None
        if not isinstance(value, str) or not re.fullmatch(form, value):
            raise SystemExit(
                f"The settings of the refresh have a wrong {name}."
            )
        os.environ[name] = value


def _run_module(command: str, arguments: Sequence[str]):
    reports = {"file-problems", "catalog-report", "find-facts"}
    if command in {"withdrawals", "explain-search"}:
        _name_site(arguments[:1])
    elif command.startswith("k3s-") or command in reports:
        _name_site(arguments)
    sys.argv = [f"{sys.argv[0]} {command}", *arguments]
    try:
        module = import_module(MODULES[command][0])
    except (AttributeError, ImportError, SyntaxError, TypeError):
        if sys.version_info[:2] >= PYTHON:
            raise
        raise SystemExit(
            f"{command} needs Python {'.'.join(map(str, PYTHON))} or newer. "
            'Follow "Set the names" in docs/guide/operations/install.md. If '
            'make release made your site, follow "Names in the commands" in '
            "docs/guide/operations.md."
        ) from None
    if command in reports:
        # Use the same private settings read for the site and the report.
        return module.main(_set_site)
    return module.main()


def main(argv: Sequence[str] | None = None):
    argv = sys.argv[1:] if argv is None else argv
    # Remove after 2027-03-31: installed timers may use the old command.
    if argv and argv[0] in {"trace", "search-traces"}:
        return _run_module("shared-searches", argv[1:])
    if argv and argv[0] == "k3s-visibility":
        return _run_module("withdrawals", argv[1:])
    if argv and argv[0] in MODULES:
        return _run_module(argv[0], argv[1:])
    arguments = parser()
    options = arguments.parse_args(argv)
    _validate_options(arguments, options)
    if options.command == "index-tls":
        from depositarai.operations.deployment.opensearch_tls import command

        return command(options)
    if options.command == "notice":
        return _run_k3s_notice(options)
    try:
        _print_report(_command_report(options))
    except Exception as error:
        if not _handled_error(error):
            raise
        print(json.dumps(_failure_report(error)), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
