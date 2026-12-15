"""Audit RBAC grants from a private phase-2 cluster inventory."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from search.operations.deployment.k3s_preflight import read_evidence


PLUGIN = "depositarai-gpu-plugin"
PRODUCT = "depositarai-shadow"
SYSTEM = "kube-system"
WRITES = {"create", "update", "patch", "delete", "deletecollection", "*"}
PROTECTED = {
    "": {
        "pods",
        "bindings",
        "configmaps",
        "serviceaccounts",
        "replicationcontrollers",
    },
    "apps": {"daemonsets", "deployments", "replicasets", "statefulsets"},
    "batch": {"jobs", "cronjobs"},
    "extensions": {"daemonsets", "deployments", "replicasets"},
}
CONTROL_USERS = {
    "system:admin",
    "system:k3s-supervisor",
    "system:k3s-controller",
    "system:kube-controller-manager",
    "system:kube-scheduler",
    "k3s-cloud-controller-manager",
}


def protected_write(rule, cluster_wide, nodes):
    verbs = set(rule["verbs"])
    if not WRITES & verbs:
        return False
    groups = set(rule.get("apiGroups", []))
    resources = set(rule.get("resources", []))
    parents = {resource.split("/", 1)[0] for resource in resources}
    if any(
        groups & {group, "*"} and parents & (kinds | {"*"})
        for group, kinds in PROTECTED.items()
    ):
        return True
    if not cluster_wide:
        return False
    runtimeclass_write = groups & {"node.k8s.io", "*"} and resources & {
        "runtimeclasses",
        "*",
    }
    names = set(rule.get("resourceNames", []))
    node_write = (
        groups & {"", "*"}
        and resources & {"nodes", "nodes/status", "*", "*/status"}
        and verbs & {"update", "patch", "*"}
        and (not names or names & nodes)
    )
    return bool(runtimeclass_write or node_write)


def subject_key(subject, binding_namespace):
    kind, name = subject["kind"], subject["name"]
    namespace = None
    if kind == "ServiceAccount":
        namespace = subject.get("namespace", binding_namespace)
        if not namespace:
            raise ValueError("missing ServiceAccount namespace")
    elif kind == "User" and name.startswith("system:serviceaccount:"):
        _, _, namespace, name = name.split(":")
        kind = "ServiceAccount"
    return kind, namespace, name


def bootstrap(binding, name):
    expected = f"system:controller:{name}"
    meta = binding["metadata"]
    ref = binding["roleRef"]
    return (
        binding["kind"] == "ClusterRoleBinding"
        and meta["name"] == ref["name"] == expected
        and ref["kind"] == "ClusterRole"
        and meta.get("labels", {}).get("kubernetes.io/bootstrapping")
        == "rbac-defaults"
    )


def install_accounts(accounts, install, secrets):
    charts = {
        (item["metadata"]["name"], item["metadata"]["uid"])
        for item in install
        if item["kind"] == "HelmChart"
        and item["metadata"]["namespace"] == SYSTEM
    }
    jobs = defaultdict(set)
    for item in install:
        if item["kind"] == "Job" and item["metadata"]["namespace"] == SYSTEM:
            spec = item["spec"]["template"]["spec"]
            jobs[spec.get("serviceAccountName")].update(chart_refs(item))

    legacy_tokens = {
        secret["metadata"]
        .get("annotations", {})
        .get("kubernetes.io/service-account.name")
        for secret in secrets
        if secret["type"] == "kubernetes.io/service-account-token"
    }
    return {
        account["metadata"]["name"]
        for account in accounts
        if account["metadata"]["namespace"] == SYSTEM
        and account["metadata"]["name"].startswith("helm-")
        and account["metadata"]["name"] not in legacy_tokens
        and any(
            f"helm-{chart}" == account["metadata"]["name"]
            and (chart, uid) in jobs[account["metadata"]["name"]]
            for chart, uid in charts & chart_refs(account)
        )
    }


def chart_refs(obj):
    return {
        (owner["name"], owner["uid"])
        for owner in obj["metadata"].get("ownerReferences", [])
        if owner["kind"] == "HelmChart"
        and owner["apiVersion"] == "helm.cattle.io/v1"
    }


def trusted(subject, bindings, pod_accounts, installers):
    kind, namespace, name = subject
    if kind == "Group":
        return name == "system:masters"
    if kind == "User":
        return name in CONTROL_USERS
    if namespace != SYSTEM or (namespace, name) in pod_accounts:
        return False
    if any(bootstrap(binding, name) for binding in bindings):
        return all(bootstrap(binding, name) for binding in bindings)
    return name in installers


def binding_grants(bindings, roles, nodes, protected_namespaces):
    all_bindings = defaultdict(list)
    grants = defaultdict(list)
    unresolved = []
    for binding in bindings:
        meta = binding["metadata"]
        ref = binding["roleRef"]
        namespace = meta.get("namespace")
        cluster_wide = binding["kind"] == "ClusterRoleBinding"
        subjects = [
            subject_key(subject, namespace)
            for subject in binding.get("subjects") or []
        ]
        for key in subjects:
            all_bindings[key].append(binding)
        if not subjects or (
            not cluster_wide and namespace not in protected_namespaces
        ):
            continue
        scope = namespace if ref["kind"] == "Role" else None
        role = roles.get((ref["kind"], scope, ref["name"]))
        origin = {"namespace": namespace, "binding": meta["name"]}
        if role is None:
            unresolved.append(origin)
            continue
        if any(
            protected_write(rule, cluster_wide, nodes)
            for rule in role.get("rules", [])
        ):
            for key in subjects:
                grants[key].append(origin)
    return all_bindings, grants, unresolved


def audit(inventory, *, cutover=False):
    nodes = {node["metadata"]["name"] for node in inventory["nodes"]}
    if len(nodes) != 1:
        raise ValueError("expected one registered k3s node")
    roles = {
        (
            role["kind"],
            role["metadata"].get("namespace"),
            role["metadata"]["name"],
        ): role
        for kind in ("clusterroles", "roles")
        for role in inventory[kind]
    }
    all_bindings, grants, unresolved = binding_grants(
        inventory["clusterrolebindings"] + inventory["rolebindings"],
        roles,
        nodes,
        {PLUGIN, PRODUCT} if cutover else {PLUGIN},
    )
    installers = install_accounts(
        inventory["serviceaccounts"], inventory["helm"], inventory["tokens"]
    )
    pod_accounts = {
        (
            pod["metadata"]["namespace"],
            pod["spec"].get("serviceAccountName") or "default",
        )
        for pod in inventory["pods"]
    }
    untrusted = [
        {
            "kind": key[0],
            "namespace": key[1],
            "name": key[2],
            "grants": origins,
        }
        for key, origins in sorted(grants.items())
        if not trusted(key, all_bindings[key], pod_accounts, installers)
    ]
    return {
        "subjects_checked": len(grants),
        "untrusted": untrusted,
        "unresolved_bindings": unresolved,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument(
        "--cutover",
        action="store_true",
        help="also audit the product workload namespace",
    )
    args = parser.parse_args(argv)
    resources = (
        "nodes",
        "pods",
        "clusterroles",
        "roles",
        "clusterrolebindings",
        "rolebindings",
        "serviceaccounts",
        "helm",
        "tokens",
    )
    try:
        inventory = {
            name: read_evidence(args.inventory.absolute() / f"{name}.json")[
                "items"
            ]
            for name in resources
        }
        if any(not isinstance(items, list) for items in inventory.values()):
            raise ValueError("expected Kubernetes lists")
        report = audit(inventory, cutover=args.cutover)
    except (KeyError, OSError, RecursionError, TypeError, ValueError):
        print(json.dumps({"status": "blocked", "code": "access_unavailable"}))
        return 1
    print(json.dumps(report, indent=2))
    return int(bool(report["untrusted"] or report["unresolved_bindings"]))


if __name__ == "__main__":
    raise SystemExit(main())
