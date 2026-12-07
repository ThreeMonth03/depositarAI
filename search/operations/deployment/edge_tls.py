"""Prepare and operate the host TLS origin independently of releases."""

import argparse
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import stat
import subprocess
import sys
from uuid import uuid4

from search.operations.deployment import edge_tls_config as tls, runtime_docker
from search.operations.deployment.gpu import contract, snapshot
from search.operations.deployment.source_bundle import NGINX_BASE
from search.operations.shared import private_io
from search.serialization import canonical_json, strict_json


NAME = "depositar-edge-tls-origin"
STATE = "edge-tls"
ACTIVE = "active.json"
PLAN_LIMIT = 16 * 1024
FILE_LIMIT = 256 * 1024
CONTAINER_FORMAT = (
    '{"ImageRef":{{json .Config.Image}},"User":{{json .Config.User}},'
    '"Entrypoint":{{json .Config.Entrypoint}},"Args":{{json .Config.Cmd}},'
    '"Host":{{json .HostConfig}},'
    '"Networks":{{json .NetworkSettings.Networks}}}'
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
        lock = os.open(
            "lock",
            os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=fd,
        )
        try:
            info = os.fstat(lock)
            _require(
                stat.S_ISREG(info.st_mode)
                and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_uid == os.geteuid()
                and info.st_nlink == 1
            )
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield fd
        finally:
            os.close(lock)
    finally:
        os.close(fd)


def _read(fd, name, limit=PLAN_LIMIT):
    return private_io.read_file(fd, name, mode=0o600, max_bytes=limit)


def prepare(
    state_root, entry, materials, *, bind_address, port, vm_address, serials
):
    """Seal the origin configuration, server key and public certificates."""
    if entry.edge_tls_subnet is None or os.geteuid() == 0 or os.getegid() == 0:
        raise ValueError("edge_tls_profile_required")
    network = tls.link_network(entry.edge_tls_subnet)
    with _directory(materials) as fd:
        files = {name: _read(fd, name, FILE_LIMIT) for name in tls.MATERIAL}
    _require(
        all(
            b"PRIVATE KEY" not in files[name]
            for name in ("server.crt", "vm-ca.crt")
        )
    )
    files["nginx.conf"] = tls.render_origin(
        entry.public_origin, vm_address, serials, str(network[3]), 8080
    )
    plan = {
        "schema_version": 1,
        "image": NGINX_BASE,
        "subnet": str(network),
        "bind": tls.ipv4(bind_address),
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


def _load_plan(state, generation):
    _require(type(generation) is str and contract.DIGEST.fullmatch(generation))
    with _directory(state / generation) as fd:
        raw = _read(fd, "plan.json")
        plan = strict_json(raw)
        _require(
            _sha(raw) == generation
            and set(plan)
            == {"schema_version", "image", "subnet", "bind", "port", "files"}
            and plan["schema_version"] == 1
        )
        _require(
            plan["image"] == NGINX_BASE
            and set(plan["files"]) == set(tls.FILES)
        )
        for name in tls.FILES:
            _require(_sha(_read(fd, name, FILE_LIMIT)) == plan["files"][name])
    tls.link_network(plan["subnet"])
    tls.ipv4(plan["bind"])
    tls.port_number(plan["port"])
    return plan


def _read_active(fd):
    try:
        record = strict_json(_read(fd, ACTIVE))
    except FileNotFoundError:
        return None
    _require(
        type(record) is dict
        and set(record) == {"generation", "container", "image", "network"}
        and all(type(value) is str for value in record.values())
        and contract.CONTAINER_ID.fullmatch(record["container"])
        and contract.CONTAINER_ID.fullmatch(record["network"])
        and contract.IMAGE_ID.fullmatch(record["image"])
        and contract.DIGEST.fullmatch(record["generation"])
    )
    return record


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


def _create_arguments(plan, directory, network):
    args = [
        "container",
        "create",
        "--name",
        NAME,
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
        "json-file",
        "--log-opt",
        "max-size=5m",
        "--log-opt",
        "max-file=2",
    ]
    for target, source in _mounts(directory).items():
        args += ["--mount", f"type=bind,src={source},dst={target},readonly"]
    return [*args, "--entrypoint", tls.ENTRYPOINT, NGINX_BASE, *tls.ARGS]


def _container_settings(command, record, plan, network):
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
        "ImageRef": NGINX_BASE,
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
    _require(
        peer["NetworkID"] == record["network"]
        and peer["IPAddress"] == str(network[2])
    )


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
            record = _read_active(fd)
    except FileNotFoundError:
        return ()
    if record is None or record["container"] not in running_ids:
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


def _named_container(command):
    raw = command(
        [
            "container",
            "ls",
            "--all",
            "--quiet",
            "--no-trunc",
            "--filter",
            "name=^/" + NAME + "$",
        ]
    )
    identifier = raw.strip()
    _require(not identifier or contract.CONTAINER_ID.fullmatch(identifier))
    return identifier


def start(state_root, generation, command):
    """Start the sealed origin and verify that Nginx loads its TLS material."""
    from search.operations.deployment.gpu import collect

    state = state_root / STATE
    with _locked(state_root) as fd:
        plan = _load_plan(state, generation)
        record = _read_active(fd)
        named = _named_container(command)
        network = tls.link_network(plan["subnet"])
        network_id = _link(command, network)
        if record is None:
            _require(not named)
            image_id = command(
                ["image", "inspect", "--format", "{{.Id}}", NGINX_BASE]
            ).strip()
            _require(contract.IMAGE_ID.fullmatch(image_id))
            identifier = command(
                _create_arguments(plan, state / generation, network)
            ).strip()
            _require(contract.CONTAINER_ID.fullmatch(identifier))
            record = {
                "generation": generation,
                "container": identifier,
                "image": image_id,
                "network": network_id,
            }
            private_io.write_json(fd, ACTIVE, record, max_bytes=PLAN_LIMIT)
        else:
            _require(
                record["generation"] == generation
                and record["container"] == named
                and record["network"] == network_id
            )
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
        record = _read_active(fd)
        named = _named_container(command)
        if named:
            _require(record is not None and record["container"] == named)
            command(["container", "stop", "--time", "10", named])
            command(["container", "rm", named])
        if record is not None:
            os.unlink(ACTIVE, dir_fd=fd)
            os.fsync(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    origin = commands.add_parser("prepare-origin")
    origin.add_argument("--state-root", type=Path, required=True)
    origin.add_argument("--entry-config", type=Path, required=True)
    origin.add_argument("--materials", type=Path, required=True)
    origin.add_argument("--bind-address", required=True)
    origin.add_argument("--port", type=int, required=True)
    origin.add_argument("--vm-address", required=True)
    origin.add_argument("--client-serial", action="append", required=True)
    for action in ("start-origin", "stop-origin"):
        operation = commands.add_parser(action)
        operation.add_argument("--state-root", type=Path, required=True)
        if action == "start-origin":
            operation.add_argument("--generation", required=True)
    vm = commands.add_parser("render-vm")
    vm.add_argument("--public-origin", required=True)
    vm.add_argument("--origin-name", required=True)
    vm.add_argument("--origin-address", required=True)
    vm.add_argument("--origin-port", type=int, required=True)
    options = parser.parse_args()
    try:
        _operate(options)
    except (
        ValueError,
        OSError,
        subprocess.SubprocessError,
        KeyError,
        TypeError,
    ):
        print("edge_tls_operation_failed", file=sys.stderr)
        return 1
    return 0


def _operate(options):
    if options.action == "render-vm":
        sys.stdout.buffer.write(
            tls.render_vm(
                options.public_origin,
                options.origin_name,
                options.origin_address,
                options.origin_port,
            )
        )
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
                serials=options.client_serial,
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
