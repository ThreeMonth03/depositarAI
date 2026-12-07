"""Read-only admission to an existing private conversation backend.

Inspect bounded Docker metadata and probe native peers through their local
namespaces. Keep credentials and daemon output out of operator diagnostics.
"""

import hashlib
from ipaddress import ip_network
import json
import os
import re
import subprocess
from pathlib import Path

from search.operations.config import native_gateway_network
from search.secrets import read_secret
from search.serialization import strict_json
from search.transport.version import CONVERSATION_CONTRACT_VERSION
from search.operations.deployment import composition, tls
from search.operations.deployment.images import build as image_build
from search.operations.deployment.public_entry import profile as entry_profile
from search.operations.deployment.public_entry.antibot import INGRESS
from search.web.origin import (
    NATIVE_PUBLIC_CHECK,
    NATIVE_PUBLIC_HEADER,
    NATIVE_PUBLIC_PREFIX,
    NATIVE_PUBLIC_VERSION,
    validate_origin,
)


MAX_PEERS = 32
MAX_OUTPUT_BYTES = 256 * 1024
COMMAND_TIMEOUT = 15
IDENTIFIER = re.compile(r"[0-9a-f]{64}\Z")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}\Z")
PROJECT = re.compile(r"depositar-ai-release-[0-9a-f]{12}-[0-9a-f]{12}\Z")
ERROR_CODES = frozenset(
    "public_entry_backend_" + code
    for code in (
        "plan_invalid",
        "inspection_failed",
        "output_limit",
        "network_invalid",
        "ambiguous",
        "unhealthy",
        "image_changed",
        "contract_changed",
        "ports_exposed",
        "key_changed",
        "legacy_entry_running",
        "ingress_subnet_conflict",
    )
)
NETWORK_FORMAT = (
    '{"Id":{{json .Id}},"Name":{{json .Name}},"Driver":{{json .Driver}},'
    '"Scope":{{json .Scope}},"Internal":{{json .Internal}},'
    '"Labels":{{json .Labels}},"Containers":{{json .Containers}}}'
)
CONTAINER_FORMAT = (
    '{"Id":{{json .Id}},"Image":{{json .Image}},"Labels":{{json '
    '.Config.Labels}},"State":{"Running":{{json .State.Running}},'
    '"Paused":{{json .State.Paused}},"Restarting":{{json '
    '.State.Restarting}},"Dead":{{json .State.Dead}},"Health":'
    '{{if .State.Health}}{"Status":{{json '
    '.State.Health.Status}}}{{else}}null{{end}}},"Mounts":{{json '
    '.Mounts}},"Networks":{{json .NetworkSettings.Networks}},'
    '"Ports":{{json .NetworkSettings.Ports}},"PortBindings":'
    "{{json .HostConfig.PortBindings}}}"
)
INGRESS_NETWORK_FORMAT = (
    '{"name":{{json .Name}},"driver":{{json .Driver}},'
    '"scope":{{json .Scope}},"internal":{{json .Internal}},'
    '"project":{{json (index .Labels "com.docker.compose.project")}},'
    '"role":{{json (index .Labels "com.docker.compose.network")}},'
    '"ipam":{{json .IPAM.Config}}}'
)


class PublicEntryPreflightError(ValueError):
    """Fixed diagnostics only; no secrets, paths, or daemon output."""


def _require(condition, code):
    if not condition:
        raise PublicEntryPreflightError("public_entry_backend_" + code)


def _output(runner, argv, *, input_bytes=None):
    return _capture(runner, argv, input_bytes=input_bytes)[0]


def _capture(runner, argv, *, timeout=COMMAND_TIMEOUT, input_bytes=None):
    try:
        if runner is subprocess.run:
            # Reuse the existing live pipe cap instead of adding another
            # process
            # capture implementation. It also terminates timed-out child
            # groups.
            result = image_build._run(
                argv,
                timeout=timeout,
                environment=dict(os.environ),
                input_bytes=input_bytes,
            )
        else:
            result = runner(
                argv,
                **(
                    {"stdin": subprocess.DEVNULL}
                    if input_bytes is None
                    else {"input": input_bytes}
                ),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
            )
        stdout, stderr = result.stdout, result.stderr
        _require(
            type(stdout) is bytes and type(stderr) is bytes,
            "inspection_failed",
        )
        _require(len(stdout) + len(stderr) <= MAX_OUTPUT_BYTES, "output_limit")
        _require(
            type(result.returncode) is int and result.returncode == 0,
            "inspection_failed",
        )
        return stdout, stderr
    except PublicEntryPreflightError:
        raise
    except (OSError, subprocess.SubprocessError, image_build.ImageBuildError):
        raise PublicEntryPreflightError(
            "public_entry_backend_inspection_failed"
        ) from None


def _objects(raw):
    try:
        rows = [strict_json(line) for line in raw.splitlines() if line.strip()]
        _require(all(type(row) is dict for row in rows), "inspection_failed")
        return rows
    except (ValueError, UnicodeError, RecursionError):
        raise PublicEntryPreflightError(
            "public_entry_backend_inspection_failed"
        ) from None


def _docker_networks(runner):
    ids = (
        _output(runner, ["docker", "network", "ls", "--quiet", "--no-trunc"])
        .decode("ascii")
        .splitlines()
    )
    _require(
        all(IDENTIFIER.fullmatch(item) for item in ids), "inspection_failed"
    )
    if not ids:
        return []
    rows = _objects(
        _output(
            runner,
            [
                "docker",
                "network",
                "inspect",
                "--format",
                INGRESS_NETWORK_FORMAT,
                *ids,
            ],
        )
    )
    _require(len(rows) == len(ids), "inspection_failed")
    return rows


def verify_ingress_subnet(profile, *, runner):
    """Refuse a conflicting bridge before stopping any entry services."""
    if INGRESS not in profile.get("networks", {}):
        return
    project = profile["name"]
    name = f"{project}_{INGRESS}"
    expected = ip_network(
        profile["networks"][INGRESS]["ipam"]["config"][0]["subnet"]
    )
    try:
        for row in _docker_networks(runner):
            subnets = [
                ip_network(item["Subnet"])
                for item in row["ipam"] or []
                if item.get("Subnet")
            ]
            if row["name"] == name:
                _require(
                    row["driver"] == "bridge"
                    and row["scope"] == "local"
                    and row["internal"] is False
                    and row["project"] == project
                    and row["role"] == INGRESS
                    and subnets == [expected],
                    "ingress_subnet_conflict",
                )
            else:
                _require(
                    not any(expected.overlaps(subnet) for subnet in subnets),
                    "ingress_subnet_conflict",
                )
    except PublicEntryPreflightError:
        raise
    except (KeyError, TypeError, AttributeError, ValueError):
        raise PublicEntryPreflightError(
            "public_entry_backend_inspection_failed"
        ) from None


def _plan(profile, release):
    try:
        project = release["name"]
        network = release["networks"]["website"]["name"]
        external = profile["networks"]["existing-release"]
        image = release["services"]["conversation-api"]["image"]
        mounts = [
            mount
            for mount in profile["services"]["public-web"]["volumes"]
            if mount.get("target") == "/run/secrets/api_key"
        ]
        _require(
            type(project) is str
            and PROJECT.fullmatch(project)
            and network == project + "_website"
            and external.get("external") is True
            and external.get("name") == network
            and type(image) is str
            and IMAGE.fullmatch(image)
            and len(mounts) == 1
            and mounts[0].get("type") == "bind"
            and mounts[0].get("read_only") is True
            and type(mounts[0].get("source")) is str
            and mounts[0]["source"].startswith("/"),
            "plan_invalid",
        )
        return project, network, image, mounts[0]["source"]
    except (KeyError, TypeError, AttributeError):
        raise PublicEntryPreflightError(
            "public_entry_backend_plan_invalid"
        ) from None


def _verify_private_backend(profile, release, runner):
    project, network_name, expected_image, key_source = _plan(profile, release)
    networks = _objects(
        _output(
            runner,
            [
                "docker",
                "network",
                "inspect",
                "--format",
                NETWORK_FORMAT,
                network_name,
            ],
        )
    )
    _require(len(networks) == 1, "network_invalid")
    network = networks[0]
    labels = network.get("Labels") or {}
    members = network.get("Containers")
    _require(
        network.get("Name") == network_name
        and network.get("Driver") == "bridge"
        and network.get("Scope") == "local"
        and network.get("Internal") is True
        and type(network.get("Id")) is str
        and IDENTIFIER.fullmatch(network["Id"])
        and type(labels) is dict
        and labels.get("com.docker.compose.project") == project
        and labels.get("com.docker.compose.network") == "website"
        and type(members) is dict
        and 1 <= len(members) <= MAX_PEERS
        and all(
            type(identifier) is str and IDENTIFIER.fullmatch(identifier)
            for identifier in members
        ),
        "network_invalid",
    )
    rows = _objects(
        _output(
            runner,
            [
                "docker",
                "inspect",
                "--format",
                CONTAINER_FORMAT,
                *sorted(members),
            ],
        )
    )
    _require(
        len(rows) == len(members)
        and {row.get("Id") for row in rows} == set(members),
        "inspection_failed",
    )
    candidates, alias_owners = [], []
    for row in rows:
        labels = row.get("Labels") or {}
        attached = (row.get("Networks") or {}).get(network_name) or {}
        aliases = attached.get("Aliases") or []
        if type(aliases) is list and "conversation-api" in aliases:
            alias_owners.append(row["Id"])
        if type(labels) is dict and (
            labels.get("com.docker.compose.project") == project
            and labels.get("com.docker.compose.service") == "conversation-api"
        ):
            candidates.append(row)
    _require(len(candidates) == 1, "ambiguous")
    api = candidates[0]
    _require(alias_owners == [api["Id"]], "ambiguous")
    attached = api["Networks"][network_name]
    _require(attached.get("NetworkID") == network["Id"], "network_invalid")
    state = api.get("State") or {}
    _require(
        type(state) is dict
        and state.get("Running") is True
        and state.get("Paused") is False
        and state.get("Restarting") is False
        and state.get("Dead") is False
        and (state.get("Health") or {}).get("Status") == "healthy",
        "unhealthy",
    )
    _require(api.get("Image") == expected_image, "image_changed")
    _require(
        api["Labels"].get("io.depositar.ai.conversation.version")
        == str(CONVERSATION_CONTRACT_VERSION),
        "contract_changed",
    )
    ports = api.get("Ports")
    _require(
        api.get("PortBindings") in (None, {})
        and (
            ports is None
            or type(ports) is dict
            and all(value in (None, []) for value in ports.values())
        ),
        "ports_exposed",
    )
    key_mounts = [
        mount
        for mount in api.get("Mounts", [])
        if type(mount) is dict
        and mount.get("Destination") == "/run/secrets/api_key"
    ]
    _require(
        len(key_mounts) == 1
        and key_mounts[0].get("Type") == "bind"
        and key_mounts[0].get("Source") == key_source
        and key_mounts[0].get("RW") is False,
        "key_changed",
    )


def verify_private_backend(profile, release, *, runner=subprocess.run):
    """Reject a missing, ambiguous or incompatible backend before CPU
    startup.
    """
    try:
        return _verify_private_backend(profile, release, runner)
    except PublicEntryPreflightError:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
        raise PublicEntryPreflightError(
            "public_entry_backend_inspection_failed"
        ) from None


def verify_bound_backend(profile, *, runner=subprocess.run):
    """Verify the backend identity sealed in a prepared or versioned
    profile.
    """
    try:
        if "native_gateway" in profile["x-depositar-plan"]:
            return _verify_native_gateway(profile, runner)
        plan = profile["x-depositar-plan"]["private_backend"]
        _require(
            type(plan) is dict
            and set(plan)
            == {
                "schema_version",
                "release_project",
                "network_name",
                "api_image",
            }
            and type(plan["schema_version"]) is int
            and plan["schema_version"] == 1,
            "plan_invalid",
        )
        release = {
            "name": plan["release_project"],
            "networks": {"website": {"name": plan["network_name"]}},
            "services": {"conversation-api": {"image": plan["api_image"]}},
        }
    except (KeyError, TypeError, AttributeError):
        raise PublicEntryPreflightError(
            "public_entry_backend_plan_invalid"
        ) from None
    return verify_private_backend(profile, release, runner=runner)


def _running_services(call, role, *, project=None):
    ids = (
        call(
            [
                "ps",
                "--quiet",
                "--no-trunc",
                "--filter",
                f"label=com.docker.compose.service={role}",
                *(
                    ["--filter", f"label=com.docker.compose.project={project}"]
                    if project is not None
                    else []
                ),
            ]
        )
        .decode("ascii")
        .splitlines()
    )
    _require(
        len(ids) <= MAX_PEERS
        and all(IDENTIFIER.fullmatch(cid) for cid in ids),
        "inspection_failed",
    )
    if not ids:
        return []
    rows = _objects(call(["inspect", "--format", CONTAINER_FORMAT, *ids]))
    _require(
        len(rows) == len(ids) and {row.get("Id") for row in rows} == set(ids),
        "inspection_failed",
    )
    return [row for row in rows if row.get("State", {}).get("Running") is True]


def refuse_legacy_entry(runner):
    """Require retirement of the fixed same-host BFF before admission."""
    rows = _running_services(
        lambda argv: _output(runner, ["docker", *argv]), "public-web"
    )
    _require(
        not any(
            PROJECT.fullmatch(name.removesuffix("_website"))
            for row in rows
            for name in (row.get("Networks") or {})
            if name.endswith("_website")
        ),
        "legacy_entry_running",
    )


def _bind_sources(container, destination):
    return [
        mount.get("Source")
        for mount in container.get("Mounts") or ()
        if mount.get("Destination") == destination
        and mount.get("Type") == "bind"
        and mount.get("RW") is False
    ]


def compatible_running_entry(call, native_public):
    """Return the compatible APISIX peer's ID, if it is running."""
    rows = _running_services(
        call, "public-entry", project=entry_profile.PROJECT
    )
    _require(len(rows) <= 1, "contract_changed")
    if not rows:
        return None
    row = rows[0]
    labels = row.get("Labels") or {}
    version = labels.get(composition.NATIVE_PUBLIC_LABEL)
    attachments = row.get("Networks") or {}
    ingress = attachments.get(composition.GATEWAY_INGRESS)
    if native_public is None and version is None and ingress is None:
        # A standalone entry has its own website.
        return None
    _require(native_public is not None, "contract_changed")
    subnet = native_gateway_network(native_public["subnet"])
    _require(
        version == composition.NATIVE_ENTRY_VERSION
        and native_public["version"] == NATIVE_PUBLIC_VERSION
        and labels.get(composition.NATIVE_PUBLIC_ORIGIN_LABEL)
        == native_public["origin"]
        and labels.get("com.docker.compose.project") == entry_profile.PROJECT
        and labels.get("com.docker.compose.service") == "public-entry"
        and ingress is not None
        and ingress.get("IPAddress") == str(subnet[3])
        and _bind_sources(row, "/run/secrets/edge-key")
        == [native_public["edge_secret_file"]]
        and _bind_sources(row, tls.MOUNT_ROOT + "/public-entry.pem")
        == [native_public["tls_directory"] + "/public-entry.pem"],
        "contract_changed",
    )
    return row["Id"]


def _read_key(native_public):
    try:
        return read_secret(Path(native_public["edge_secret_file"]))
    except (OSError, ValueError):
        raise PublicEntryPreflightError(
            "public_entry_backend_key_changed"
        ) from None


def verify_entry_generation(call, entry, key):
    """Compare a running APISIX worker's loaded key with the requested key."""
    response = call(
        [
            "exec",
            entry,
            "/bin/bash",
            "-c",
            entry_profile.APISIX_GENERATION_REQUEST,
        ]
    )
    status, _, body = response.partition(b"\r\n\r\n")
    _require(
        status.startswith((b"HTTP/1.0 200 ", b"HTTP/1.1 200 "))
        and body
        == hashlib.sha256(key.encode("ascii")).hexdigest().encode() + b"\n",
        "key_changed",
    )


TARGET_BFF_PROBE = """
from http.client import HTTPConnection
import json
import sys
authority, key, path, header = json.load(sys.stdin)
connection = HTTPConnection("127.0.0.1", 8000, timeout=5)
connection.request(
    "GET", path, headers={"Host": authority, "X-Depositar-Edge-Key": key}
)
reply = connection.getresponse()
if reply.status == 200:
    print(reply.getheader(header, ""))
"""


def verify_native_generations(call, native_public, entry, target):
    """Check both live processes against one read of the operator key."""
    key = _read_key(native_public)
    if entry is not None:
        verify_entry_generation(call, entry, key)
    authority = validate_origin(native_public["origin"], access_mode="public")
    request = json.dumps(
        [
            authority.netloc,
            key,
            NATIVE_PUBLIC_PREFIX + "/auth",
            NATIVE_PUBLIC_HEADER,
        ]
    ).encode("ascii")
    response = call(
        ["exec", "-i", target, "python", "-I", "-S", "-c", TARGET_BFF_PROBE],
        input_bytes=request,
    )
    _require(
        response == (NATIVE_PUBLIC_VERSION + "\n").encode(), "key_changed"
    )


def _verify_native_gateway(profile, runner):
    plan = profile["x-depositar-plan"]
    native = plan["native_gateway"]
    subnet = native_gateway_network(native["subnet"])
    _require(native["version"] == NATIVE_PUBLIC_VERSION, "contract_changed")
    _require(
        plan["upstream"] == f"{subnet[2]}:{composition.NATIVE_PUBLIC_TARGET}",
        "plan_invalid",
    )
    keys = [
        mount["source"]
        for mount in profile["services"]["public-entry"]["volumes"]
        if mount["target"] == "/run/secrets/edge-key"
        and mount["read_only"] is True
    ]
    _require(len(keys) == 1 and Path(keys[0]).is_absolute(), "plan_invalid")
    native = {
        **native,
        "origin": plan["public_origin"],
        "edge_secret_file": keys[0],
    }

    def call(argv, **kwargs):
        return _output(runner, ["docker", *argv], **kwargs)

    gateway = _verify_gateway_listener(subnet, call)
    probe_native_gateway(call, gateway, native)


def _verify_gateway_listener(subnet, call):
    rows = _objects(
        call(
            [
                "inspect",
                "--format",
                CONTAINER_FORMAT,
                composition.GATEWAY_PROJECT + "-web-nginx-1",
            ]
        )
    )
    _require(len(rows) == 1, "contract_changed")
    gateway = rows[0]
    expected = {
        f"{port['target']}/tcp": [
            {"HostIp": port["host_ip"], "HostPort": port["published"]}
        ]
        for port in composition.gateway_ports()
    }
    ingress = (gateway.get("Networks") or {}).get(composition.GATEWAY_INGRESS)
    _require(
        IDENTIFIER.fullmatch(gateway.get("Id", ""))
        and gateway.get("State", {}).get("Running") is True
        and gateway.get("PortBindings") == expected
        and (gateway.get("Labels") or {}).get(composition.NATIVE_PUBLIC_LABEL)
        == composition.NATIVE_GATEWAY_VERSION
        and ingress is not None
        and ingress.get("IPAddress") == str(subnet[2]),
        "contract_changed",
    )
    return gateway["Id"]


def probe_native_gateway(call, gateway, native_public):
    """Check the native BFF and key through the gateway's private namespace."""
    authority = validate_origin(native_public["origin"], access_mode="public")
    key = _read_key(native_public)
    address = f"http://127.0.0.1:{composition.NATIVE_PUBLIC_TARGET}"
    host_header = json.dumps("Host: " + authority.netloc)
    request = (
        f'url = "{address}{NATIVE_PUBLIC_CHECK}"\n'
        f"header = {host_header}\n"
        f'header = "X-Depositar-Edge-Key: {key}"\n'
    ).encode("ascii")
    response = call(
        [
            "exec",
            "-i",
            gateway,
            "curl",
            "--disable",
            "--silent",
            "--noproxy",
            "*",
            "--max-time",
            "5",
            "--dump-header",
            "-",
            "--output",
            "/dev/null",
            "--config",
            "-",
        ],
        input_bytes=request,
    )
    status, *headers = response.split(b"\r\n\r\n", 1)[0].split(b"\r\n")
    expected = f"{NATIVE_PUBLIC_HEADER}: {NATIVE_PUBLIC_VERSION}".lower()
    _require(
        status.startswith(b"HTTP/1.1 200 ")
        and expected.encode("ascii") in [header.lower() for header in headers],
        "contract_changed",
    )
