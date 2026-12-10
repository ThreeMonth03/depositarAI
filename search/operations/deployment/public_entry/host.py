"""Bind a separate authenticated CPU website to an existing private release.

Preparation never changes the catalog, models, native gateway or active
release. Docker inspection verifies the opt-in website image contract; actual
browser verification and upstream HTTPS readiness require operator acceptance.
"""

from __future__ import annotations

import copy
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import uuid

from search.serialization import strict_json
from search.transport.version import CONVERSATION_CONTRACT_VERSION
from search.operations.deployment import composition
from search.operations.deployment.public_entry import modes
from search.operations.deployment.public_entry import profile as public_entry
from search.operations.shared import persistent_usage, private_io


IMAGE = re.compile(r"sha256:[0-9a-f]{64}\Z")
RELEASE = re.compile(r"depositar-ai-release-[0-9a-f]{12}-[0-9a-f]{12}\Z")
CAPABILITY = "io.depositar.ai.public-entry.version"
# Version 4 websites know the guest-only "anonymous" mode, which older ones
# refuse on every request; since version 3 they prove busy turns, so the
# entrance can return their quota.
CAPABILITY_VERSION = "4"
FRONTEND_CAPABILITY = "io.depositar.ai.frontend.version"
CONVERSATION_CAPABILITY = "io.depositar.ai.conversation.version"


def _read(path, limit=2 * 1024**2):
    path = Path(path)
    descriptor = private_io.open_directory(path.parent)
    try:
        return private_io.read_file(
            descriptor, path.name, mode=0o600, max_bytes=limit
        )
    finally:
        os.close(descriptor)


def inspect_web_image(image):
    if type(image) is not str or IMAGE.fullmatch(image) is None:
        raise ValueError("public_entry_web_image_invalid")
    result = subprocess.run(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            '{"Id":{{json .Id}},"Labels":{{json .Config.Labels}}}',
            image,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
        check=True,
    )
    if len(result.stdout) > 64 * 1024:
        raise ValueError("public_entry_web_image_invalid")
    return strict_json(result.stdout)


def _web_revision(image, image_proof, frontend_image, frontend_proof):
    labels = image_proof.get("Labels") if type(image_proof) is dict else None
    revision = (
        labels.get("org.opencontainers.image.revision")
        if type(labels) is dict
        else None
    )
    frontend_labels = (
        frontend_proof.get("Labels") if type(frontend_proof) is dict else None
    )
    if (
        type(image) is not str
        or IMAGE.fullmatch(image) is None
        or type(image_proof) is not dict
        or image_proof.get("Id") != image
        or type(labels) is not dict
        or labels.get(CAPABILITY) != CAPABILITY_VERSION
        or labels.get(CONVERSATION_CAPABILITY)
        != str(CONVERSATION_CONTRACT_VERSION)
        or type(revision) is not str
        or re.fullmatch(r"[0-9a-f]{40}", revision) is None
    ):
        raise ValueError("public_entry_web_image_invalid")
    if (
        type(frontend_image) is not str
        or IMAGE.fullmatch(frontend_image) is None
        or type(frontend_proof) is not dict
        or frontend_proof.get("Id") != frontend_image
        or type(frontend_labels) is not dict
        or frontend_labels.get(FRONTEND_CAPABILITY) != "1"
        or frontend_labels.get(CAPABILITY) != CAPABILITY_VERSION
        or frontend_labels.get("org.opencontainers.image.revision") != revision
    ):
        raise ValueError("public_entry_frontend_image_invalid")
    return revision


def bind_public_web(
    config,
    rendered,
    release,
    image,
    image_proof,
    frontend_image,
    frontend_proof,
):
    """Bind an isolated standalone candidate to a separate website."""
    revision = _web_revision(
        image, image_proof, frontend_image, frontend_proof
    )
    if (
        type(release) is not dict
        or type(release.get("name")) is not str
        or RELEASE.fullmatch(release["name"]) is None
    ):
        raise ValueError("public_entry_release_invalid")
    try:
        network = release["networks"]["website"]["name"]
        if "sessions" in release["networks"]:
            raise ValueError("public_entry_native_gateway_required")
        website = release["services"]["web"]
        api = release["services"]["conversation-api"]
        if type(website) is not dict or type(api) is not dict:
            raise ValueError("public_entry_release_invalid")
        key_mounts = [
            mount
            for mount in website["volumes"]
            if mount["target"] == "/run/secrets/api_key"
        ]
    except (KeyError, TypeError):
        raise ValueError("public_entry_release_invalid") from None
    if (
        network != release["name"] + "_website"
        or website.get("environment", {}).get("WEB_UPSTREAM")
        != "http://conversation-api:8000"
        or len(key_mounts) != 1
        or key_mounts[0].get("read_only") is not True
        or key_mounts[0].get("type") != "bind"
        or type(api.get("image")) is not str
        or IMAGE.fullmatch(api["image"]) is None
        or api.get("ports")
        or website.get("ports")
    ):
        raise ValueError("public_entry_release_invalid")
    key_path = Path(key_mounts[0]["source"])
    raw_key = _read(key_path, 65)
    if re.fullmatch(rb"[0-9a-f]{64}\n?", raw_key) is None:
        raise ValueError("public_entry_api_key_invalid")
    result = _bind_website(
        config, rendered, image, frontend_image, revision, key_path
    )
    compose = result["compose"]
    compose["networks"]["existing-release"] = {
        "external": True,
        "name": network,
    }
    compose["services"]["public-web"]["networks"]["existing-release"] = {}
    compose["x-depositar-plan"]["private_backend"] = {
        "schema_version": 1,
        "release_project": release["name"],
        "network_name": network,
        "api_image": api["image"],
    }
    return result


def _bind_website(config, rendered, image, frontend_image, revision, key_path):
    uid, gid = os.geteuid(), os.getegid()
    result = copy.deepcopy(rendered)
    compose = result["compose"]
    if (
        "public-web" in compose["services"]
        or "existing-release" in compose["networks"]
    ):
        raise ValueError("public_entry_binding_exists")
    notice_mount = public_entry.standalone_notice_mount(key_path)
    compose["services"]["public-web"] = {
        **composition._runtime(
            uid, gid, cpus=1, memory=512 * 1024**2, pids=64
        ),
        "image": image,
        "networks": {"website": {"aliases": ["web"]}},
        "environment": {
            "WEB_ORIGIN": config.public_origin,
            "WEB_UPSTREAM": "http://conversation-api:8000",
            "WEB_EDGE_SECRET_FILE": "/run/secrets/public_edge_key",
            "NVIDIA_VISIBLE_DEVICES": "void",
        },
        "volumes": [
            composition._mount(key_path, "/run/secrets/api_key"),
            composition._mount(
                config.edge_secret_file, "/run/secrets/public_edge_key"
            ),
            notice_mount,
        ],
        "healthcheck": composition._http_health(8000),
    }
    compose["services"]["public-frontend"] = {
        **composition._runtime(
            uid, gid, cpus=0.5, memory=64 * 1024**2, pids=32
        ),
        "image": frontend_image,
        "networks": ["website"],
        "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
        "depends_on": {"public-web": {"condition": "service_healthy"}},
        "healthcheck": {
            "test": [
                "CMD-SHELL",
                (
                    "wget -q -O /dev/null http://127.0.0.1:8080/"
                    "healthz && wget -q -O - http://127.0.0.1:8080/ | "
                    "grep -Fq '<div id=\"root\"></div>'"
                ),
            ],
            "interval": "5s",
            "timeout": "3s",
            "retries": 12,
        },
    }
    compose["services"]["public-entry"]["depends_on"]["public-frontend"] = {
        "condition": "service_healthy"
    }
    result["status"] = "public_entry_prepared"
    plan = compose.setdefault("x-depositar-plan", {})
    plan["status"] = "public_entry_prepared"
    plan["revision"] = revision
    plan["site_notice"] = notice_mount["source"]
    return result


def configured_entry(
    config,
    release_compose,
    web_image,
    web_nginx_image,
    image_inspector,
    *,
    sealed_ingress=None,
):
    rendered = public_entry.render_public_entry(
        config, sealed_ingress=sealed_ingress
    )
    if config.native_gateway_subnet is not None:
        if any(
            value is not None
            for value in (
                release_compose,
                web_image,
                web_nginx_image,
            )
        ):
            raise ValueError("public_entry_native_gateway_required")
        return rendered
    if release_compose is None:
        raise ValueError("public_entry_backend_source_invalid")
    images = (
        web_image,
        image_inspector(web_image),
        web_nginx_image,
        image_inspector(web_nginx_image),
    )
    return bind_public_web(
        config,
        rendered,
        strict_json(_read(release_compose)),
        *images,
    )


def _verify_existing_preparation(descriptor, assets, report):
    """Verify the saved report and assets using a borrowed directory FD."""
    saved = strict_json(
        private_io.read_file(
            descriptor, "prepared.json", mode=0o600, max_bytes=65536
        )
    )
    if saved != report:
        raise ValueError("public_entry_preparation_changed")
    for filename, raw in assets.items():
        if (
            private_io.read_file(
                descriptor, filename, mode=0o600, max_bytes=2 * 1024**2
            )
            != raw
        ):
            raise ValueError("public_entry_preparation_changed")


def _verify_mode_preparation(root, descriptor):
    saved = strict_json(
        private_io.read_file(
            descriptor, "compose.json", mode=0o600, max_bytes=2 * 1024**2
        )
    )
    if "quota_modes" in saved.get("x-depositar-plan", {}):
        modes.initialize(root, existing=True)


def _stage_prepared(root, parent, assets, report, state_directories):
    files = [
        name
        for name in os.listdir(parent)
        if name.startswith(".public-entry-staging-")
    ]
    used = persistent_usage.directory_bytes(parent, files, allocated=True)
    reserve = persistent_usage.publication_bytes(
        parent, *map(len, assets.values()), len(private_io.canonical(report))
    )
    if used + reserve > persistent_usage.ENTRY_STAGING_BYTES:
        raise public_entry.PublicEntryError("public_entry_staging_capacity")
    name = ".public-entry-staging-" + uuid.uuid4().hex
    descriptor = private_io.open_child_directory(parent, name, create=True)
    try:
        for directory in state_directories:
            data = private_io.open_child_directory(
                descriptor, directory, create=True
            )
            os.close(data)
        for filename, raw in assets.items():
            private_io.write_file(
                descriptor, filename, raw, max_bytes=2 * 1024**2
            )
        private_io.write_json(
            descriptor, "prepared.json", report, max_bytes=65536
        )
        private_io.verify_directory(parent, root)
        # Refuse even an empty directory created outside the preparation lock.
        if os.path.lexists(root / "public-entry"):
            raise ValueError("public_entry_destination_exists")
        os.rename(name, "public-entry", src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)
    finally:
        os.close(descriptor)


def _publish_prepared(
    root,
    assets,
    report,
    state_directories=("redis-data",),
    *,
    enable_modes=False,
):
    """
    Publish a complete preparation; failed staging never replaces live state.
    """
    parent = private_io.open_directory(root)
    lock = descriptor = None
    try:
        lock = os.open(
            ".public-entry-prepare.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=parent,
        )
        info = os.fstat(lock)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("public_entry_lock_unsafe")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            os.stat("public-entry", dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            if enable_modes:
                modes.initialize(root)
            _stage_prepared(root, parent, assets, report, state_directories)
        else:
            descriptor = private_io.open_child_directory(
                parent, "public-entry"
            )
            if enable_modes:
                _verify_mode_preparation(root, descriptor)
            _verify_existing_preparation(descriptor, assets, report)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if lock is not None:
            os.close(lock)
        os.close(parent)


def prepare_public_entry(
    config_path,
    release_compose,
    web_image,
    web_nginx_image,
    *,
    image_inspector=inspect_web_image,
    sealed_ingress=None,
):
    config = public_entry.load_public_entry_config(Path(config_path))
    rendered = configured_entry(
        config,
        release_compose,
        web_image,
        web_nginx_image,
        image_inspector,
        sealed_ingress=sealed_ingress,
    )
    plan = rendered["compose"]["x-depositar-plan"]
    if "site_notice" in plan:
        public_entry.verify_notice_directory(plan["site_notice"], create=True)
    assets = {
        name: value.encode("utf-8")
        for name, value in rendered["assets"].items()
    }
    assets["compose.json"] = private_io.canonical(rendered["compose"])
    report = {
        "schema_version": 1,
        "status": "public_entry_prepared",
        "compose_file": str(config.state_root / "public-entry/compose.json"),
        "web_image": web_image,
        "web_nginx_image": web_nginx_image,
        "revision": plan.get("revision"),
        "files": {
            name: hashlib.sha256(raw).hexdigest()
            for name, raw in assets.items()
        },
        "deployment_performed": False,
        "public_readiness_verified": False,
        "active_changed": False,
    }
    _publish_prepared(
        config.state_root,
        assets,
        report,
        rendered["state_directories"],
        enable_modes="quota_modes" in plan,
    )
    return report


def up_public_entry(
    config_path,
    release_compose,
    web_image,
    web_nginx_image,
    *,
    runner=subprocess.run,
    image_inspector=inspect_web_image,
    reuse_stopped_state=False,
):
    from .updates import bootstrap_public_entry

    return bootstrap_public_entry(
        config_path,
        release_compose,
        web_image,
        web_nginx_image,
        runner=runner,
        image_inspector=image_inspector,
        reuse_stopped_state=reuse_stopped_state,
    )
