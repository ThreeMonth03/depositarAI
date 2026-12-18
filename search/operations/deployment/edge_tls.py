"""Prepare and operate the host TLS origin independently of releases."""

import fcntl
import os
import stat
import sys
from contextlib import contextmanager
from hashlib import sha256
from secrets import token_hex
from uuid import uuid4

from search.operations.deployment import edge_tls_config as tls
from search.operations.deployment import (
    runtime_docker,
)
from search.operations.deployment.gpu import contract, snapshot
from search.operations.image_recipes import NGINX_BASE
from search.operations.shared import container_logging, private_io
from search.serialization import canonical_json, strict_json

NAME = "depositar-edge-tls-origin"
STATE = "edge-tls"
ACTIVE = "active.json"
INTENT_LABEL = "io.depositar.edge-tls.intent"
PLAN_LIMIT = 16 * 1024
FILE_LIMIT = 256 * 1024
# A cutover can carry forward an already sealed office origin generation.
PREVIOUS_ORIGIN_IMAGE = (
    "nginx:1.30.4-alpine@sha256:"
    "dc5069ad14f19660b141b21236140b91656bf89bbc3e2417c70ae650cd66104c"
)
CONTAINER_FORMAT = (
    '{"ImageRef":{{json .Config.Image}},"User":{{json .Config.User}},'
    '"Entrypoint":{{json .Config.Entrypoint}},"Args":{{json .Config.Cmd}},'
    '"Host":{{json .HostConfig}},'
    '"Networks":{{json .NetworkSettings.Networks}}}'
)
CREATED_FORMAT = (
    '{"Name":{{json .Name}},"Image":{{json .Image}},'
    '"Labels":{{json .Config.Labels}},"Status":{{json .State.Status}},'
    '"Mounts":{{json .Mounts}}}'
)


def _require(condition):
    if not condition:
        raise ValueError("edge_tls_identity_invalid")


def _sha(raw):
    return sha256(raw).hexdigest()


@contextmanager
def _directory(path):
    fd = private_io.open_directory(path)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _locked(state_root):
    with _directory(state_root) as parent:
        try:
            fd = private_io.open_child_directory(parent, STATE, create=True)
        except FileExistsError:
            fd = private_io.open_child_directory(parent, STATE)
    try:
        with _origin_lock(fd, os.O_CREAT | os.O_RDWR, fcntl.LOCK_EX):
            yield fd
    finally:
        os.close(fd)


@contextmanager
def _origin_lock(fd, flags, mode):
    lock = os.open(
        "lock", flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=fd
    )
    try:
        info = os.fstat(lock)
        _require(
            stat.S_ISREG(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
        )
        fcntl.flock(lock, mode | fcntl.LOCK_NB)
        _require(
            private_io.identity(info)
            == private_io.identity(
                os.stat("lock", dir_fd=fd, follow_symlinks=False)
            )
        )
        yield
    finally:
        os.close(lock)


def _read(fd, name, limit=PLAN_LIMIT):
    return private_io.read_file(fd, name, mode=0o600, max_bytes=limit)


def prepare(
    state_root,
    entry,
    materials,
    *,
    bind_address,
    port,
    vm_address,
    fingerprints,
    transport=tls.DIRECT,
):
    """Seal the origin configuration, server key and public certificates."""
    if entry.edge_tls_subnet is None or os.geteuid() == 0 or os.getegid() == 0:
        raise ValueError("edge_tls_profile_required")
    network = tls.link_network(entry.edge_tls_subnet)
    bind_address = tls.transport_address(transport, bind_address)
    source = tls.origin_source(transport, vm_address, network)
    with _directory(materials) as fd:
        files = {name: _read(fd, name, FILE_LIMIT) for name in tls.MATERIAL}
    _require(
        all(
            b"PRIVATE KEY" not in files[name]
            for name in ("server.crt", "vm-ca.crt")
        )
    )
    files["nginx.conf"] = tls.render_origin(
        entry.public_origin, source, fingerprints, str(network[3]), 8080
    )
    files[tls.FINGERPRINT_SCRIPT] = tls.origin_script()
    plan = {
        "schema_version": 2,
        "image": NGINX_BASE,
        "subnet": str(network),
        "bind": bind_address,
        "port": tls.port_number(port),
        "files": {name: _sha(raw) for name, raw in files.items()},
    }
    generation = _sha(canonical_json(plan))
    state = state_root / STATE
    with _locked(state_root) as parent:
        try:
            _load_plan(state, generation)
        except FileNotFoundError:
            _publish_plan(parent, generation, plan, files)
    return generation


def _publish_plan(parent, generation, plan, files):
    staging = ".pending-" + uuid4().hex
    fd = private_io.open_child_directory(parent, staging, create=True)
    published = False
    try:
        for name, raw in files.items():
            private_io.write_file(fd, name, raw, max_bytes=FILE_LIMIT)
        private_io.write_json(fd, "plan.json", plan, max_bytes=PLAN_LIMIT)
        os.rename(staging, generation, src_dir_fd=parent, dst_dir_fd=parent)
        published = True
        os.fsync(parent)
    finally:
        try:
            if not published:
                _discard_staging(parent, fd, staging, (*files, "plan.json"))
        finally:
            os.close(fd)


def _discard_staging(parent, fd, staging, names):
    for name in names:
        try:
            os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            pass
    os.rmdir(staging, dir_fd=parent)


def _load_plan(state, generation, *, verify_budget=False):
    _require(type(generation) is str and contract.DIGEST.fullmatch(generation))
    with _directory(state / generation) as fd:
        raw = _read(fd, "plan.json")
        plan = strict_json(raw)
        _require(
            _sha(raw) == generation
            and type(plan) is dict
            and set(plan)
            == {"schema_version", "image", "subnet", "bind", "port", "files"}
            and plan["schema_version"] == 2
        )
        _require(
            plan["image"] in (NGINX_BASE, PREVIOUS_ORIGIN_IMAGE)
            and set(plan["files"]) == set(tls.FILES)
        )
        for name in tls.FILES:
            contents = _read(fd, name, FILE_LIMIT)
            _require(_sha(contents) == plan["files"][name])
            if verify_budget and name == "nginx.conf":
                tls.verify_origin_budget(contents)
    tls.link_network(plan["subnet"])
    tls.ipv4(plan["bind"])
    tls.port_number(plan["port"])
    return plan


def _read_record(fd):
    try:
        record = strict_json(_read(fd, ACTIVE))
    except FileNotFoundError:
        return None
    _require(
        type(record) is dict
        and set(record) - {"generation", "image", "network"}
        in ({"container"}, {"intent"})
        and {"generation", "image", "network"} <= record.keys()
        and all(type(value) is str for value in record.values())
        and contract.CONTAINER_ID.fullmatch(record["network"])
        and contract.IMAGE_ID.fullmatch(record["image"])
        and contract.DIGEST.fullmatch(record["generation"])
    )
    if "intent" in record:
        _require(contract.DIGEST.fullmatch(record["intent"]))
    else:
        _require(contract.CONTAINER_ID.fullmatch(record["container"]))
    return record


def reverse_origin_port(state_root):
    """Read the loopback port sealed by the active Docker origin."""
    state = state_root / STATE
    with (
        _directory(state) as fd,
        _origin_lock(fd, os.O_RDONLY, fcntl.LOCK_SH),
    ):
        record = _read_record(fd)
        _require(record is not None and "container" in record)
        plan = _load_plan(state, record["generation"])
        _require(plan["bind"] == tls.LOOPBACK)
        private_io.verify_directory(fd, state)
    return plan["port"]


def _link(command, network):
    row = strict_json(
        command(
            ["network", "inspect", "--format", "{{json .}}", tls.LINK]
        ).encode()
    )
    _require(
        row["Name"] == tls.LINK
        and contract.CONTAINER_ID.fullmatch(row["Id"])
        and row["Driver"] == "bridge"
        and row["Scope"] == "local"
        and row["Internal"] is False
        and row["EnableIPv6"] is False
        and not row.get("Options")
        and row["Labels"] == {tls.LINK_LABEL: "1"}
        and row["IPAM"]["Driver"] == "default"
        and row["IPAM"]["Config"] == [tls.link_ipam(network)]
    )
    return row["Id"]


def _mounts(directory):
    return {
        f"{tls.DIRECTORY}/{name}": str(directory / name) for name in tls.FILES
    }


def _user():
    return f"{os.geteuid()}:{os.getegid()}"


def _create_arguments(plan, directory, network, intent):
    args = [
        "container",
        "create",
        "--name",
        NAME,
        "--label",
        f"{INTENT_LABEL}={intent}",
        "--pull",
        "never",
        "--network",
        tls.LINK,
        "--ip",
        str(network[2]),
        "--publish",
        f"{plan['bind']}:{plan['port']}:{tls.PORT}/tcp",
        "--user",
        _user(),
        "--runtime",
        "runc",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--restart",
        "unless-stopped",
        "--pids-limit",
        "32",
        "--cpus",
        "0.5",
        "--memory",
        "64m",
        "--tmpfs",
        "/tmp:" + tls.TMPFS,
        "--env",
        "NVIDIA_VISIBLE_DEVICES=void",
        "--log-driver",
        container_logging.logging_config()["driver"],
    ]
    for key, value in container_logging.logging_config()["options"].items():
        args += ["--log-opt", f"{key}={value}"]
    for target, source in _mounts(directory).items():
        args += ["--mount", f"type=bind,src={source},dst={target},readonly"]
    return [*args, "--entrypoint", tls.ENTRYPOINT, plan["image"], *tls.ARGS]


def _container_settings(command, record, plan, network, *, created=False):
    observed = strict_json(
        command(
            [
                "container",
                "inspect",
                "--format",
                CONTAINER_FORMAT,
                record["container"],
            ]
        ).encode()
    )
    host = observed["Host"]
    bindings = {
        f"{tls.PORT}/tcp": [
            {"HostIp": plan["bind"], "HostPort": str(plan["port"])}
        ]
    }
    expected = {
        "ImageRef": plan["image"],
        "User": _user(),
        "Entrypoint": [tls.ENTRYPOINT],
        "Args": list(tls.ARGS),
    }
    _require(all(observed[key] == value for key, value in expected.items()))
    expected_host = {
        "NetworkMode": tls.LINK,
        "PortBindings": bindings,
        "ReadonlyRootfs": True,
        "CapDrop": ["ALL"],
        "SecurityOpt": ["no-new-privileges:true"],
        "Tmpfs": {"/tmp": tls.TMPFS},
    }
    _require(all(host[key] == value for key, value in expected_host.items()))
    _require(
        not host.get("UsernsMode")
        and not host.get("UTSMode")
        and host.get("CgroupnsMode") in (None, "", "private")
        and set(observed["Networks"]) == {tls.LINK}
    )
    peer = observed["Networks"][tls.LINK]
    if created:
        _require(
            peer["NetworkID"] in ("", record["network"])
            and peer["IPAMConfig"]["IPv4Address"] == str(network[2])
        )
    else:
        _require(
            peer["NetworkID"] == record["network"]
            and peer["IPAddress"] == str(network[2])
        )


def _verify_origin_logging(command, identifier):
    logging = command(
        [
            "container",
            "inspect",
            "--format",
            "{{json .HostConfig.LogConfig}}",
            identifier,
        ]
    )
    if strict_json(logging.encode()) != container_logging.inspect_config():
        raise ValueError("edge_tls_origin_logging_policy_invalid")


def _proof(command, collect, state, record, plan):
    network = tls.link_network(plan["subnet"])
    _require(_link(command, network) == record["network"])
    _container_settings(command, record, plan, network)
    row = collect._inspect(
        lambda argv: command(argv[len(collect.DOCKER_PREFIX) :]),
        record["container"],
    )
    binds = {
        mount["Destination"]: mount["Source"]
        for mount in row["Mounts"]
        if mount["Type"] == "bind" and mount["RW"] is False
    }
    _require(
        row["Image"] == record["image"]
        and binds == _mounts(state / record["generation"])
    )
    proof = contract.CPUContainerProof(
        record["container"],
        record["image"],
        contract.EDGE_TLS_CPU_ROLE,
        snapshot.cpu_projection_sha256(row),
    )
    snapshot._container(row, proof)
    return proof


def gpu_proofs(state_root, running_ids, command):
    """Admit only the current origin seal, using the GPU collector's budget."""
    from search.operations.deployment.gpu import collect

    state = state_root / STATE
    try:
        with _directory(state) as fd:
            record = _read_record(fd)
    except FileNotFoundError:
        return ()
    if record is None or record.get("container") not in running_ids:
        return ()
    plan = _load_plan(state, record["generation"])
    return (
        _proof(
            lambda args: command([*collect.DOCKER_PREFIX, *args]),
            collect,
            state,
            record,
            plan,
        ),
    )


@contextmanager
def switch_origin(state_root, subnet, command):
    """Verify the configured origin and hold its lock through the switch."""
    from search.operations.deployment.gpu import collect

    state = state_root / STATE
    try:
        fd = private_io.open_directory(state)
    except FileNotFoundError:
        _require(subnet is None)
        yield
        return
    try:
        with _origin_lock(fd, os.O_RDONLY, fcntl.LOCK_SH):
            record = _read_record(fd)
            if subnet is None:
                _require(record is None)
            else:
                _require(record is not None and "container" in record)
                plan = _load_plan(state, record["generation"])
                _require(
                    plan["subnet"] == subnet
                    and _named_container(command, running=True)
                    == record["container"]
                )
                _verify_origin_logging(command, record["container"])
                _proof(command, collect, state, record, plan)
            private_io.verify_directory(fd, state)
            yield
    finally:
        os.close(fd)


def cutover_generation(current, target, command):
    """Require the same office origin generation staged in the target root."""
    outgoing, incoming = (
        current.native_public_entry,
        target.native_public_entry,
    )
    subnet = outgoing and outgoing.edge_tls_subnet
    _require(subnet == (incoming and incoming.edge_tls_subnet))
    if subnet is None:
        _require(not _named_container(command))
        return None
    _require(outgoing.origin == incoming.origin)
    with switch_origin(current.state_root, subnet, command):
        with _directory(current.state_root / STATE) as fd:
            generation = _read_record(fd)["generation"]
        state = target.state_root / STATE
        with _directory(state) as fd:
            _require(_read_record(fd) is None)
            _load_plan(state, generation, verify_budget=True)
    return generation


def _named_container(command, *, running=False):
    raw = command(
        [
            "container",
            "ls",
            *([] if running else ["--all"]),
            "--quiet",
            "--no-trunc",
            "--filter",
            "name=^/" + NAME + "$",
        ]
    )
    identifier = raw.strip()
    _require(not identifier or contract.CONTAINER_ID.fullmatch(identifier))
    return identifier


def _pending_container(command, state, record, identifier, plan):
    observed = strict_json(
        command(
            ["container", "inspect", "--format", CREATED_FORMAT, identifier]
        ).encode()
    )
    directory = state / record["generation"]
    mounts = observed["Mounts"]
    _require(
        observed["Name"] == "/" + NAME
        and observed["Status"] == "created"
        and observed["Image"] == record["image"]
        and observed["Labels"].get(INTENT_LABEL) == record["intent"]
        and len(mounts) == len(tls.FILES)
        and all(m["Type"] == "bind" and m["RW"] is False for m in mounts)
        and {m["Destination"]: m["Source"] for m in mounts}
        == _mounts(directory)
    )
    network = tls.link_network(plan["subnet"])
    _require(_link(command, network) == record["network"])
    _container_settings(
        command,
        {**record, "container": identifier},
        plan,
        network,
        created=True,
    )


def _record_intent(fd, command, generation, network_id, image):
    image_id = command(
        ["image", "inspect", "--format", "{{.Id}}", image]
    ).strip()
    _require(contract.IMAGE_ID.fullmatch(image_id))
    record = {
        "generation": generation,
        "image": image_id,
        "network": network_id,
        "intent": token_hex(32),
    }
    private_io.write_json(
        fd, ACTIVE, record, replace=True, max_bytes=PLAN_LIMIT
    )
    return record


def _finish_creation(fd, command, state, record, named, plan, network):
    if not named:
        named = command(
            _create_arguments(
                plan, state / record["generation"], network, record["intent"]
            )
        ).strip()
        _require(contract.CONTAINER_ID.fullmatch(named))
    _pending_container(command, state, record, named, plan)
    active = {**record, "container": named}
    del active["intent"]
    private_io.write_json(
        fd, ACTIVE, active, replace=True, max_bytes=PLAN_LIMIT
    )
    return active


def start(state_root, generation, command):
    """Start the sealed origin and verify that Nginx loads its TLS material."""
    from search.operations.deployment.gpu import collect

    state = state_root / STATE
    with _locked(state_root) as fd:
        plan = _load_plan(state, generation, verify_budget=True)
        record = _read_record(fd)
        named = _named_container(command)
        network = tls.link_network(plan["subnet"])
        network_id = _link(command, network)
        if record is None:
            _require(not named)
            record = _record_intent(
                fd, command, generation, network_id, plan["image"]
            )
        _require(
            record["generation"] == generation
            and record["network"] == network_id
        )
        if "intent" in record:
            record = _finish_creation(
                fd, command, state, record, named, plan, network
            )
        else:
            _require(record["container"] == named)
        _verify_origin_logging(command, record["container"])
        command(["container", "start", record["container"]])
        command(
            [
                "container",
                "exec",
                record["container"],
                tls.ENTRYPOINT,
                "-t",
                "-c",
                f"{tls.DIRECTORY}/nginx.conf",
            ]
        )
        _proof(command, collect, state, record, plan)


def stop(state_root, command):
    with _locked(state_root) as fd:
        record = _read_record(fd)
        named = _named_container(command)
        if named:
            _require(record is not None)
            if "intent" in record:
                state = state_root / STATE
                plan = _load_plan(state, record["generation"])
                _pending_container(command, state, record, named, plan)
            else:
                _require(record["container"] == named)
                command(["container", "stop", "--time", "10", named])
            command(["container", "rm", named])
        if record is not None:
            os.unlink(ACTIVE, dir_fd=fd)
            os.fsync(fd)


def _native_config(options):
    try:
        budget = tls.ConnectionBudget(
            peer=int(options.peer_connections),
            total=int(options.total_connections),
            idle=int(options.idle_seconds),
            upstream_read=int(options.upstream_read_seconds),
        )
    except ValueError:
        raise tls.ConnectionBudgetError() from None
    config = tls.render_native(
        options.public_origin,
        options.bind_address,
        options.entry_port,
        listen_port=options.listen_port,
        budget=budget,
        hsts=options.hsts,
    )
    if options.action == "render-native":
        sys.stdout.buffer.write(config)
        return
    try:
        with _directory(options.directory) as fd:
            candidate = _read(fd, "nginx.conf", FILE_LIMIT)
    except (OSError, ValueError):
        raise tls.ConnectionBudgetError() from None
    if candidate != config:
        raise tls.ConnectionBudgetError()
    print(_sha(config))


def _operate(options):
    if options.action in ("render-native", "verify-native"):
        _native_config(options)
    elif options.action == "prepare-origin":
        from search.operations.deployment.public_entry.profile import (
            load_public_entry_config,
        )

        print(
            prepare(
                options.state_root,
                load_public_entry_config(options.entry_config),
                options.materials,
                bind_address=options.bind_address,
                port=options.port,
                vm_address=options.vm_address,
                fingerprints=options.client_sha256,
                transport=options.transport,
            )
        )
    else:
        docker = runtime_docker.Docker("/proc/self/fd", None)

        def command(args):
            return docker.call(args).decode("utf-8")

        if options.action == "start-origin":
            start(options.state_root, options.generation, command)
        else:
            stop(options.state_root, command)


def operate(options):
    """Run a command for the legacy native endpoint or Docker origin."""
    try:
        _operate(options)
    except tls.NativeEndpointConflictError as error:
        print(error.code, file=sys.stderr)
        return 1
    return 0
