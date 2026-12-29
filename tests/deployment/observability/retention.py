"""Read from a rendered chart how long each program keeps its data."""

import tempfile
from pathlib import Path, PurePosixPath
from unittest.mock import patch

import yaml

from .chart import (
    CHART,
    POLICY,
    disk,
)
from .mounts import mounted_files, workload


def runtime_config(test, items, pod, container, flag, *remaining_args):
    args = container["args"]
    test.assertTrue(args[0].startswith(flag + "="), args)
    # Pinned image entrypoints apply CLI flags after reading YAML. Allow only
    # the arguments whose effect the retention check accounts for.
    test.assertEqual(args[1:], list(remaining_args), "unexpected runtime args")
    for field in ("command", "env", "envFrom"):
        test.assertFalse(container.get(field), field)
    path = PurePosixPath(args[0].partition("=")[2])
    test.assertTrue(path.is_absolute(), args)
    return yaml.safe_load(mounted_files(items, pod, container)[path])


def assert_prometheus_retention(test, items, size):
    pod, container = workload(items, "metrics")
    config = runtime_config(
        test,
        items,
        pod,
        container,
        "--config.file",
        "--storage.tsdb.path=/data",
    )
    test.assertEqual(
        config["storage"]["tsdb"]["retention"],
        {"time": f"{POLICY['metrics']}d", "size": size},
    )


def assert_grafana_retention(test, items, annotation_age="7d"):
    _, grafana = workload(items, "grafana")
    for field in ("command", "args", "envFrom"):
        test.assertFalse(grafana.get(field), field)
    env = {item["name"]: item.get("value") for item in grafana["env"]}
    for name in (
        "GF_SNAPSHOTS_ENABLED",
        "GF_SNAPSHOTS_EXTERNAL_ENABLED",
        "GF_QUERY_HISTORY_ENABLED",
    ):
        test.assertEqual(env[name], "false")
    for name in (
        "GF_ANNOTATIONS_DASHBOARD_MAX_AGE",
        "GF_ANNOTATIONS_API_MAX_AGE",
        "GF_UNIFIED_ALERTING_STATE_HISTORY_ANNOTATIONS_MAX_AGE",
    ):
        test.assertEqual(env[name], annotation_age)
    test.assertEqual(
        env["GF_UNIFIED_ALERTING_NOTIFICATION_LOG_RETENTION"], "5d"
    )


def assert_loki_tenant_policy(test, items, pod, container, runtime_file, days):
    test.assertEqual(runtime_file, "/data/runtime/overrides.yaml")
    (init,) = (c for c in pod["initContainers"] if c["name"] == "verify-input")
    (watch,) = (
        c for c in pod["containers"] if c["name"] == "retention-pressure"
    )
    data_mount = {"name": "data", "mountPath": "/data"}
    for worker in (container, init, watch):
        test.assertIn(data_mount, worker["volumeMounts"])
    for worker, action in ((init, "init"), (watch, "watch")):
        test.assertEqual(
            worker["command"], ["python3", "-B", "/etc/obs/disk.py"]
        )
        test.assertFalse(worker.get("env"))
        test.assertFalse(worker.get("envFrom"))
        program = PurePosixPath(worker["command"][-1])
        source = mounted_files(items, pod, worker)[program]
        test.assertEqual(
            source.strip(), (CHART / "files/disk.py").read_text().strip()
        )
        test.assertEqual(
            worker["args"], [action, "/data", init["args"][2], str(days)]
        )
    with tempfile.TemporaryDirectory() as directory:
        file = Path(directory, "runtime/overrides.yaml")
        argv = ["disk.py", "init", directory, *init["args"][2:]]
        with patch.object(disk, "usage"), patch.object(disk.sys, "argv", argv):
            disk.main()
        assert_tenant_period(test, file, days * 24)

        argv = ["disk.py", "watch", directory, *watch["args"][2:]]
        with (
            patch.object(disk, "usage", return_value=0.75),
            patch.object(disk.sys, "argv", argv),
            patch.object(disk.time, "sleep", side_effect=InterruptedError),
            test.assertRaises(InterruptedError),
        ):
            disk.main()
        assert_tenant_period(test, file, days * 12)


def assert_tenant_period(test, file, hours):
    tenants = yaml.safe_load(file.read_text())["overrides"]
    test.assertEqual(set(tenants), {"fake"})
    test.assertEqual(tenants["fake"]["retention_period"], f"{hours}h")
    test.assertFalse(
        tenants["fake"].get("retention_stream"), "tenant stream retention"
    )


def assert_loki_retention(test, items, layer):
    pod, container = workload(items, layer)
    config = runtime_config(test, items, pod, container, "-config.file")
    test.assertIs(config["auth_enabled"], False)
    test.assertIs(config["compactor"]["retention_enabled"], True)
    test.assertGreater(config["compactor"]["retention_delete_worker_count"], 0)
    limits = config["limits_config"]
    hours = f"{POLICY[layer] * 24}h"
    test.assertEqual(limits["retention_period"], hours)
    test.assertEqual(limits["max_query_lookback"], hours)
    test.assertIs(limits["reject_old_samples"], True)
    test.assertGreater(limits["ingestion_rate_mb"], 0)
    # Stream rules can take precedence over the checked default periods.
    test.assertFalse(limits.get("retention_stream"), "global stream retention")
    assert_loki_tenant_policy(
        test,
        items,
        pod,
        container,
        config["runtime_config"]["file"],
        POLICY[layer],
    )
