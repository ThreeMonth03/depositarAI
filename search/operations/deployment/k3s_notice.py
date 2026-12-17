"""Publish a site notice through the k3s web Deployment's ConfigMap."""

from base64 import b64decode
import subprocess

from search.serialization import canonical_json, strict_json
from search.web import site_notice
from search.web.site_notice import FILENAME, NoticeError


WEB = "deployment/web"
ROLLOUT_TIMEOUT = 120


def _kubectl(prefix, *args, body=None, timeout=30):
    return subprocess.run(
        [*prefix, *args],
        input=canonical_json(body) if body is not None else b"",
        capture_output=True,
        check=True,
        timeout=timeout,
    ).stdout


def _target(prefix, *, write):
    raw = _kubectl(prefix, "get", WEB, "-o", "json")
    try:
        spec = strict_json(raw)["spec"]
        pod = spec["template"]["spec"]
        (config_map,) = (
            volume["configMap"]["name"]
            for volume in pod["volumes"]
            if volume["name"] == "notice"
        )
        if not any(
            mount["name"] == "notice"
            for init in pod.get("initContainers", [])
            for mount in init.get("volumeMounts", [])
        ):
            raise ValueError
        if write and (
            spec.get("paused")
            or spec.get("replicas", 1) < 1
            or spec.get("strategy", {}).get("type", "RollingUpdate")
            != "RollingUpdate"
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        raise NoticeError("site_notice_k3s_target_invalid") from None
    return f"configmap/{config_map}"


def _show(prefix, config_map):
    raw = _kubectl(prefix, "get", config_map, "-o", "json")
    try:
        record = strict_json(raw)
        data = record.get("data", {})
        binary = record.get("binaryData", {})
        if FILENAME in data:
            return site_notice.read_record(data[FILENAME].encode("utf-8"))
        if FILENAME in binary:
            return site_notice.read_record(
                b64decode(binary[FILENAME], validate=True)
            )
    except NoticeError:
        raise
    except (AttributeError, TypeError, ValueError, RecursionError):
        raise NoticeError("site_notice_storage_invalid") from None
    return None


def _publish(prefix, config_map, notice):
    encoded = (
        canonical_json(notice).decode("utf-8") if notice is not None else None
    )
    _kubectl(
        prefix,
        "patch",
        config_map,
        "--type=merge",
        "--patch-file",
        "/dev/stdin",
        body={"data": {FILENAME: encoded}, "binaryData": {FILENAME: None}},
    )


def _restart(prefix):
    try:
        _kubectl(prefix, "rollout", "restart", WEB)
        _kubectl(
            prefix,
            "rollout",
            "status",
            WEB,
            f"--timeout={ROLLOUT_TIMEOUT}s",
            timeout=ROLLOUT_TIMEOUT + 15,
        )
    except (OSError, subprocess.SubprocessError):
        raise NoticeError("site_notice_k3s_rollout_failed") from None


def command(options):
    """Read or update the notice for one k3s web Deployment."""
    action = options.notice_action
    notice = site_notice.new_notice(options) if action == "set" else None
    prefix = [
        "kubectl",
        "--kubeconfig",
        options.kubeconfig,
        "--namespace",
        options.namespace,
    ]
    try:
        config_map = _target(prefix, write=action != "show")
        if action == "show":
            return site_notice.report(_show(prefix, config_map))
        _publish(prefix, config_map, notice)
    except (OSError, subprocess.SubprocessError):
        raise NoticeError("site_notice_k3s_request_failed") from None
    _restart(prefix)
    return site_notice.report(notice)
