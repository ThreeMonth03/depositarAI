"""Publish a site notice through the k3s web Deployment's ConfigMap."""

from __future__ import annotations

import argparse
import subprocess
from base64 import b64decode
from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.serialization import canonical_json, strict_json
from depositarai.website_backend import site_notice
from depositarai.website_backend.site_notice import (
    FILENAME,
    PROJECTED_MOUNT,
    NoticeError,
    SiteNotice,
)

WEB = "deployment/web"


def _kubectl(
    prefix: Sequence[str], *args: str, body: Mapping[str, Any] | None = None
):
    return subprocess.run(
        [*prefix, *args],
        input=canonical_json(body) if body is not None else b"",
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout


def _target(prefix: Sequence[str]):
    raw = _kubectl(prefix, "get", WEB, "-o", "json")
    try:
        pod = strict_json(raw)["spec"]["template"]["spec"]
        (web,) = (item for item in pod["containers"] if item["name"] == "web")
        (mount,) = (
            item for item in web["volumeMounts"] if item["name"] == "notice"
        )
        (root,) = (
            item["value"]
            for item in web["env"]
            if item["name"] == "WEB_PROJECTED_NOTICE_ROOT"
        )
        (config_map,) = (
            item["configMap"]
            for item in pod["volumes"]
            if item["name"] == "notice"
        )
        if (
            root != str(PROJECTED_MOUNT)
            or mount["mountPath"] != root
            or mount.get("readOnly") is not True
            or mount.keys() & {"subPath", "subPathExpr"}
            or config_map.get("items")
            or not config_map["name"]
        ):
            raise ValueError
        return f"configmap/{config_map['name']}"
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise NoticeError("site_notice_k3s_target_invalid") from None


def _show(prefix: Sequence[str], config_map: str):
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


def _publish(
    prefix: Sequence[str], config_map: str, notice: SiteNotice | None
):
    encoded = canonical_json(notice) if notice is not None else b""
    if len(encoded) > site_notice.MAX_BYTES:
        raise NoticeError("site_notice_storage_invalid")
    _kubectl(
        prefix,
        "patch",
        config_map,
        "--type=merge",
        "--patch-file",
        "/dev/stdin",
        body={
            "data": {FILENAME: encoded.decode("utf-8") if encoded else None},
            "binaryData": {FILENAME: None},
        },
    )


def command(options: argparse.Namespace):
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
        config_map = _target(prefix)
        if action == "show":
            return site_notice.report(_show(prefix, config_map))
        _publish(prefix, config_map, notice)
    except (OSError, subprocess.SubprocessError):
        raise NoticeError("site_notice_k3s_request_failed") from None
    return site_notice.report(notice)
