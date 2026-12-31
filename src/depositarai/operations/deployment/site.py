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
from typing import Any, TextIO

from depositarai.api.shared.service_address import RERANKERS
from depositarai.catalog import embedding
from depositarai.operations import refresh_policy
from depositarai.serialization import strict_json

from . import storage
from .refresh import inspection, record, withdrawal_status
from .release import commands, settings, start, verify

ERRORS = inspection.ERRORS
COMMAND = inspection.COMMAND
SUDO = f"sudo {inspection.KEEP_PATH}"
CLUSTER_HINT = f"{SUDO} KUBECONFIG={start.KUBECONFIG} {COMMAND}"
SUMMARY_MODES = {
    "manual": ", when a visitor asks for one",
    "automatic": ", for each search with good results",
    "unknown": ", mode unknown",
}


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
    releases = _read(
        "helm",
        (),
        "list",
        "--all-namespaces",
        "--deployed",
        "--failed",
        "--max",
        "0",
    )
    sites = {}
    for row in releases:
        namespace = _name(row["namespace"])
        # Remove after 2027-03-31: Helm lists the first chart by this name.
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


def _entry(data: Mapping[str, Any]):
    mode = data.get("open")
    if mode is None:
        return "closed"
    if mode not in ("normal", "tightened"):
        raise ValueError
    return "open" if mode == "normal" else "limited"


def _switch(
    scope: Sequence[str], values: Mapping[str, Any], report: dict[str, Any]
):
    private = values["publicEntry"]["enabled"] is False
    if private:
        report["entry"] = "private"
    name = values["inputs"]["entryMode"]
    data = {}
    if name:
        switch = _read("kubectl", scope, "get", "configmap", _name(name))
        data = switch.get("data", {})
    mode = data.get("summary", "automatic")
    if mode in ("manual", "automatic"):
        report["summary_mode"] = mode
    if not private:
        report["entry"] = _entry(data)


def _withdrawals(scope: Sequence[str], values: Mapping[str, Any]):
    inputs = values["inputs"]
    name = inputs.get("withdrawals") or inputs["eligibility"]
    data = _read("kubectl", scope, "get", "configmap", _name(name))["data"]
    listed, _ = withdrawal_status.read_list(data)
    waiting = withdrawal_status.waiting_ids(listed, data)
    return {"count": len(listed.ids), **withdrawal_status.report(waiting)}


def _since(scope: Sequence[str], release: str):
    info = _read("helm", scope, "status", release)["info"]
    when = datetime.fromisoformat(info["last_deployed"])
    if info["status"] == "deployed" and when.tzinfo:
        return when.astimezone(timezone.utc).isoformat()
    return None


def _ready(pod: Mapping[str, Any]):
    for condition in pod.get("status", {}).get("conditions", ()):
        if condition.get("type") == "Ready":
            return {"True": True, "False": False}.get(condition.get("status"))
    return None


def _component(pods: Sequence[Mapping[str, Any]], name: str):
    """Report mixed results as unknown."""
    states = {
        _ready(pod)
        for pod in pods
        if pod["metadata"].get("labels", {}).get("app.kubernetes.io/component")
        == name
    }
    return states.pop() if len(states) == 1 else None


def _api_error(scope: Sequence[str], pod: Mapping[str, Any]):
    """Only a fixed readiness diagnostic can leave the bounded log read."""
    try:
        name = _name(pod["metadata"]["name"])
        logs = commands._run(
            "kubectl",
            scope,
            "logs",
            (name, "-c", record.API, "--tail=100", "--limit-bytes=16384"),
            timeout=20,
            log_stderr=False,
        )
    except ERRORS:
        return None
    message = f"not ready: {embedding.CATALOG_MISMATCH}".encode()
    if any(line.endswith(message) for line in logs.splitlines()):
        return embedding.CATALOG_MISMATCH
    return None


def site_pods(scope: Sequence[str], selector: Mapping[str, str]):
    """Read the site's Pods and the ones selected by the API Service."""
    if not selector:
        raise ValueError
    label = "app.kubernetes.io/name"
    match = {label: selector[label]} if label in selector else selector
    rows = _read("kubectl", scope, "get", "pods", "-l", verify._labels(match))
    pods = verify._active_pods(rows["items"])
    routed = [
        pod
        for pod in pods
        if all(
            pod["metadata"].get("labels", {}).get(k) == v
            for k, v in selector.items()
        )
    ]
    return pods, routed


def _live(
    scope: Sequence[str], selector: Mapping[str, str], report: dict[str, Any]
):
    # The API selector includes a catalog slot. The other components don't.
    label = "app.kubernetes.io/name"
    pods, routed = site_pods(scope, selector)
    health = report["health"]
    health["not_ready"] = sorted(
        _name(pod["metadata"]["name"]) for pod in pods if not _ready(pod)
    )
    if label in selector:
        web = _component(pods, "web")
        nginx = _component(pods, "web-nginx")
        health["website"] = False if False in (web, nginx) else web and nginx
        health["web"] = web
        health["web-nginx"] = nginx
    return _api(scope, routed, pods, health)


def _api(
    scope: Sequence[str],
    routed: Sequence[Mapping[str, Any]],
    pods: Sequence[Mapping[str, Any]],
    health: dict[str, Any],
):
    # Reject a mixed rollout instead of guessing which Pod answers.
    if len(routed) != 1:
        raise ValueError
    [pod] = routed
    health["api"] = _ready(pod)
    if not health["api"]:
        health["api_error"] = _api_error(scope, pod)
        raise ValueError
    api = commands.api_container(pod)
    env = {entry["name"]: entry.get("value") for entry in api["env"]}
    commit = env["SOURCE_REVISION"]
    manifest = env["SEARCH_API_MANIFEST_SHA256"]
    if not re.fullmatch("[0-9a-f]{40}", commit) or not re.fullmatch(
        "[0-9a-f]{64}", manifest
    ):
        raise ValueError
    health["words"] = _component(pods, "opensearch-search")
    if not env.get("SEARCH_API_EMBEDDING_ADDRESS"):
        health["meaning"] = _component(pods, "filtered-embedding")
    literal = env.get("SEARCH_API_LITERAL_SEARCH", "0")
    if literal not in ("0", "1"):
        return commit, manifest
    health["literal_search"] = literal == "1"
    if not health["literal_search"]:
        _language_models(pods, env, health)
    enabled = "0" if literal == "1" else env.get("SEARCH_API_RERANK_ENABLED")
    if enabled in ("0", "1"):
        health["enabled"] = enabled == "1"
        if enabled == "0":
            health["reranker"] = False
        elif not env.get("SEARCH_API_RERANKER_ADDRESS"):
            _rerankers(pods, env, health)
    return commit, manifest


def _rerankers(
    pods: Sequence[Mapping[str, Any]],
    env: Mapping[str, Any],
    health: dict[str, Any],
):
    """One ready copy is enough, but say which other one isn't ready."""
    names = RERANKERS[: int(env.get("SEARCH_API_RERANKER_COPIES") or 1)]
    states = {name: _component(pods, name) for name in names}
    if True in states.values():
        health["reranker"] = True
        health["copies_not_ready"] = [n for n in names if not states[n]]
    else:
        health["reranker"] = None if None in states.values() else False


def _language_models(
    pods: Sequence[Mapping[str, Any]],
    env: Mapping[str, Any],
    health: dict[str, Any],
):
    if not env.get("SEARCH_API_ANSWER_ADDRESS"):
        health["answer"] = _component(pods, "answer-model")
    if not env.get("SEARCH_API_SCOPE_USE") and not env.get(
        "SEARCH_API_SCOPE_ADDRESS"
    ):
        health["scope"] = _component(pods, "scope-model")
    if env.get("SEARCH_API_QUESTION_API"):
        # It stays unknown for a service elsewhere.
        health["question"] = _component(pods, "question-model")
    if not env.get("SEARCH_API_SUMMARY_ADDRESS"):
        health["summary"] = health["answer"]


def _health():
    return dict.fromkeys(
        (
            "website",
            "web",
            "web-nginx",
            "answer",
            "scope",
            "summary",
            "api",
            "words",
            "meaning",
            "enabled",
            "reranker",
            "copies_not_ready",
            "literal_search",
            "not_ready",
        )
    )


def _methods(health: Mapping[str, Any]):
    if health.get("api") is False:
        if health.get("api_error") == embedding.CATALOG_MISMATCH:
            return embedding.CATALOG_MISMATCH
        return "API unavailable. Check conversation-api."
    if health.get("words") is False:
        return "unavailable. Check opensearch-search."
    parts = []
    for name in ("words", "meaning", "reranker"):
        if health.get(name) is True:
            parts.append(name)
        elif health.get(name) is None:
            parts.append(f"{name} Unknown")
    if not any(
        health.get(k) is not None for k in ("words", "meaning", "reranker")
    ):
        return "Unknown"
    line = ", ".join(parts)
    if health.get("literal_search"):
        line += " (literal search)"
    return line


def _search(health: Mapping[str, Any]):
    line = _methods(health)
    checks = {
        "meaning": "filtered-embedding",
        "answer": "answer-model",
        "scope": "scope-model",
        "question": "question-model",
    }
    failed = [pod for key, pod in checks.items() if health.get(key) is False]
    failed += health.get("copies_not_ready") or ()
    if failed:
        line = f"{line.rstrip('.')}. Check {', '.join(failed)}."
    return line


def _summary(health: Mapping[str, Any]):
    if health.get("literal_search"):
        return "off (models.answer: null)"
    setting = "models.reranker.enabled"
    if health.get("enabled") is False:
        return f"off ({setting}=false)"
    if any(health.get(k) is False for k in ("website", "api", "words")):
        if health.get("enabled") is True:
            return f"unavailable ({setting}=true)"
        return "unavailable"
    if health.get("summary") is False and health.get("enabled") is True:
        return f"unavailable ({setting}=true). Check answer-model."
    if health.get("reranker") is False:
        return f"off ({setting}=true). Check the reranker."
    if (
        health.get("reranker") is True
        and health.get("summary") is True
        and health.get("api") is True
        and health.get("words") is True
    ):
        return f"on ({setting}=true)"
    if health.get("enabled") is True:
        if health.get("reranker") is None:
            return f"Unknown ({setting}=true). Check the reranker."
        return f"Unknown ({setting}=true)"
    return "Unknown"


def show_health(
    health: Mapping[str, Any],
    *,
    step: str = "",
    summary_mode: str = "",
    stream: TextIO | None = None,
):
    """Show the same lines after installation and in site."""
    failed = [
        name for name in ("web", "web-nginx") if health.get(name) is False
    ]
    state = {
        True: "reachable (web and web-nginx ready)",
        False: f"unavailable. Check {', '.join(failed)}.",
        None: "Unknown",
    }
    print(f"Site: {step or state[health.get('website')]}", file=stream)
    print(f"Search: {_search(health)}", file=stream)
    line = _summary(health)
    if line.startswith("on "):
        line += SUMMARY_MODES.get(summary_mode, "")
    print(f"Summary: {line}", file=stream)
    if waiting := health.get("not_ready"):
        print(f"Not ready: {', '.join(waiting)}", file=stream)


def installed(scope: Sequence[str]):
    """Read only existing checks. A failed read can't undo an installation."""
    report: dict[str, Any] = {"health": _health()}
    try:
        service = _read("kubectl", scope, "get", "service", record.API)
        _live(scope, service["spec"]["selector"], report)
    except ERRORS:
        pass
    show_health(report["health"])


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


def _disk(
    namespace: str,
    values: Mapping[str, Any],
    folder: str | None,
    method: str,
    separate: Path | None,
):
    if folder and separate:
        return storage.check(folder, volumes=storage.cache_volume(separate))
    if folder or method == "install":
        return storage.check(folder)
    # A hand-made release can use independent local volumes.
    inputs = values.get("inputs", {})
    claims = {
        "models": inputs.get("modelCache"),
        "catalog": inputs.get("catalogBundle"),
        "dictionary": inputs.get("catalogDictionary"),
        "cache": inputs.get("catalogDownload"),
        "index": "data-index-opensearch-search-0",
        "sessions": "data-sessions-session-redis-0",
    }
    if values.get("publicEntry", {}).get("enabled"):
        claims["quota"] = "data-quota-quota-redis-0"
    try:
        volumes = {
            name: settings.volume_folder(namespace, claim)
            for name, claim in claims.items()
            if claim
        }
    except ERRORS:
        return "disk_config"
    return storage.check(None, volumes=volumes)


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
            "visibility_timer",
            "next_refresh",
            "entry",
            "summaries",
            "summary_mode",
            "hint",
        )
    )
    report.update(namespace=namespace, release=release, method=method)
    report["health"] = _health()
    scope = ("--namespace", namespace)
    values = _read("helm", scope, "get", "values", release, "--all")
    folder = values.get("storage", {}).get("folder")
    separate = None
    root = (
        Path(folder)
        if folder and Path(folder).is_absolute() and folder.isprintable()
        else None
    )
    if method == "install" and root:
        installed = values.get("refresh", {}).get("root")
        separate = inspection.separate_refresh(
            root, config, installed, namespace
        )
        if separate:
            report["method"] = "releases"
            root = separate
            if config is None:
                config = root / "settings.json"
    report["disk"] = _disk(namespace, values, folder, method, separate)
    # Operators share this lock for maintenance. Refresh locks its folder.
    lease = os.environ.get("SITE_LEASE")
    default = Path("/var/lib/depositarai-site.lock")
    if not lease and default.is_file():
        report["lease_candidate"] = str(default)
    if lease and Path(lease).is_absolute() and lease.isprintable():
        report["site_lease"] = lease
    with _optional_read(report):
        _switch(scope, values, report)
    with _optional_read(report):
        report["withdrawals"] = _withdrawals(scope, values)
    with _optional_read(report):
        report["summaries"] = settings.summaries_enabled(values)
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
    if record.valid_slot(slot):
        report["slot"] = slot
    manifest = None
    with _optional_read(report):
        report["commit"], manifest = _live(scope, selector, report)
        if report["commit"] == values.get("sourceRevision"):
            report["since"] = _since(scope, report["release"])
    inspection.inspect(report, config, root, service, manifest)


def _show_last_refresh(last: Mapping[str, Any] | None):
    if not last:
        print("Last refresh unknown")
        return
    if started := last.get("started_on"):
        print(f"Last refresh {last['status']}  Started {started}")
        return
    print(f"Last refresh {last['status']}  Ended {last['ended_at']}")
    if since := last.get("download_failed_since"):
        print(
            f"Catalog download failed at {since}. "
            "Check the hourly retry and disk space."
        )
    if reason := last.get("reason"):
        print(f"Reason {reason}")
        if since := last.get("files_since"):
            print(f"File reading stopped at {since}.")
    if action := refresh_policy.next_step(last).get("next_step"):
        print(action)


def _show(report: Mapping[str, Any]):
    def field(key: str):
        return report[key] if report[key] is not None else "unknown"

    method = report["method"]
    print(f"Follow the parts of the handbook for {method}.")
    print(f"Kubeconfig {report['kubeconfig']}")
    print(f"Namespace {field('namespace')}  Release {field('release')}")
    print(f"Settings folder {field('settings_folder')}")
    print(
        f"Refresh account {field('refresh_account')}  "
        f"Folder {field('refresh_root')}"
    )
    print(f"Refresh settings {field('refresh_config')}")
    lease = field("site_lease")
    if candidate := report.get("lease_candidate"):
        lease = f"not set. This machine has {candidate}."
    print(f"Site lease {lease}")
    print(f"Disk  {field('disk')}")
    print(f"Commit {field('commit')}  Released {field('since')}")
    print(f"Catalog {field('slot')}  Day {field('catalog_day')}")
    if report["pending"]:
        print("Refresh interrupted or in progress. A slot is pending.")
    if slot := report.get("retiring"):
        print(f"Removing catalog {slot}")
    _show_last_refresh(report["last_refresh"])
    if listed := report.get("withdrawals"):
        print(
            f"Withdrawn {listed['count']}  "
            f"Public again {listed['waiting_for_refresh']}"
        )
        if listed.get("message"):
            print(listed["message"])
    if report["timer"] == "off":
        print("Timer off")
    else:
        print(f"Timer {field('timer')}  Next {field('next_refresh')}")
    print(f"Hourly check {field('visibility_timer')}")
    print(f"Public entry {field('entry')}")
    health = report["health"]
    if health["api"] is False and report["summaries"] is not None:
        health = {**health, "enabled": report["summaries"]}
    show_health(health, summary_mode=field("summary_mode"))
    if report["hint"]:
        print(report["hint"])


def _configured_namespace(config: Path, namespace: str | None):
    named, _, data = inspection.settings_file(config)
    if namespace and namespace != named:
        raise ValueError
    if "kubeconfig" in data:
        os.environ.setdefault("KUBECONFIG", data["kubeconfig"])
    return _name(named)


def _choose(args: argparse.Namespace) -> dict[str, Any]:
    config = args.config.absolute() if args.config else None
    namespace = args.namespace
    if config:
        try:
            namespace = _configured_namespace(config, namespace)
        except PermissionError:
            return {"hint": f"{SUDO} {COMMAND} {shlex.quote(str(config))}"}
        except FileNotFoundError:
            return {"hint": inspection.MISSING_SETTINGS}
        except ERRORS:
            return {"hint": "Check the refresh settings."}
    if not os.environ.get("KUBECONFIG"):
        kube = Path.home() / ".kube"
        default = kube / "config"
        other = kube / "depositarai"
        os.environ["KUBECONFIG"] = str(
            other if not default.exists() and other.exists() else default
        )
    # With two files in ~/.kube, this one can lead to another cluster.
    chosen = {"kubeconfig": os.environ["KUBECONFIG"]}
    return chosen | _select(namespace, args.release, config)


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
    parser.add_argument("--namespace", help="select a site by namespace")
    parser.add_argument("--release", help="select a site by Helm release")
    parser.add_argument(
        "--json", action="store_true", help="print the report as JSON"
    )
    args = parser.parse_args(argv)
    try:
        report: dict[str, Any] = _choose(args)
    except commands.MissingToolError as error:
        report = {"hint": str(error)}
    except ERRORS:
        report = {
            "kubeconfig": os.environ.get("KUBECONFIG"),
            "hint": (
                "Cannot read the cluster. See whether k3s runs: "
                "sudo systemctl status k3s\n"
                f"If it does, try {CLUSTER_HINT}"
            ),
        }
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    elif "method" in report:
        _show(report)
    else:
        for site in report.get("sites", []):
            print(f"Namespace {site['namespace']}  Release {site['release']}")
        show_health({})
        if chosen := report.get("kubeconfig"):
            print(f"Kubeconfig {chosen}")
        print(report["hint"])
    return int("method" not in report)
