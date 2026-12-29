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
        "record the settings for visitor data, or show those of a day",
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
# Only these owners may supply a diagnostic. Check the exact module name
# and command against the literal registry before loading the owner.
_PROFILE_COMMANDS = frozenset({"profile-resources"})
_ERROR_POLICIES = {
    "depositarai.operations.metadata_sync.errors": (
        None,
        "ProductLifecycleError",
    ),
    "depositarai.operations.metadata_sync.receipts": (
        None,
        "ProductStateError",
    ),
    "depositarai.operations.documents.extractor": (
        _PROFILE_COMMANDS,
        "ExtractorError",
    ),
    "depositarai.operations.documents.controller": (
        _PROFILE_COMMANDS,
        "ProfileError",
    ),
    "depositarai.operations.documents.batches": (
        _PROFILE_COMMANDS,
        "BatchError",
    ),
    "depositarai.operations.documents.derivation": (
        _PROFILE_COMMANDS,
        "DerivationError",
    ),
    "depositarai.operations.documents.sets": (
        frozenset({"profile-resources", "stage-catalog"}),
        "ProfileSetError",
    ),
    "depositarai.operations.documents.enrichment": (
        frozenset({"stage-catalog"}),
        "EnrichmentError",
    ),
}


def _diagnostic_argument(error: Exception):
    arguments = error.args
    if type(arguments) is not tuple or len(arguments) != 1:
        return None
    candidate = arguments[0]
    return candidate if type(candidate) is str else None


def _operator_error_code(error: Exception, command: str):
    error_type = type(error)
    owner = error_type.__module__
    if type(owner) is not str or owner not in _ERROR_POLICIES:
        return None
    commands, class_name = _ERROR_POLICIES[owner]
    if commands is not None and command not in commands:
        return None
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


def _profile_selection(arguments: argparse.ArgumentParser):
    arguments.add_argument(
        "--profile-set",
        type=_existing,
        help="frozen private resource batch profile set",
    )
    arguments.add_argument(
        "--profile-baseline-bundle",
        type=_existing,
        help="captured metadata baseline pinned by the explicit profile set",
    )


def _index_tls_parser(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
):
    # Defined here so CLI startup does not import the deployment package.
    parser = commands.add_parser(
        "index-tls",
        help="issue and inspect the internal k3s index certificates",
    )
    actions = parser.add_subparsers(dest="tls_action", required=True)
    actions.add_parser("create-ca").add_argument("directory", type=Path)
    issue = actions.add_parser("issue-node")
    issue.add_argument("ca", type=Path)
    issue.add_argument("directory", type=Path)
    issue.add_argument(
        "--dns-name", required=True, help="DNS name for the node certificate"
    )
    issue.add_argument(
        "--loopback-ip",
        required=True,
        help="loopback IP for the node certificate",
    )
    bundle = actions.add_parser("bundle")
    for name in ("old", "new", "output"):
        bundle.add_argument(name, type=Path)
    expiry = actions.add_parser("expiry")
    expiry.add_argument("input", type=Path)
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


def _profile_parser(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
):
    profiles = commands.add_parser(
        "profile-resources",
        help="prepare, process, derive or inspect offline CSV/PDF profiles",
    )
    actions = profiles.add_subparsers(dest="profile_action", required=True)
    prepare = actions.add_parser(
        "prepare", help="freeze an explicit resource selection"
    )
    prepare.add_argument(
        "--expected-manifest-sha256",
        required=True,
        help="SHA-256 of the bundle manifest",
    )
    prepare.add_argument(
        "--resource-id-file",
        type=Path,
        required=True,
        help="private JSON list of resource IDs",
    )
    prepare.add_argument(
        "--encoding",
        choices=("utf-8", "cp950", "utf-16"),
        default="utf-8",
        help="CSV encoding (default utf-8)",
    )
    prepare.add_argument(
        "--header-policy",
        choices=("first-record", "absent"),
        default="first-record",
        help=(
            "explicit CSV first-row assumption; not automatic header "
            "confirmation"
        ),
    )
    run = actions.add_parser(
        "run", help="process at most 20 pending resource files"
    )
    run.add_argument(
        "--retry-failed",
        action="store_true",
        help="retry failed files after pending ones",
    )
    derive = actions.add_parser(
        "derive", help="reuse verified frozen input for a new metadata plan"
    )
    derive.add_argument(
        "--source-bundle",
        type=Path,
        required=True,
        help="catalog bundle for the earlier plan",
    )
    derive.add_argument(
        "--source-state-root",
        type=Path,
        required=True,
        help="private folder of the earlier plan",
    )
    derive.add_argument(
        "--expected-source-plan-sha256",
        required=True,
        help="SHA-256 of the earlier plan",
    )
    derive.add_argument(
        "--max-bytes",
        type=int,
        default=320 * 1024**2,
        help="maximum bytes of cached files to verify per run",
    )
    derive.add_argument(
        "--wall-seconds",
        type=int,
        default=300,
        help="time budget in seconds, checked between operations",
    )
    status = actions.add_parser(
        "status", help="inspect saved resource progress"
    )
    for action in (prepare, run, derive):
        action.add_argument(
            "--bundle",
            type=Path,
            required=True,
            help="catalog bundle for this plan",
        )
    for action in (prepare, run, derive, status):
        action.add_argument(
            "--state-root",
            type=Path,
            required=True,
            help=(
                "absolute path to the private folder for the plan and progress"
            ),
        )
    for action in (run, derive, status):
        action.add_argument(
            "--expected-plan-sha256",
            required=True,
            help="SHA-256 of the plan from prepare",
        )
    for action in (run, derive):
        action.add_argument(
            "--max-resources",
            type=int,
            default=20,
            help="maximum files per run (1–20, default %(default)s)",
        )


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    for name, (_, description) in MODULES.items():
        commands.add_parser(name, help=description)
    _notice_parser(commands)
    _index_tls_parser(commands)
    _profile_parser(commands)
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
    _profile_selection(sync)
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


def _sync_report(options: argparse.Namespace):
    from depositarai.operations.metadata_sync import profiles, stage_catalog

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
        selection=profiles.ProfileSelection(
            profile_set=options.profile_set,
            profile_baseline_bundle=options.profile_baseline_bundle,
        ),
    )


def _profile_report(options: argparse.Namespace):
    from depositarai.operations.documents import batches

    if options.profile_action == "prepare":
        return batches.prepare(
            options.bundle,
            options.expected_manifest_sha256,
            options.state_root,
            options.resource_id_file,
            encoding=options.encoding,
            header_policy=options.header_policy.replace("-", "_"),
            source_root=ROOT,
        )
    if options.profile_action == "run":
        return batches.run(
            options.bundle,
            options.state_root,
            options.expected_plan_sha256,
            max_resources=options.max_resources,
            retry_failed=options.retry_failed,
            source_root=ROOT,
        )
    if options.profile_action == "derive":
        from depositarai.operations.documents import derivation

        return derivation.derive(
            options.source_bundle,
            options.source_state_root,
            options.expected_source_plan_sha256,
            options.bundle,
            options.state_root,
            options.expected_plan_sha256,
            max_resources=options.max_resources,
            max_bytes=options.max_bytes,
            wall_seconds=options.wall_seconds,
            source_root=ROOT,
        )
    return batches.status(options.state_root, options.expected_plan_sha256)


def _command_report(options: argparse.Namespace):
    if options.command == "profile-resources":
        return _profile_report(options)
    return _sync_report(options)


def _exit_status(options: argparse.Namespace, report: Mapping[str, Any]):
    if options.command == "profile-resources":
        if options.profile_action in {"run", "derive"}:
            return {"checkpoint": 2, "partial": 1}.get(report["status"], 0)
        return 0
    return int(report.get("status") == "blocked")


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
    if options.profile_baseline_bundle and options.profile_set is None:
        arguments.error("--profile-baseline-bundle requires --profile-set")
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


def _metadata_diagnostic(error: Exception, command: str):
    if command != "stage-catalog":
        return {}
    from depositarai.operations.metadata_sync.failures import (
        known_failure_diagnostic,
    )

    return known_failure_diagnostic(error)


def _operation_failed(error: Exception):
    return {
        "schema_version": 1,
        "status": "failed",
        "code": "product_operation_failed",
        "error_type": type(error).__name__,
        "active_changed": False,
    }


def _failure_report(error: Exception, command: str):
    report = _operation_failed(error)
    report.update(_metadata_diagnostic(error, command))
    error_code = _operator_error_code(error, command)
    if error_code is not None:
        report["error_code"] = error_code
        if error_code in {
            "document_state_path_invalid",
            "document_derivation_state_invalid",
        }:
            from depositarai.operations.documents.controller import (
                PathFault,
                ProfileError,
            )

            cause = (
                error
                if error_code == "document_state_path_invalid"
                else error.__cause__
            )
            if type(cause) is ProfileError and type(cause.fault) is PathFault:
                report["error_description"] = cause.fault.value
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
        report = _command_report(options)
        _print_report(report)
        return _exit_status(options, report)
    except Exception as error:
        if not _handled_error(error):
            raise
        failure = _failure_report(error, options.command)
        print(json.dumps(failure), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
