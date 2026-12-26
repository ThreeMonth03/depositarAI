"""Show the site, its serving catalog and the next nightly refresh."""

import argparse
import json
import os
import re
import shlex
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from depositarai.operations import refresh_policy
from depositarai.serialization import strict_json

from .refresh import inspection, record
from .release import commands, settings, start, verify

ERRORS = inspection.ERRORS
COMMAND = inspection.COMMAND
CLUSTER_HINT = f"sudo env KUBECONFIG={start.KUBECONFIG} {COMMAND}"


def _read(tool: str, scope: Sequence[str], action: str, *args: str) -> Any:
    return strict_json(
        commands._run(
            tool,
            scope,
            action,
            (*args, "-o", "json"),
            timeout=20,
            log_stderr=False,
        )
    )


def _name(value: str):
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", value):
        raise ValueError
    return value


def _sites():
    # The host's own Python, which has no YAML package, can run this command.
    text = (settings.CHART / "Chart.yaml").read_text()
    chart = re.findall(r"^name: (\S+)$", text, re.MULTILINE)[0]
    spaces = _read(
        "kubectl", (), "get", "namespaces", "-l", record.FOLDER_LABEL
    )
    installed = {_name(row["metadata"]["name"]) for row in spaces["items"]}
    releases = _read("helm", (), "list", "--all-namespaces", "--max", "0")
    sites = {}
    for row in releases:
        namespace = _name(row["namespace"])
        # Remove after 2027-03-31: releases of the previous chart.
        if row["chart"].startswith((chart + "-", "depositarai-shadow-")):
            sites[namespace, _name(row["name"])] = (
                "install" if namespace in installed else "releases"
            )
    for namespace in installed - {ns for ns, _ in sites}:
        service = _read(
            "kubectl", ("--namespace", namespace), "get", "service", record.API
        )
        release = service["metadata"]["annotations"][
            "meta.helm.sh/release-name"
        ]
        sites[namespace, _name(release)] = "install"
    return sites


def _entry(scope: Sequence[str], values: Mapping[str, Any]):
    if values["publicEntry"]["enabled"] is False:
        return "private"
    switch = _name(values["inputs"]["entryMode"])
    data = _read("kubectl", scope, "get", "configmap", switch).get("data", {})
    mode = data.get("open")
    if mode is None:
        return "closed"
    if mode not in ("normal", "tightened"):
        raise ValueError
    return "open" if mode == "normal" else "limited"


def _since(scope: Sequence[str], release: str):
    info = _read("helm", scope, "status", release)["info"]
    when = datetime.fromisoformat(info["last_deployed"])
    if info["status"] == "deployed" and when.tzinfo:
        return when.astimezone(timezone.utc).isoformat()
    return None


def _live(scope: Sequence[str], selector: Mapping[str, str]):
    # Reject a mixed rollout instead of choosing the first Pod in the list.
    if not selector:
        raise ValueError
    rows = _read(
        "kubectl", scope, "get", "pods", "-l", verify._labels(selector)
    )
    versions = set()
    for pod in verify._active_pods(rows["items"]):
        if not any(
            c["type"] == "Ready" and c["status"] == "True"
            for c in pod["status"]["conditions"]
        ):
            continue
        api = commands.api_container(pod)
        env = {entry["name"]: entry.get("value") for entry in api["env"]}
        versions.add(
            (env["SOURCE_REVISION"], env["SEARCH_API_MANIFEST_SHA256"])
        )
    [(commit, manifest)] = versions
    if not re.fullmatch("[0-9a-f]{40}", commit) or not re.fullmatch(
        "[0-9a-f]{64}", manifest
    ):
        raise ValueError
    return commit, manifest


@contextmanager
def _optional_read(report: dict[str, Any]) -> Iterator[None]:
    """Keep the other facts if one cluster resource cannot be read."""
    try:
        yield
    except commands.ReleaseError:
        report["hint"] = (
            f"{CLUSTER_HINT} --namespace {report['namespace']} "
            f"--release {report['release']}"
        )
    except ERRORS:
        pass


def _report(namespace: str, release: str, method: str, config: Path | None):
    report: dict[str, Any] = dict.fromkeys(
        (
            "settings_folder",
            "refresh_account",
            "refresh_root",
            "refresh_config",
            "site_lease",
            "commit",
            "since",
            "slot",
            "catalog_day",
            "pending",
            "last_refresh",
            "timer",
            "next_refresh",
            "entry",
            "summaries",
            "hint",
        )
    )
    report.update(namespace=namespace, release=release, method=method)
    scope = ("--namespace", namespace)
    values = _read("helm", scope, "get", "values", release, "--all")
    folder = values.get("storage", {}).get("folder")
    root = (
        Path(folder)
        if folder and Path(folder).is_absolute() and folder.isprintable()
        else None
    )
    lease = os.environ.get("SITE_LEASE")
    default = Path("/var/lib/depositarai-site.lock")
    if not lease and default.is_file():
        report["lease_candidate"] = str(default)
    if lease and Path(lease).is_absolute() and lease.isprintable():
        report["site_lease"] = lease
    with _optional_read(report):
        report["entry"] = _entry(scope, values)
    with _optional_read(report):
        enabled = values["models"]["reranker"]["enabled"]
        if isinstance(enabled, bool):
            report["summaries"] = enabled
    with _optional_read(report):
        service = _read("kubectl", scope, "get", "service", record.API)
        _serving(report, scope, service, values, config, root)
    return report


def _serving(
    report: dict[str, Any],
    scope: Sequence[str],
    service: Mapping[str, Any],
    values: Mapping[str, Any],
    config: Path | None,
    root: Path | None,
):
    selector = service["spec"]["selector"]
    slot = selector.get(record.SLOT, "seed")
    if slot in record.FIRST_SLOTS or re.fullmatch("[0-9a-f]{16}", slot):
        report["slot"] = slot
    manifest = None
    with _optional_read(report):
        report["commit"], manifest = _live(scope, selector)
        if report["commit"] == values.get("sourceRevision"):
            report["since"] = _since(scope, report["release"])
    inspection.inspect(
        report, config, root, service["metadata"]["uid"], manifest
    )


def _show(report: Mapping[str, Any]):
    def field(key: str):
        return report[key] if report[key] is not None else "unknown"

    method = report["method"]
    print(f"Follow the parts of the handbook for {method}.")
    print(f"Namespace {field('namespace')}  Release {field('release')}")
    print(f"Settings folder {field('settings_folder')}")
    print(
        f"Refresh account {field('refresh_account')}  "
        f"Folder {field('refresh_root')}"
    )
    print(f"Refresh settings {field('refresh_config')}")
    print(f"Site lease {field('site_lease')}")
    if report.get("lease_candidate"):
        print(f"Confirm the lock file {report['lease_candidate']}")
    print(f"Commit {field('commit')}  Released {field('since')}")
    print(f"Catalog {field('slot')}  Day {field('catalog_day')}")
    if report["pending"]:
        print("Refresh interrupted or in progress. A slot is pending.")
    last = report["last_refresh"]
    if last:
        print(f"Last refresh {last['status']}  Ended {last['ended_at']}")
        if reason := last.get("reason"):
            print(f"Reason {reason}")
            if action := refresh_policy.next_step(last).get("next_step"):
                print(action)
    else:
        print("Last refresh unknown")
    if report["timer"] == "off":
        print("Timer off")
    else:
        print(f"Timer {field('timer')}  Next {field('next_refresh')}")
    summaries = {True: "on", False: "off", None: "unknown"}[
        report["summaries"]
    ]
    print(f"Public entry {field('entry')}  Summaries {summaries}")
    if report["hint"]:
        print(report["hint"])


def _choose(args: argparse.Namespace) -> dict[str, Any]:
    config = args.config.absolute() if args.config else None
    namespace = args.namespace
    if config:
        try:
            named, _, data = inspection.settings_file(config)
            if namespace and namespace != named:
                raise ValueError
            namespace = _name(named)
            if "kubeconfig" in data:
                os.environ.setdefault("KUBECONFIG", data["kubeconfig"])
        except PermissionError:
            return {"hint": f"sudo {COMMAND} {shlex.quote(str(config))}"}
        except ERRORS:
            return {"hint": "Check the refresh settings."}
    if not os.environ.get("KUBECONFIG"):
        kube = Path.home() / ".kube"
        default = kube / "config"
        other = kube / "depositarai"
        os.environ["KUBECONFIG"] = str(
            other if not default.exists() and other.exists() else default
        )
    return _select(namespace, args.release, config)


def _select(
    namespace: str | None, release: str | None, config: Path | None
) -> dict[str, Any]:
    sites = {
        (ns, name): method
        for (ns, name), method in _sites().items()
        if (not namespace or ns == namespace)
        and (not release or name == release)
    }
    if len(sites) == 1:
        ((ns, name),) = sites
        return _report(ns, name, sites[ns, name], config)
    if not sites:
        return {"hint": "No site found. Check KUBECONFIG."}
    return {
        "sites": [
            {"namespace": ns, "release": name} for ns, name in sorted(sites)
        ],
        "hint": "Choose one with --namespace and --release.",
    }


def main(argv: Sequence[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "config", type=Path, nargs="?", help="refresh settings file"
    )
    parser.add_argument("--namespace")
    parser.add_argument("--release")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report: dict[str, Any] = _choose(args)
    except ERRORS:
        report = {"hint": f"Cannot read the cluster. Try {CLUSTER_HINT}"}
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    elif "method" in report:
        _show(report)
    else:
        for site in report.get("sites", []):
            print(f"Namespace {site['namespace']}  Release {site['release']}")
        print(report["hint"])
    return int("method" not in report)
