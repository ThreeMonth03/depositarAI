"""Render three private planes, without reading files or touching Docker.

This is not an installer or a runtime proof. Built-image source tags are only
plans: the host must build committed bytes, pin immutable image IDs, provision
query identities, verify actual GPU ownership, and seal catalog client leases.
The release has no ports and never starts another copy of the GPU services.
The separate singleton gateway owns the private and optional public ports.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

from search import eligibility
from search.operations import model_mount
from search.transport.concurrency import CONCURRENCY_FIELD
from search.operations.config import (
    GPU_UUID,
    GPUConfig,
    ProductConfig,
    _validate_model_volume,
    native_gateway_network,
)
from search.operations.deployment import session_store, tls
from search.operations.shared import native_traces
from search.operations.shared.network_pool import INFERENCE_BRIDGE_ROLES
from search.web import site_notice
from search.web.origin import NATIVE_PUBLIC_VERSION, validate_origin


OLLAMA_IMAGE = (
    "ollama/ollama:0.40.22@sha256:"
    "d7edb5650ebf7affccf385e66c64dd65c73bb4d49b8d56f9d1250f5873ffcc06"
)
# Ollama creates its v2 manifest directory alongside the legacy model files.
# Give that directory temporary storage and retain the read-only model mount.
OLLAMA_SERVE = (
    "mkdir -p /tmp/ollama-models && "
    "ln -snf /models/blobs /models/manifests /tmp/ollama-models && "
    "exec ollama serve"
)
LOOPBACK_PORT = 18083
GATEWAY_PROJECT = "depositar-ai-gateway"
GATEWAY_INGRESS = GATEWAY_PROJECT + "_ingress"
NATIVE_PUBLIC_LABEL = "io.depositar.ai.native-public.version"
NATIVE_PUBLIC_ORIGIN_LABEL = "io.depositar.ai.native-public.origin"
NATIVE_GATEWAY_VERSION = "3"
NATIVE_ENTRY_VERSION = "2"
NATIVE_PUBLIC_TARGET = 8081
PRIVATE_LISTENER_ALIAS = "depositar-private-listener"
REVISION = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
PLAN_FIELDS = frozenset(
    {
        "schema_version",
        "project",
        "work_root",
        "data_root",
        "tooling_root",
        "compose_file",
        "bundle_path",
        "manifest_sha256",
        "revision",
        "document_count",
        "status",
        "source_sha256",
        "compose_sha256",
        "security_material_sha256",
    }
)


@dataclass(frozen=True)
class QueryBindingPaths:
    """Closed input paths; their contents are never read by the renderer."""

    api_key: Path
    index_password: Path
    binding: Path
    root_ca: Path
    # A directory, so a replaced list reaches the running API.
    eligibility: Path

    @classmethod
    def for_catalog(cls, config, plan):
        """Construct canonical paths; render_composition validates the plan."""
        query_root = Path(plan["work_root"]) / "query-access"
        return cls(
            config.state_root / "secrets/api_key",
            query_root / "index-query-password",
            query_root / "binding.json",
            Path(plan["data_root"]) / "opensearch/config/root-ca.pem",
            config.state_root / eligibility.DIRECTORY,
        )


def _path(value):
    if (
        not isinstance(value, Path)
        or not value.is_absolute()
        or value == Path("/")
        or ".." in value.parts
        or any(character in str(value) for character in "\x00\r\n,")
    ):
        raise ValueError("composition_path_invalid")
    return value


def _configuration(config):
    if (
        not isinstance(config, ProductConfig)
        or type(config.schema_version) is not int
        or config.schema_version != 2
        or type(config.catalog_storage) is not str
        or config.catalog_storage != "docker-volume"
    ):
        raise ValueError("composition_config_invalid")
    if config.model_volume is not None:
        _validate_model_volume(config.model_volume, config.model_digests)
    roots = (config.state_root, *config.model_roots().values())
    for index, root in enumerate(roots):
        _path(root)
        if any(
            root == other or root in other.parents or other in root.parents
            for other in roots[:index]
        ):
            raise ValueError("composition_roots_overlap")
    if config.trace_directory is not None:
        public = config.native_public_entry
        public_paths = (
            (public.config_file, public.edge_secret_file, public.tls_directory)
            if public is not None
            else ()
        )
        native_traces.require_separate(
            _path(config.trace_directory),
            (*roots, *config.trace_protected_inputs, *public_paths),
        )
    if (
        not isinstance(config.gpus, GPUConfig)
        or not isinstance(config.gpus.planner, tuple)
        or len(config.gpus.planner) != 2
    ):
        raise ValueError("composition_gpu_allocation_invalid")
    identifiers = config.gpus.all_uuids()
    if (
        any(
            type(identifier) is not str
            or GPU_UUID.fullmatch(identifier) is None
            for identifier in identifiers
        )
        or len({identifier.lower() for identifier in identifiers}) != 4
    ):
        raise ValueError("composition_gpu_allocation_invalid")


def _catalog(config, plan, source_revision):
    if (
        type(source_revision) is not str
        or REVISION.fullmatch(source_revision) is None
        or type(plan) is not dict
        or set(plan) != PLAN_FIELDS
        or type(plan["schema_version"]) is not int
        or plan["schema_version"] != 1
        or plan["status"] != "prepared"
        or type(plan["revision"]) is not str
        or REVISION.fullmatch(plan["revision"]) is None
        or type(plan["document_count"]) is not int
        or not 1 <= plan["document_count"] <= 10000
    ):
        raise ValueError("composition_catalog_identity_invalid")
    for name in (
        "manifest_sha256",
        "compose_sha256",
        "security_material_sha256",
    ):
        if type(plan[name]) is not str or DIGEST.fullmatch(plan[name]) is None:
            raise ValueError("composition_catalog_digest_invalid")
    source_hashes = plan["source_sha256"]
    if (
        type(source_hashes) is not dict
        or not source_hashes
        or any(
            type(name) is not str
            or not name
            or Path(name).is_absolute()
            or ".." in Path(name).parts
            or any(character in name for character in "\x00\r\n,")
            or type(digest) is not str
            or DIGEST.fullmatch(digest) is None
            for name, digest in source_hashes.items()
        )
    ):
        raise ValueError("composition_catalog_source_invalid")
    paths = {}
    for name in (
        "work_root",
        "data_root",
        "tooling_root",
        "compose_file",
        "bundle_path",
    ):
        if type(plan[name]) is not str:
            raise ValueError("composition_catalog_path_invalid")
        paths[name] = _path(Path(plan[name]))
        if str(paths[name]) != plan[name]:
            raise ValueError("composition_catalog_path_invalid")
    bundle_name = paths["bundle_path"].name
    if (
        not bundle_name.startswith("sha256-")
        or DIGEST.fullmatch(bundle_name[7:]) is None
    ):
        raise ValueError("composition_catalog_bundle_invalid")
    bundle_id = bundle_name[7:]
    work_name = bundle_id[:12] + "-" + plan["revision"][:12]
    work_root = config.state_root / "catalogs" / work_name
    if (
        plan["project"] != "depositar-ai-catalog-" + work_name
        or paths["work_root"] != work_root
        or paths["data_root"] != work_root / "data"
        or paths["tooling_root"] != work_root / "tooling"
        or paths["compose_file"] != work_root / "compose.json"
        or paths["bundle_path"]
        != config.state_root / "cache/bundles" / ("sha256-" + bundle_id)
    ):
        raise ValueError("composition_catalog_path_binding_invalid")
    return bundle_id


LIVE_INFERENCE_CPU_SHARES = 8192


def _runtime(uid, gid, *, cpus, memory, pids, gpu=False):
    return {
        "init": True,
        "restart": "unless-stopped",
        "runtime": "nvidia" if gpu else "runc",
        "user": f"{uid}:{gid}",
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "cpus": cpus,
        "mem_limit": memory,
        "memswap_limit": memory,
        "pids_limit": pids,
        "logging": {
            "driver": "json-file",
            "options": {"max-size": "5m", "max-file": "3"},
        },
        "tmpfs": ["/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777"],
    }


def _mount(source, target):
    return {
        "type": "bind",
        "source": str(source),
        "target": str(target),
        "read_only": True,
        "bind": {"create_host_path": False},
    }


def notice_mount(state_root):
    return _mount(state_root / site_notice.DIRECTORY, str(site_notice.MOUNT))


def _model_mount(config, role, target):
    if config.model_volume is not None:
        return model_mount.compose_mount(config.model_volume, role, target)
    return _mount(config.model_roots()[role], target)


def _model_volumes(config):
    return (
        {"volumes": model_mount.compose_volumes(config.model_volume)}
        if config.model_volume is not None
        else {}
    )


def _gpu_request(identifiers):
    return {
        "resources": {
            "reservations": {
                "devices": [
                    {
                        "driver": "nvidia",
                        "device_ids": list(identifiers),
                        "capabilities": ["gpu"],
                    }
                ]
            }
        }
    }


def _health(command, *, start_period="0s", start_interval=None):
    health = {
        "test": command,
        "interval": "20s",
        "timeout": "5s",
        "retries": 5,
        "start_period": start_period,
    }
    if start_interval is not None:
        health["start_interval"] = start_interval
    return health


def gateway_health():
    """Report a started gateway healthy within about a second.

    Docker probes every ``start_interval`` during the start period, so a
    gateway switch does not wait for the first 20 s interval.
    """
    return _health(
        [
            "CMD",
            "wget",
            "-q",
            "-O",
            "/dev/null",
            "http://127.0.0.1:8080/healthz",
        ],
        start_period="30s",
        start_interval="1s",
    )


def _http_health(port):
    return _health(
        [
            "CMD",
            "python",
            "-c",
            "import urllib.request; urllib.request.urlopen("
            f"'http://127.0.0.1:{port}/healthz', timeout=2).close()",
        ]
    )


def _plan(source_revision, **fields):
    return {
        "schema_version": 1,
        "status": "plan_only",
        "revision": source_revision,
        "runtime_verified": False,
        **fields,
    }


def _inference(config, source_revision, uid, gid, *, inference_source_sha256):
    from search.model_policy import (
        PLANNER_MODEL,
        PLANNER_MODEL_DIGEST,
        SCOPE_MODEL,
        SCOPE_MODEL_DIGEST,
    )
    from search.reranker.contract import MODEL_ID, MODEL_REVISION
    from search.reranker.model import MODEL_HASHES

    if (
        type(inference_source_sha256) is not str
        or DIGEST.fullmatch(inference_source_sha256) is None
    ):
        raise ValueError("composition_inference_source_invalid")
    services = {}
    for name, identifiers in (
        ("scope-model", (config.gpus.scope,)),
        ("answer-model", config.gpus.planner),
    ):
        services[name] = {
            **_runtime(
                uid, gid, cpus=8, memory=16 * 1024**3, pids=512, gpu=True
            ),
            "cpu_shares": LIVE_INFERENCE_CPU_SHARES,
            "image": OLLAMA_IMAGE,
            "entrypoint": ["/bin/sh", "-ec"],
            "command": [OLLAMA_SERVE],
            "networks": ["inference"],
            "environment": {
                "HOME": "/tmp/ollama-home",
                "OLLAMA_HOST": "0.0.0.0:11434",
                "OLLAMA_MODELS": "/tmp/ollama-models",
                "OLLAMA_NO_CLOUD": "1",
                "OLLAMA_NUM_PARALLEL": str(
                    config.ai_concurrency.ollama_parallel(name)
                ),
                "OLLAMA_MAX_LOADED_MODELS": "1",
                "OLLAMA_MAX_QUEUE": "1",
                "OLLAMA_KEEP_ALIVE": "-1",
                "OLLAMA_NOPRUNE": "1",
                "NVIDIA_VISIBLE_DEVICES": ",".join(identifiers),
                "NVIDIA_DRIVER_CAPABILITIES": "compute,utility",
            },
            "volumes": [_model_mount(config, "api", "/models")],
            "deploy": _gpu_request(identifiers),
            "healthcheck": _health(["CMD", "ollama", "list"]),
        }
    services["reranker"] = {
        **_runtime(uid, gid, cpus=8, memory=20 * 1024**3, pids=256, gpu=True),
        "cpu_shares": LIVE_INFERENCE_CPU_SHARES,
        "image": "depositar-search-reranker:" + source_revision,
        "networks": ["ranking"],
        "environment": {
            "NVIDIA_VISIBLE_DEVICES": config.gpus.reranker,
            "NVIDIA_DRIVER_CAPABILITIES": "compute,utility",
        },
        "volumes": [_model_mount(config, "reranker", "/model")],
        "deploy": _gpu_request((config.gpus.reranker,)),
        "healthcheck": _health(
            [
                "CMD",
                "/opt/conda/bin/python",
                "-c",
                "import urllib.request; urllib.request.urlopen("
                "'http://127.0.0.1:8001/healthz', timeout=2).close()",
            ],
            start_period="60s",
        ),
    }
    # Torch/Python must execute their existing local temporary helper
    # libraries.
    services["reranker"]["tmpfs"] = [
        f"/tmp:rw,nosuid,nodev,size=512m,uid={uid},gid={gid},mode=0700"
    ]
    models = {
        "scope": {"model": SCOPE_MODEL, "manifest_sha256": SCOPE_MODEL_DIGEST},
        "planner": {
            "model": PLANNER_MODEL,
            "manifest_sha256": PLANNER_MODEL_DIGEST,
        },
        "reranker": {
            "model": MODEL_ID,
            "revision": MODEL_REVISION,
            "files": dict(MODEL_HASHES),
        },
    }
    # The reranker source map includes its recipe, bases, dependency lock and
    # every copied module. Bind the actual runtime recipe too: unrelated UI or
    # catalog commits share this plane, while model/config/runtime changes do
    # not. A source tag is only a plan; operators replace it with a sealed ID.
    recipe_services = {
        name: {
            **service,
            **(
                {"image": "source-sha256:" + inference_source_sha256}
                if name == "reranker"
                else {}
            ),
        }
        for name, service in services.items()
    }
    network_policy = {
        name: {"internal": True, "attachable": False}
        for name in INFERENCE_BRIDGE_ROLES
    }
    identity = {
        "schema_version": 2,
        "inference_source_sha256": inference_source_sha256,
        "services": recipe_services,
        "models": models,
        "networks": network_policy,
    }
    digest = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    project = "depositar-ai-inference-" + digest[:12]
    return {
        "name": project,
        "services": services,
        **_model_volumes(config),
        "networks": {
            name: {
                "name": project + "_" + name,
                **policy,
            }
            for name, policy in network_policy.items()
        },
        "x-depositar-plan": {
            "schema_version": 2,
            "status": "plan_only",
            "runtime_verified": False,
            "inference_source_sha256": inference_source_sha256,
            "recipe_sha256": digest,
            "ownership_verified": False,
            "model_warmup_required": True,
            "immutable_built_images_required": True,
            "models": models,
        },
    }


def _route_text(alias, *, native_public=None):
    # The caller cannot supply an origin, URL, arbitrary server or route text.
    public = ""
    private = "    include /etc/nginx/website.conf;"
    if native_public is not None:
        network = native_gateway_network(native_public["subnet"])
        serial = native_public["apisix_serial"]
        if not re.fullmatch(r"[0-9A-F]{2,40}", serial):
            raise ValueError("native_public_contract_changed")
        mount = tls.MOUNT_ROOT
        public = f"""    server {{
        listen {network[2]}:{NATIVE_PUBLIC_TARGET} ssl;
        ssl_protocols TLSv1.2 TLSv1.3;
        ssl_certificate {mount}/native-gateway.pem;
        ssl_certificate_key {mount}/native-gateway.key;
        ssl_client_certificate {mount}/ca.pem;
        ssl_verify_client on;
        if ($ssl_client_serial != {serial}) {{ return 403; }}
        include /etc/nginx/public-website.conf;
    }}
    server {{
        listen 127.0.0.1:{NATIVE_PUBLIC_TARGET};
        location = /_depositar_check {{
            proxy_pass http://website/_depositar_public/v1/auth;
            proxy_set_header Host $http_host;
        }}
        location / {{ return 404; }}
    }}
"""
        private = f"""    server {{
        listen 127.0.0.1:8080;
        listen {PRIVATE_LISTENER_ALIAS}:8080;
        include /etc/nginx/website-private.conf;
    }}"""
    return f"""worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr crit;
events {{ worker_connections 128; }}
http {{
    include /etc/nginx/http.conf;
    upstream website {{
        zone website 64k;
        server {alias}:8000 resolve;
        keepalive 4;
    }}
{private}
{public}}}
"""


def native_public_web(profile, environment, volumes):
    if profile is None:
        return
    if (
        type(profile) is not dict
        or set(profile)
        != {
            "version",
            "subnet",
            "origin",
            "edge_secret_file",
            "tls_directory",
            "apisix_serial",
        }
        or profile["version"] != NATIVE_PUBLIC_VERSION
    ):
        raise ValueError("native_public_contract_changed")
    native_gateway_network(profile["subnet"])
    validate_origin(profile["origin"], access_mode="public")
    target = "/run/secrets/public_edge_key"
    environment.update(
        WEB_NATIVE_PUBLIC_ORIGIN=profile["origin"], WEB_EDGE_SECRET_FILE=target
    )
    volumes.append(_mount(_path(Path(profile["edge_secret_file"])), target))


def gateway_ports():
    return [
        {
            "target": 8080,
            "published": str(LOOPBACK_PORT),
            "host_ip": "127.0.0.1",
            "protocol": "tcp",
        }
    ]


def gateway_ingress(native_public):
    network = {
        "name": GATEWAY_INGRESS,
        "internal": False,
        "attachable": False,
    }
    if native_public is not None:
        network["internal"] = True
        subnet = native_gateway_network(native_public["subnet"])
        network["ipam"] = {
            "config": [
                {
                    "subnet": str(subnet),
                    "gateway": str(subnet[1]),
                    "ip_range": str(list(subnet.subnets(prefixlen_diff=1))[1]),
                }
            ]
        }
    return network


def gateway_attachments(native_public):
    if native_public is None:
        return ["route", "ingress"]
    network = native_gateway_network(native_public["subnet"])
    return {
        "route": {},
        "ingress": {"ipv4_address": str(network[2])},
        "private": {"aliases": [PRIVATE_LISTENER_ALIAS]},
    }


def gateway_networks(website, native_public):
    networks = {
        "route": {"external": True, "name": website},
        "ingress": gateway_ingress(native_public),
    }
    if native_public is not None:
        # This is the only network with a default route. Docker publishes
        # the host loopback port to this network's address.
        networks["private"] = {
            "name": GATEWAY_PROJECT + "_private",
            "internal": False,
            "attachable": False,
            "driver_opts": {"com.docker.network.bridge.enable_icc": "false"},
        }
    return networks


def owned_gateway_networks(gateway):
    return {
        network["name"]
        for network in gateway["networks"].values()
        if network.get("external") is not True
    }


def gateway_mounts(routes, native_public):
    mounts = [_mount(routes, "/etc/nginx/routes")]
    if native_public is not None:
        directory = _path(Path(native_public["tls_directory"]))
        mounts.extend(
            _mount(directory / name, f"{tls.MOUNT_ROOT}/{name}")
            for name in tls.generation_files("native-gateway")
        )
    return mounts


def _native_public_plan(config, web):
    entry = config.native_public_entry
    if entry is None:
        return None
    profile = {
        "version": NATIVE_PUBLIC_VERSION,
        "subnet": entry.subnet,
        "origin": entry.origin,
        "edge_secret_file": str(entry.edge_secret_file),
        "tls_directory": str(entry.tls_directory),
        "apisix_serial": tls.certificate_serial(
            entry.tls_directory / "public-entry.pem"
        ),
    }
    native_public_web(profile, web["environment"], web["volumes"])
    return profile


def _configure_native_trace(config, release):
    directory = str(config.trace_directory)
    web = release["services"]["web"]
    native_traces.configure(directory, web["environment"], web["volumes"])
    plan = release["x-depositar-plan"]
    plan[native_traces.FIELD] = directory
    if config.trace_protected_inputs:
        plan[native_traces.INPUTS] = [
            str(path) for path in config.trace_protected_inputs
        ]


def release_project_name(bundle_id, source_revision):
    return (
        "depositar-ai-release-" + bundle_id[:12] + "-" + source_revision[:12]
    )


def render_composition(
    config,
    catalog_plan,
    query_paths,
    source_revision,
    *,
    uid,
    gid,
    inference_source_sha256,
    shared_sessions=True,
):
    """Return catalog reference, shared inference, CPU release and gateway
    plans.

    Only validated, private paths enter mounts. Provisioning/readiness/source
    proofs, including compatibility of an older catalog, are caller
    responsibilities, not inferred from this rendering. The
    gateway route text must be safely published before starting the singleton.
    A candidate release can be started alone; it neither publishes 18083 nor
    allocates GPUs. Catalog network access still requires a sealed client
    lease. An isolated shared-backend candidate uses local sessions until
    the native product release workflow owns the website.
    """
    if any(
        type(value) is not int or not 1 <= value <= 2**31 - 1
        for value in (uid, gid)
    ):
        raise ValueError("composition_operator_invalid")
    _configuration(config)
    bundle_id = _catalog(config, catalog_plan, source_revision)
    if not isinstance(query_paths, QueryBindingPaths) or query_paths != (
        QueryBindingPaths.for_catalog(config, catalog_plan)
    ):
        raise ValueError("composition_query_paths_invalid")
    for path in vars(query_paths).values():
        _path(path)
    from search.catalog import embedding

    embedding_manifest = embedding.configured_manifest(config)
    inference = _inference(
        config,
        source_revision,
        uid,
        gid,
        inference_source_sha256=inference_source_sha256,
    )
    project = release_project_name(bundle_id, source_revision)
    alias = project + "-web"
    bundle_target = "/catalog/sha256-" + bundle_id
    services = {
        "web": {
            **_runtime(uid, gid, cpus=1, memory=512 * 1024**2, pids=64),
            "image": "depositar-search-web:" + source_revision,
            "networks": {"website": {"aliases": [alias]}},
            "environment": {
                "WEB_ORIGIN": f"http://127.0.0.1:{LOOPBACK_PORT}",
                "WEB_UPSTREAM": "http://conversation-api:8000",
                "NVIDIA_VISIBLE_DEVICES": "void",
            },
            "volumes": [_mount(query_paths.api_key, "/run/secrets/api_key")],
            "healthcheck": _http_health(8000),
        },
        "conversation-api": {
            **_runtime(uid, gid, cpus=2, memory=2 * 1024**3, pids=96),
            "image": "depositar-search-conversation:" + source_revision,
            "networks": [
                "website",
                "existing-inference",
                "catalog",
                "ranking",
            ],
            "environment": {
                "SEARCH_API_MANIFEST_SHA256": catalog_plan["manifest_sha256"],
                "SEARCH_API_BUNDLE_PATH": bundle_target,
                "SEARCH_API_RERANK_ENABLED": "1",
                "SEARCH_API_RERANK_CANDIDATES": "20",
                "NVIDIA_VISIBLE_DEVICES": "void",
                **embedding.api_environment(embedding_manifest),
                **config.ai_concurrency.api_environment(),
            },
            "volumes": [
                _mount(catalog_plan["bundle_path"], bundle_target),
                _mount(query_paths.api_key, "/run/secrets/api_key"),
                _mount(
                    query_paths.index_password,
                    "/run/secrets/index_query_password",
                ),
                _mount(query_paths.binding, "/run/index/binding.json"),
                _mount(query_paths.root_ca, "/run/index/root-ca.pem"),
                _mount(query_paths.eligibility, eligibility.CONTAINER_ROOT),
            ],
            "healthcheck": _http_health(8000),
        },
        "filtered-embedding": {
            **_runtime(uid, gid, cpus=8, memory=8 * 1024**3, pids=96),
            "cpu_shares": LIVE_INFERENCE_CPU_SHARES,
            "image": embedding.IMAGE,
            "command": ["serve"],
            "networks": ["website"],
            "environment": {
                "OLLAMA_HOST": "0.0.0.0:11434",
                "OLLAMA_MODELS": "/models",
                "OLLAMA_NUM_PARALLEL": "1",
                "OLLAMA_MAX_LOADED_MODELS": "1",
                "OLLAMA_MAX_QUEUE": "1",
                "OLLAMA_NO_CLOUD": "1",
                "OLLAMA_NOPRUNE": "1",
                "CUDA_VISIBLE_DEVICES": "-1",
                "NVIDIA_VISIBLE_DEVICES": "void",
            },
            "volumes": [_model_mount(config, "embedding", "/models")],
            "tmpfs": [
                "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
                f"/.ollama:rw,noexec,nosuid,nodev,size=16m,mode=0700,uid={uid},gid={gid}",
            ],
            "healthcheck": _health(["CMD", "ollama", "list"]),
        },
    }
    release = {
        "name": project,
        "services": services,
        **_model_volumes(config),
        "networks": {
            "website": {
                "name": project + "_website",
                "internal": True,
                "attachable": False,
            },
            "existing-inference": {
                "external": True,
                "name": inference["networks"]["inference"]["name"],
            },
            "catalog": {
                "external": True,
                "name": catalog_plan["project"] + "_search_backend",
            },
            "ranking": {
                "external": True,
                "name": inference["networks"]["ranking"]["name"],
            },
        },
        "x-depositar-plan": _plan(
            source_revision,
            **(
                {"catalog_revision": catalog_plan["revision"]}
                if catalog_plan["revision"] != source_revision
                else {}
            ),
            manifest_sha256=catalog_plan["manifest_sha256"],
            bundle_id=bundle_id,
            catalog_client_lease_required=True,
            query_provisioning_required=True,
            immutable_built_images_required=True,
            generated_answers=False,
            embedding={
                "model": embedding.MODEL,
                "manifest_sha256": embedding_manifest,
                "dimensions": embedding.DIMENSIONS,
            },
        ),
    }
    if concurrency := config.ai_concurrency.plan():
        release["x-depositar-plan"][CONCURRENCY_FIELD] = concurrency
    if shared_sessions:
        web = services["web"]
        web["networks"]["sessions"] = {}
        web["environment"].update(session_store.web_environment())
        web["volumes"].append(session_store.web_mount(config.state_root))
        web["volumes"].append(notice_mount(config.state_root))
        release["x-depositar-plan"]["site_notice"] = True
        release["networks"]["sessions"] = {
            "external": True,
            "name": session_store.network_name(config.session_project),
        }
    native_public = _native_public_plan(config, services["web"])
    if native_public is not None:
        release["x-depositar-plan"]["native_public"] = native_public
    if shared_sessions and config.trace_directory is not None:
        _configure_native_trace(config, release)
    gateway = {
        "name": GATEWAY_PROJECT,
        "services": {
            "web-nginx": {
                **_runtime(uid, gid, cpus=0.5, memory=64 * 1024**2, pids=32),
                "image": "depositar-search-web-nginx:" + source_revision,
                "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
                "command": [
                    "-c",
                    "/etc/nginx/routes/active.conf",
                    "-g",
                    "daemon off;",
                ],
                "networks": gateway_attachments(native_public),
                "ports": gateway_ports(),
                "volumes": gateway_mounts(
                    config.state_root / "gateway/routes", native_public
                ),
                "healthcheck": gateway_health(),
            }
        },
        "networks": gateway_networks(project + "_website", native_public),
        "x-depositar-plan": _plan(
            source_revision,
            singleton=True,
            route_publication_required=True,
            immutable_built_images_required=True,
            approved_upstream=alias + ":8000",
            route_text=_route_text(alias, native_public=native_public),
        ),
    }
    reference = {
        "schema_version": 1,
        "status": "sealed_reference_only",
        "project": catalog_plan["project"],
        "revision": catalog_plan["revision"],
        "bundle_id": bundle_id,
        "manifest_sha256": catalog_plan["manifest_sha256"],
        "document_count": catalog_plan["document_count"],
        "compose_sha256": catalog_plan["compose_sha256"],
        "compose_file": catalog_plan["compose_file"],
        "security_material_sha256": catalog_plan["security_material_sha256"],
        "network_name": catalog_plan["project"] + "_search_backend",
        "runtime_verified": False,
        "client_lease_required": True,
    }
    return {
        "catalog_reference": reference,
        "inference": inference,
        "release": release,
        "gateway": gateway,
    }
