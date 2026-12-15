"""Product-owned Redis for private release BFFs on one Docker host."""

from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import time

from search.operations.config import (
    DEFAULT_SESSION_PROJECT,
    validate_session_project,
)
from search.operations.deployment import runtime_docker
from search.operations.shared import (
    container_logging,
    namespace,
    network_pool,
    redis_retention,
)
from search.operations.deployment.images import build as image_build
from search.operations.deployment.restart import host
from search.operations.shared import private_io
from search.secrets import read_secret
from search.web.session_limits import (
    REDIS_CONTAINER_MEMORY,
    REDIS_MAX_MEMORY,
    SNAPSHOT_TTL_SECONDS,
)


REDIS_IMAGE = (
    "redis:8.4.2-alpine@sha256:"
    "e1b6db24cb4fdd89f4bc9be09f671ea3bec92fbd7042554f76c34aa2be9b59ad"
)
DIRECTORY = "sessions"
PROJECT_COLLISION = "release_session_project_collision"
LOCK_ROOT = Path("/run/user")
NETWORK_SUFFIX = "_private"
# Stored release sources can import the current module when re-rendered.
PROJECT = DEFAULT_SESSION_PROJECT
NETWORK = PROJECT + NETWORK_SUFFIX
SERVICE = "session-redis"
PASSWORD = "password"
SECRET_TARGET = "/run/secrets/session_redis_password"
ENTRYPOINT = ["/bin/sh", "/run/session-store/start.sh"]
MAX_RECORD_BYTES = 16384
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
AOF_DIR = "appendonlydir"
AOF_MANIFEST = "appendonly.aof.manifest"
AOF_INITIAL_LOG = "appendonly.aof.1.incr.aof"
AOF_ENTRY = re.compile(
    rb"file (appendonly\.aof\.([1-9][0-9]*)\.(base\.(?:rdb|aof)|incr\.aof)) "
    rb"seq \2 type ([bhi])(?: startoffset -?[0-9]+(?: endoffset -?[0-9]+)?)?"
)
PING = (
    'REDISCLI_AUTH="$(cat ' + SECRET_TARGET + ')" '
    "redis-cli --no-auth-warning --user sessions ping | grep -qx PONG"
)
HEALTH = ["CMD-SHELL", PING + " && " + redis_retention.REWRITE_READY]

_START_ACL = """#!/bin/sh
set -eu
umask 077
# Provisioning seeds the first manifest. A restart must have one already.
manifest=/data/appendonlydir/appendonly.aof.manifest
test -s "$manifest"
increment='^file appendonly[.]aof[.][0-9]+[.]incr[.]aof seq [0-9]+ type i( |$)'
grep -Eq "$increment" "$manifest"
password=$(cat /run/secrets/session_redis_password)
case "$password" in *[!0-9a-f]*|'') exit 1;; esac
test "${#password}" -eq 64
digest=$(printf '%s' "$password" | sha256sum)
digest=${digest%% *}
# The Redis 8.4 AOF replay client uses the default ACL for writes queued
# inside MULTI. Keep that user unable to authenticate.
printf 'user default off resetpass ~depositar:session:* -@all \
+set +del +zadd +zrem +zremrangebyscore +pexpireat +lpush +rpop\n\
user sessions on #%s \
~depositar:session:* -@all +auth +ping +eval +get +set +del \
+time +zadd +zrem +zcard +zremrangebyscore +pexpireat +pttl \
+llen +lpush +rpop\n' "$digest" \
> /tmp/users.acl
unset password digest
"""
_START_EXEC = "exec redis-server /run/session-store/redis.conf\n"
LEGACY_START = _START_ACL + _START_EXEC
START = (
    _START_ACL
    + f"snapshot_ttl_ms={SNAPSHOT_TTL_SECONDS * 1000}\n"
    + redis_retention.START_REWRITE
    + _START_EXEC
)

CONFIG = f"""bind 0.0.0.0
port 6379
protected-mode yes
aclfile /tmp/users.acl
dir /data
appendonly yes
appendfsync always
aof-load-truncated no
save ""
maxmemory {REDIS_MAX_MEMORY}
maxmemory-policy noeviction
maxclients 128
tcp-keepalive 30
loglevel warning
"""


class SessionStoreError(ValueError):
    def __init__(self, code="release_session_store_unverified"):
        super().__init__(code)


def _require(condition):
    if not condition:
        raise SessionStoreError()


def web_environment():
    return {
        "WEB_SESSION_REDIS_HOST": SERVICE,
        "WEB_SESSION_REDIS_PASSWORD_FILE": SECRET_TARGET,
    }


def web_mount(state_root):
    from search.operations.deployment.composition import _mount

    return _mount(Path(state_root) / DIRECTORY / PASSWORD, SECRET_TARGET)


def network_name(project):
    return project + NETWORK_SUFFIX


def release_project(compose):
    """Recover the project name from the sealed release network binding."""
    if not enabled(compose):
        return None
    name = compose["networks"]["sessions"]["name"]
    _require(type(name) is str and name.endswith(NETWORK_SUFFIX))
    return validate_session_project(name.removesuffix(NETWORK_SUFFIX))


def render(root, uid, gid, *, project):
    """Render the singleton independently of the routed release revision."""
    from search.operations.deployment.composition import _mount, _runtime

    data = _mount(root / "data", "/data")
    data["read_only"] = False
    return {
        "name": project,
        "services": {
            SERVICE: {
                **_runtime(
                    uid, gid, cpus=0.5, memory=REDIS_CONTAINER_MEMORY, pids=32
                ),
                "image": REDIS_IMAGE,
                "entrypoint": ENTRYPOINT,
                "command": [],
                "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
                "networks": ["private"],
                "volumes": [
                    web_mount(root.parent),
                    _mount(root / "start.sh", ENTRYPOINT[1]),
                    _mount(
                        root / "redis.conf", "/run/session-store/redis.conf"
                    ),
                    data,
                ],
                "healthcheck": {
                    "test": HEALTH,
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 6,
                },
            },
        },
        "networks": {
            "private": {
                "name": network_name(project),
                "internal": True,
                "attachable": False,
            }
        },
    }


def enabled(compose):
    return "sessions" in compose["networks"]


def root_for(compose):
    web = compose["services"]["web"]
    (mount,) = [
        mount for mount in web["volumes"] if mount["target"] == SECRET_TARGET
    ]
    return Path(mount["source"]).parent


def _assets(compose):
    return {
        "compose.json": private_io.canonical(compose),
        "start.sh": START.encode(),
        "redis.conf": CONFIG.encode(),
    }


def _predecessor(compose, raw):
    for logging in container_logging.PREDECESSOR_LOGGING:
        service = {**compose["services"][SERVICE], "logging": logging}
        start = START
        if logging == container_logging.LEGACY_LOGGING:
            # This seal predates both the driver and the AOF readiness gate.
            service["healthcheck"] = {
                **service["healthcheck"],
                "test": ["CMD-SHELL", PING],
            }
            start = LEGACY_START
        previous = {**compose, "services": {SERVICE: service}}
        if raw == private_io.canonical(previous):
            return previous, start
    raise SessionStoreError()


def _compose_seal(fd):
    return private_io.read_file(
        fd, "compose.json", mode=0o600, max_bytes=MAX_RECORD_BYTES
    )


def _verify_assets(root, fd, compose, *, start=START, resuming=False):
    assets = {**_assets(compose), "start.sh": start.encode()}
    for name, value in assets.items():
        recorded = private_io.read_file(
            fd, name, mode=0o600, max_bytes=MAX_RECORD_BYTES
        )
        _require(
            recorded == value
            or (resuming and name == "start.sh" and recorded == START.encode())
        )
    read_secret(root / PASSWORD)
    os.close(private_io.open_child_directory(fd, "data"))
    private_io.verify_directory(fd, root)


def _aof_file(fd, name, *, nonempty):
    descriptor = os.open(
        name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
    )
    try:
        info = os.fstat(descriptor)
        _require(
            stat.S_ISREG(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and (not nonempty or info.st_size > 0)
            and private_io.identity(info)[:5]
            == private_io.identity(
                os.stat(name, dir_fd=fd, follow_symlinks=False)
            )[:5]
        )
    finally:
        os.close(descriptor)


def _verify_manifest(fd):
    raw = private_io.read_file(
        fd, AOF_MANIFEST, mode=0o600, max_bytes=MAX_RECORD_BYTES
    )
    base, last_increment = False, 0
    for line in raw.splitlines():
        entry = AOF_ENTRY.fullmatch(line)
        _require(entry is not None)
        name, seq, kind, role = entry.groups()
        if role == b"h":
            # Redis can unlink history before publishing the next manifest.
            continue
        if role == b"b":
            _require(
                kind.startswith(b"base.") and not base and not last_increment
            )
            base = True
        else:
            sequence = int(seq)
            _require(kind == b"incr.aof" and sequence > last_increment)
            _require(base or last_increment or sequence == 1)
            last_increment = sequence
        _aof_file(fd, name.decode("ascii"), nonempty=role == b"b")
    _require(last_increment and raw.endswith(b"\n"))


def _verify_aof(fd):
    data = private_io.open_child_directory(fd, "data")
    try:
        aof = private_io.open_child_directory(data, AOF_DIR)
        try:
            _verify_manifest(aof)
        finally:
            os.close(aof)
    finally:
        os.close(data)


def _initialize_aof(data):
    # An empty initial increment is a valid Redis AOF. Only first
    # provisioning may create it, so all container starts require a manifest.
    aof = private_io.open_child_directory(data, AOF_DIR, create=True)
    try:
        log = os.open(
            AOF_INITIAL_LOG,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            dir_fd=aof,
        )
        try:
            os.fsync(log)
        finally:
            os.close(log)
        private_io.write_file(
            aof,
            AOF_MANIFEST,
            f"file {AOF_INITIAL_LOG} seq 1 type i\n".encode(),
            max_bytes=MAX_RECORD_BYTES,
        )
    finally:
        os.close(aof)


def _identity(fd):
    value = image_build._record(fd, "identity.json")
    _require(
        type(value) is dict
        and set(value) == {"container", "image", "network"}
        and all(
            type(value[key]) is str and CONTAINER_ID.fullmatch(value[key])
            for key in ("container", "network")
        )
        and type(value["image"]) is str
        and value["image"].startswith("sha256:")
        and CONTAINER_ID.fullmatch(value["image"][7:])
    )
    return value


def _network(network, peers, project):
    _require(
        network["Name"] == network_name(project)
        and network["Driver"] == "bridge"
        and network["Scope"] == "local"
        and network["Internal"] is True
        and network["Attachable"] is False
        and network["Ingress"] is False
        and network["EnableIPv6"] is False
        and network["Labels"]["com.docker.compose.project"] == project
        and network["Labels"]["com.docker.compose.network"] == "private"
        and set(network["Containers"] or {}) == peers
    )


def _container(row, service, network, project, *, running, ready):
    config, host = row["Config"], row["HostConfig"]
    _require(
        config["Labels"]["com.docker.compose.project"] == project
        and config["Labels"]["com.docker.compose.service"] == SERVICE
        and config["Labels"]["com.docker.compose.oneoff"] == "False"
        and config["Image"] == REDIS_IMAGE
        and config["Entrypoint"] == ENTRYPOINT
        and config["Cmd"] in (None, [])
        and config["User"] == service["user"]
        and "NVIDIA_VISIBLE_DEVICES=void" in config["Env"]
        and config["Healthcheck"]["Test"] == service["healthcheck"]["test"]
    )
    _require(
        host["Runtime"] == "runc"
        and host["Privileged"] is False
        and host["Init"] is True
        and not host.get("DeviceRequests")
        and not host.get("Devices")
        and not host.get("DeviceCgroupRules")
        and host["ReadonlyRootfs"] is True
        and not host.get("CapAdd")
        and host["CapDrop"] == ["ALL"]
        and host["SecurityOpt"]
        in (["no-new-privileges:true"], ["no-new-privileges"])
        and host["RestartPolicy"]["Name"] == "unless-stopped"
        and host["NanoCpus"] == service["cpus"] * 10**9
        and host["Memory"] == service["mem_limit"]
        and host["MemorySwap"] == service["memswap_limit"]
        and host["PidsLimit"] == service["pids_limit"]
        and host.get("LogConfig")
        == {
            "Type": service["logging"]["driver"],
            "Config": service["logging"]["options"],
        }
        and not host.get("PublishAllPorts")
        and not host.get("PortBindings")
    )
    expected_mounts = {
        (m["source"], m["target"], not m["read_only"])
        for m in service["volumes"]
    }
    _require(
        {
            (m["Source"], m["Destination"], m["RW"])
            for m in row["Mounts"]
            if m["Type"] == "bind"
        }
        == expected_mounts
        and len(row["Mounts"]) == len(expected_mounts)
    )
    attached = row["NetworkSettings"]["Networks"]
    name, network_id = network["Name"], network["Id"]
    allowed_id = (network_id,) if running else (network_id, "")
    _require(
        set(attached) == {name}
        and attached[name]["NetworkID"] in allowed_id
        and SERVICE in (attached[name]["Aliases"] or [])
    )
    if ready:
        state = row["State"]
        _require(
            state["Running"] is True
            and state["Paused"] is False
            and state["Restarting"] is False
            and state["Health"]["Status"] == "healthy"
        )


def _verify(
    compose, rows, network, web_ids, identity, *, running=True, ready=True
):
    (row,) = rows
    _require(
        row["Id"] == identity["container"]
        and row["Image"] == identity["image"]
        and network["Id"] == identity["network"]
    )
    peers = {row["Id"], *web_ids}
    if not running:
        _require(set(network["Containers"] or {}) <= peers)
        peers = set(network["Containers"] or {})
    _network(network, peers, compose["name"])
    _container(
        row,
        compose["services"][SERVICE],
        network,
        compose["name"],
        running=running,
        ready=ready,
    )


def _config(root, project=DEFAULT_SESSION_PROJECT):
    return render(root, os.geteuid(), os.getegid(), project=project)


def _recorded(release, *, allow_legacy_logging=False):
    root = root_for(release)
    fd = private_io.open_directory(root)
    try:
        compose = _config(root, release_project(release))
        start = START
        if allow_legacy_logging:
            raw = _compose_seal(fd)
            if raw != private_io.canonical(compose):
                compose, start = _predecessor(compose, raw)
        _verify_assets(root, fd, compose, start=start)
        return compose, _identity(fd)
    finally:
        os.close(fd)


def recorded(release):
    """Read the immutable product store identity from the release's mount."""
    return _recorded(release)[1]


def verify(release, rows, network, webs, *, allow_legacy_logging=False):
    """Prove the store plus precisely the expected BFF peers."""
    try:
        if allow_legacy_logging:
            compose, identity = _recorded(release, allow_legacy_logging=True)
        else:
            identity = recorded(release)
            compose = _config(root_for(release), release_project(release))
        project = compose["name"]
        _verify(
            compose,
            rows,
            network,
            {web["Id"] for web in webs},
            identity,
        )
        for web in webs:
            attachment = web["NetworkSettings"]["Networks"][
                network_name(project)
            ]
            _require(
                attachment["NetworkID"] == network["Id"]
                and attachment["EndpointID"]
                == network["Containers"][web["Id"]]["EndpointID"]
            )
    except (OSError, ValueError, KeyError, TypeError):
        raise SessionStoreError() from None


def verify_recoverable(release, docker, web_ids, identity, *, running):
    """Check the recorded store capability before recovery can start it."""
    try:
        root = root_for(release)
        project = release_project(release)
        if not running:
            fd = private_io.open_directory(root)
            try:
                _verify_aof(fd)
            finally:
                os.close(fd)
        rows, network = _observe(docker, project)
        _verify(
            _config(root, project),
            rows,
            network,
            web_ids,
            identity,
            running=running,
            ready=False,
        )
    except (OSError, ValueError, KeyError, TypeError):
        raise SessionStoreError() from None


def _provision(root, fd, compose):
    names = set(os.listdir(fd))
    for name, value in _assets(compose).items():
        if name not in names:
            private_io.write_file(fd, name, value, max_bytes=MAX_RECORD_BYTES)
    if PASSWORD not in names:
        _require("data" not in names)
        private_io.write_file(
            fd, PASSWORD, secrets.token_hex(32).encode(), max_bytes=64
        )
    fresh = "data" not in names
    data = private_io.open_child_directory(fd, "data", create=fresh)
    try:
        if fresh:
            _initialize_aof(data)
    finally:
        os.close(data)
    _verify_assets(root, fd, compose)
    _verify_aof(fd)


def _migrate_logging(root, fd, compose):
    raw = _compose_seal(fd)
    if raw == private_io.canonical(compose):
        return
    legacy, start = _predecessor(compose, raw)
    _verify_assets(root, fd, legacy, start=start, resuming=True)
    _verify_aof(fd)
    if start != START:
        # Publish Compose last so an interrupted offline migration can retry.
        private_io.write_file(
            fd,
            "start.sh",
            START.encode(),
            replace=True,
            max_bytes=MAX_RECORD_BYTES,
        )
    private_io.write_file(
        fd,
        "compose.json",
        private_io.canonical(compose),
        replace=True,
        max_bytes=MAX_RECORD_BYTES,
    )


def _start(docker, root, *, pull_missing):
    docker.call(
        [
            "compose",
            "--env-file",
            "/dev/null",
            "--file",
            str(root / "compose.json"),
            "up",
            "--detach",
            "--no-recreate",
            "--no-build",
            "--pull",
            "missing" if pull_missing else "never",
            "--wait",
            "--wait-timeout",
            "60",
            SERVICE,
        ],
        timeout=180,
    )


def _inventory(docker, project):
    return runtime_docker.project_inventory(
        docker, project, exact_network=network_name(project)
    )


def _observe(docker, project, inventory=None):
    ids, names = (
        _inventory(docker, project) if inventory is None else inventory
    )
    name = network_name(project)
    _require(len(ids) == 1 and names == {name})
    rows = image_build._json(docker.call(["inspect", *ids]))
    (network,) = image_build._json(docker.call(["network", "inspect", name]))
    return rows, network


def _verified_restart(root, fd, docker, project):
    compose = _config(root, project)
    _verify_assets(root, fd, compose)
    _verify_aof(fd)
    identity = _identity(fd)
    rows, network = _observe(docker, project)
    (row,) = rows
    running = host._running(row)
    _verify(
        compose, rows, network, set(), identity, running=running, ready=running
    )
    layer = host.Layer(
        "sessions",
        project,
        {SERVICE: identity["container"]},
        {SERVICE: identity["image"]},
    )
    return compose, identity, layer, running


def _restart_verified(docker, prepared, sleep):
    compose, identity, layer, running = prepared
    if running:
        return False
    host.start(docker, [layer], {identity["container"]: False}, sleep)
    rows, network = _observe(docker, compose["name"])
    _verify(compose, rows, network, set(), identity)
    return True


def observe_existing(docker, root, project):
    """Check Docker name ownership before provisioning or cutover."""
    inventory = _inventory(docker, project)
    if not any(inventory):
        return None
    ids, networks = inventory
    if len(ids) != 1 or networks != {network_name(project)}:
        raise SessionStoreError(PROJECT_COLLISION)
    rows, network = _observe(docker, project, inventory)
    (row,) = rows
    if not any(
        mount["Type"] == "bind"
        and mount["Destination"] == "/data"
        and mount["Source"] == str(root / "data")
        for mount in row["Mounts"]
    ):
        raise SessionStoreError(PROJECT_COLLISION)
    return rows, network


@contextmanager
def _project_lock(docker, project):
    # Use the same host-local directory for all state roots of this account.
    root = LOCK_ROOT / str(os.geteuid())
    namespace.check_directory(root, private=True)
    parent = private_io.open_directory(root)
    lock = None
    try:
        daemon = image_build._json(
            docker.call(["info", "--format", "{{json .ID}}"], timeout=15)
        )
        _require(
            type(daemon) is str
            and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", daemon)
        )
        digest = hashlib.sha256(f"{daemon}\0{project}".encode()).hexdigest()
        name = f"depositarai-session-{digest}.lock"
        lock = os.open(
            name,
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=parent,
        )
        _verify_project_lock(parent, name, lock)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SessionStoreError(PROJECT_COLLISION) from None
        private_io.verify_directory(parent, root)
        _verify_project_lock(parent, name, lock)
        yield
    finally:
        if lock is not None:
            os.close(lock)
        os.close(parent)


def _verify_project_lock(parent, name, lock):
    info = os.fstat(lock)
    _require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_nlink == 1
        and private_io.identity(info)
        == private_io.identity(
            os.stat(name, dir_fd=parent, follow_symlinks=False)
        )
    )


def _ensure(root, fd, docker, project, *, pull_missing, reserved):
    if "identity.json" in os.listdir(fd):
        prepared = _verified_restart(root, fd, docker, project)
        _restart_verified(docker, prepared, time.sleep)
        return
    with _project_lock(docker, project):
        _provision_runtime(root, fd, docker, project, pull_missing, reserved)


def _provision_runtime(root, fd, docker, project, pull_missing, reserved):
    existing = observe_existing(docker, root, project)
    compose = _config(root, project)
    if existing is None and "compose.json" in os.listdir(fd):
        _migrate_logging(root, fd, compose)
    _provision(root, fd, compose)
    if existing is None:
        with network_pool.provision(docker.call, compose, reserved=reserved):
            _start(docker, root, pull_missing=pull_missing)
        existing = _observe(docker, project)
    rows, network = existing
    (row,) = rows
    image = docker.inspect(REDIS_IMAGE)
    identity = {
        "container": row["Id"],
        "image": image["Id"],
        "network": network["Id"],
    }
    _verify(compose, rows, network, set(), identity)
    private_io.write_json(
        fd, "identity.json", identity, max_bytes=MAX_RECORD_BYTES
    )


def ensure(
    store,
    docker,
    *,
    project=DEFAULT_SESSION_PROJECT,
    pull_missing=True,
    reserved=(),
):
    """Provision once under the product lock, then keep the same runtime.

    Set pull_missing to False when the caller has preloaded the pinned image.
    """
    try:
        project = validate_session_project(project)
        fd = private_io.open_child_directory(
            store.fd, DIRECTORY, create=DIRECTORY not in os.listdir(store.fd)
        )
        try:
            _ensure(
                store.root / DIRECTORY,
                fd,
                docker,
                project,
                pull_missing=pull_missing,
                reserved=reserved,
            )
        finally:
            os.close(fd)
    except (network_pool.NetworkPoolError, SessionStoreError):
        raise
    except (OSError, ValueError, KeyError, TypeError):
        raise SessionStoreError() from None


@contextmanager
def maintenance_recovery(store, docker, sleep, *, project):
    """Verify a recorded store with no release peers under the product lock."""
    try:
        root = store.root / DIRECTORY
        fd = private_io.open_child_directory(store.fd, DIRECTORY)
        try:
            prepared = _verified_restart(root, fd, docker, project)
            yield lambda: _restart_verified(docker, prepared, sleep)
        finally:
            os.close(fd)
    except (OSError, ValueError, KeyError, TypeError):
        raise SessionStoreError() from None
