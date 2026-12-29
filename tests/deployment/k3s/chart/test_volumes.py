"""What each container mounts, and which of it the container can write."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from depositarai.api.retrieval.index import load_binding
from depositarai.api.shared.config import Settings
from depositarai.catalog.index_name import catalog_index, scoped_query_user
from depositarai.conditions import index_fields
from depositarai.conditions.found_facts import FOLDER
from depositarai.operations.deployment.public_entry.policy import (
    MODE_OPEN_FILE,
)
from depositarai.operations.shared import kubernetes_yaml
from depositarai.secrets import read_secret
from depositarai.website_backend import site_notice

from .render import (
    FIXTURE,
    LISTENER,
    NAMESPACE,
    ORIGIN,
    RenderedChart,
    assert_restricted,
    render,
)

# These containers run another container's image.
SHARED_IMAGES = {
    "answer-model": "scope-model",
    "quota-redis": "session-redis",
}
CONTAINER_GPUS = {"scope-model": 1, "answer-model": 2, "reranker": 1}


def files(directory, *names):
    """Mount each named entry of one volume under the same file name."""
    return {f"{directory}/{name}": name for name in names}


# Each table maps what a mount reads from to its paths and their subPath.
# Every other container can write only to /tmp.
WRITABLE_MOUNTS = {
    "public-entry": {
        "memory apisix-conf": {"/usr/local/apisix/conf": None},
        "memory apisix-logs": {"/usr/local/apisix/logs": None},
    },
    "opensearch-search": {
        "memory opensearch-native": {"/run/opensearch-native": None},
        "memory opensearch-logs": {"/usr/share/opensearch/logs": None},
        "template data-index": {"/usr/share/opensearch/data": None},
    },
    "session-redis": {"template data-sessions": {"/data": None}},
    "quota-redis": {"template data-quota": {"/data": None}},
}
ENTRY_MODE_MOUNT = str(Path(MODE_OPEN_FILE).parent)
CONTAINER_MOUNTS = {
    "web": {
        "memory private-files": files(
            "/run/secrets",
            "api_key",
            "public_edge_key",
            "session_redis_password",
        ),
        "claim test-catalog-cache": {"/download": "download"},
        "config test-notice": {"/run/site-notice": None},
        "config test-entry-mode": {ENTRY_MODE_MOUNT: None},
        "config monitoring-records": {"/run/monitoring": None},
    },
    "conversation-api": {
        "claim test-catalog-bundle": {"/catalog/sha256-" + "b" * 64: None},
        "config test-withdrawals": {"/run/eligibility": None},
        "memory private-files": {
            **files("/run/index", "binding.json"),
            **files("/run/secrets", "api_key", "index_query_password"),
        },
        "secret test-catalog-tls": files("/run/index", "root-ca.pem"),
    },
    "scope-model": {"claim test-model-cache": {"/models": "api"}},
    "answer-model": {"claim test-model-cache": {"/models": "api"}},
    "reranker": {"claim test-model-cache": {"/model": "reranker"}},
    "filtered-embedding": {"claim test-model-cache": {"/models": "embedding"}},
    "resource-extractor": {},
    "opensearch-search": {
        "claim test-catalog-dictionary": {
            "/usr/share/opensearch/config/dictionary": None
        },
        "config test-catalog-settings": {
            **files("/usr/share/opensearch/config", "opensearch.yml"),
            **files(
                "/usr/share/opensearch/config/opensearch-security",
                "roles.yml",
                "roles_mapping.yml",
            ),
        },
        "secret test-catalog-tls": {
            **files(
                "/usr/share/opensearch/config",
                "node-key.pem",
                "node.pem",
                "root-ca.pem",
            ),
            **files(
                "/usr/share/opensearch/config/opensearch-security",
                "internal_users.yml",
            ),
        },
    },
    "web-nginx": {
        # The rest of this volume names contact persons.
        "claim test-catalog-cache": {"/download": "download"},
        "config test-gateway-settings": {"/etc/nginx/k3s": None},
        "secret test-gateway-tls": files(
            "/run/secrets/local-tls",
            "ca.pem",
            "native-gateway.key",
            "native-gateway.pem",
        ),
    },
    "session-redis": {
        "config test-sessions-settings": {"/run/session-store": None},
        "secret test-sessions-credentials": files(
            "/run/secrets", "session_redis_password"
        ),
    },
    "quota-redis": {
        "config test-entry-settings": {
            **files("/etc/depositar", "redis-start.sh"),
            **files("/etc/redis", "redis.conf"),
        },
        "secret test-entry-credentials": files(
            "/run/secrets", "redis-password"
        ),
    },
    "public-edge": {
        "config test-entry-mode": {ENTRY_MODE_MOUNT: None},
        "config test-entry-settings": {
            **files(
                "/etc/nginx",
                "abuse.js",
                "antibot-errors.conf",
                "antibot-request.js",
            ),
            "/etc/nginx/nginx.conf": "antibot-nginx.conf",
        },
        "secret test-entry-tls": files(
            "/run/secrets/local-tls",
            "ca.pem",
            "public-edge.key",
            "public-edge.pem",
        ),
    },
    "public-entry": {
        "config test-entry-mode": {ENTRY_MODE_MOUNT: None},
        "config test-entry-settings": {
            **files("/etc/depositar", "apisix-start.sh"),
            **files("/usr/local/apisix/conf", "apisix.yaml", "config.yaml"),
            **files(
                "/usr/local/apisix/apisix/plugins",
                "depositar-abuse.lua",
                "depositar-quota-refund.lua",
                "depositar-quota-response.lua",
            ),
            **files(
                "/usr/local/apisix/deps/share/lua/5.1",
                "depositar_identity.lua",
            ),
        },
        "secret test-entry-credentials": files(
            "/run/secrets",
            "edge-key",
            "guest-session-secret",
            "redis-password",
        ),
        "secret test-entry-tls": files(
            "/run/secrets/local-tls",
            "ca.pem",
            "public-entry.key",
            "public-entry.pem",
        ),
    },
    "antibot": {
        "config test-entry-settings": {
            "/etc/anubis/policy.yaml": "antibot-policy.yaml"
        },
        "secret test-entry-credentials": files(
            "/run/secrets", "antibot-signing-key"
        ),
    },
}
# An init container copies these into the private-files volume.
PRIVATE_FILES = {
    "web": {
        "secret test-query-credentials": files("/projected", "api_key"),
        "secret test-sessions-credentials": files(
            "/projected", "session_redis_password"
        ),
        "secret test-entry-credentials": {
            "/projected/public_edge_key": "edge-key"
        },
    },
    "conversation-api": {
        "config test-query-binding": files("/projected", "binding.json"),
        "secret test-query-credentials": files(
            "/projected", "api_key", "index_query_password"
        ),
    },
}


def volume_source(pod, name):
    """Describe the object that one of the Pod's volumes reads from."""
    volume = next((v for v in pod["volumes"] if v["name"] == name), None)
    if volume is None:
        return "template " + name
    if "persistentVolumeClaim" in volume:
        return "claim " + volume["persistentVolumeClaim"]["claimName"]
    if "configMap" in volume:
        return "config " + volume["configMap"]["name"]
    if "secret" in volume:
        return "secret " + volume["secret"]["secretName"]
    return volume["emptyDir"]["medium"].lower() + " " + name


def mounts_by_source(pod, container):
    """Return the container's read-only and writable mounts."""
    read_only, writable = {}, {}
    for mount in container["volumeMounts"]:
        mounts = read_only if mount.get("readOnly") else writable
        paths = mounts.setdefault(volume_source(pod, mount["name"]), {})
        paths[mount["mountPath"]] = mount.get("subPath")
    return read_only, writable


class VolumeTests(RenderedChart):
    def test_services_use_the_expected_images_devices_and_mounts(self):
        from depositarai.operations.image_recipes import (
            ANUBIS_IMAGE,
            APISIX_IMAGE,
        )

        images = {
            **yaml.safe_load(FIXTURE.read_text())["images"],
            "public-entry": APISIX_IMAGE,
            "antibot": ANUBIS_IMAGE,
        }
        self.assertEqual(set(CONTAINER_MOUNTS), set(self.containers))
        for role, (pod, container) in self.containers.items():
            with self.subTest(role=role):
                image = images[SHARED_IMAGES.get(role, role)]
                self.assertEqual(image, container["image"])
                self.assertEqual("IfNotPresent", container["imagePullPolicy"])
                count = CONTAINER_GPUS.get(role, 0)
                for key in ("requests", "limits"):
                    resources = container["resources"][key]
                    self.assertEqual(count, resources.get("nvidia.com/gpu", 0))
                self.assertEqual(bool(count), "runtimeClassName" in pod)
                self.assertFalse(pod["automountServiceAccountToken"])
                self.check_probes(role, container)
                self._assert_mounts(role, pod, container)

    def check_probes(self, role, container):
        startup = container["startupProbe"]
        ready = container["readinessProbe"]
        # A container that starts slowly gets more tries of the same check.
        self.assertGreater(
            startup["failureThreshold"], ready["failureThreshold"]
        )
        self.assertEqual(
            startup | {"failureThreshold": 0}, ready | {"failureThreshold": 0}
        )
        if role in {
            "web",
            "conversation-api",
            "reranker",
            "resource-extractor",
        }:
            self.assertEqual(ready["httpGet"]["path"], "/healthz")
            self.assertEqual(
                ready["httpGet"]["port"],
                container["ports"][0]["containerPort"],
            )
        elif role == "public-edge":
            self.assertEqual(
                ready["httpGet"],
                {
                    "path": "/_edge_healthz",
                    "port": 8080,
                    "httpHeaders": [
                        {
                            "name": "Host",
                            "value": ORIGIN.removeprefix("https://"),
                        }
                    ],
                },
            )
        elif role == "web-nginx":
            self.assertEqual(
                ready["exec"]["command"][-1], "http://127.0.0.1:8080/healthz"
            )
        elif role in {"answer-model", "filtered-embedding"}:
            self.assertEqual(ready["exec"]["command"], ["ollama", "list"])

    def test_the_website_starts_without_a_volume_for_the_download(self):
        text = render("--set-string", "inputs.catalogDownload=")
        self.assertNotIn("download", text)

    def test_only_the_api_reads_the_found_passages_if_a_site_wants_them(self):
        self.assertNotIn("found-facts", render())
        text = render("--set-string", "inputs.foundFacts=cache-claim")
        pods = {
            obj["metadata"]["name"]: obj["spec"]["template"]["spec"]
            for obj in kubernetes_yaml.objects(text)
            if obj["kind"] in {"Deployment", "StatefulSet"}
        }
        readers = {
            name: pod
            for name, pod in pods.items()
            if "found-facts" in str(pod)
        }
        self.assertEqual(["conversation-api"], list(readers))
        [pod] = readers.values()
        [volume] = [v for v in pod["volumes"] if v["name"] == "found-facts"]
        claim = {"claimName": "cache-claim", "readOnly": True}
        self.assertEqual(claim, volume["persistentVolumeClaim"])
        mounts = [
            mount
            for container in (*pod["containers"], *pod["initContainers"])
            for mount in container.get("volumeMounts", ())
            if mount["name"] == "found-facts"
        ]
        variables = {"SEARCH_API_MANIFEST_SHA256": "a" * 64}
        with patch.dict(os.environ, variables):
            settings = Settings.from_environment()
        # The rest of this volume names contact persons.
        expected = {
            "name": "found-facts",
            "mountPath": str(settings.found_facts_root),
            "subPath": FOLDER,
            "readOnly": True,
        }
        self.assertEqual([expected], mounts)

    def test_pods_run_without_root_or_extra_privileges(self):
        with_listener = kubernetes_yaml.objects(render(*LISTENER))
        for obj in (*self.objects, *with_listener):
            if obj["kind"] in {"Deployment", "StatefulSet"}:
                with self.subTest(name=obj["metadata"]["name"]):
                    assert_restricted(self, obj["spec"]["template"]["spec"])

    def _assert_mounts(self, role, pod, container):
        read_only, writable = mounts_by_source(pod, container)
        self.assertEqual(CONTAINER_MOUNTS[role], read_only)
        self.assertEqual(
            {
                f"memory tmp-{role}": {"/tmp": None},
                **WRITABLE_MOUNTS.get(role, {}),
            },
            writable,
        )

    def test_private_files_come_from_the_expected_objects(self):
        self.assertEqual(
            {
                name: (
                    mounts,
                    {"memory private-files": {"/private-files": None}},
                )
                for name, mounts in PRIVATE_FILES.items()
            },
            {
                name: mounts_by_source(pod, container)
                for name, pod in self.pods.items()
                for container in pod.get("initContainers", [])
            },
        )

    def test_redis_rollout_checks_recent_rewrite(self):
        for role in ("session-redis", "quota-redis"):
            _, container = self.containers[role]
            self.assertIn(
                "/tmp/aof-rewritten -maxdepth 0 -type f -mmin -120",
                container["readinessProbe"]["exec"]["command"][-1],
            )

    def test_stateful_claims_are_retained_and_peers_are_sidecars(self):
        for obj in self.objects:
            if obj["kind"] != "StatefulSet":
                continue
            spec = obj["spec"]
            self.assertEqual(
                {"whenDeleted": "Retain", "whenScaled": "Retain"},
                spec["persistentVolumeClaimRetentionPolicy"],
            )
            (claim,) = spec["volumeClaimTemplates"]
            self.assertEqual("", claim["spec"]["storageClassName"])
        self.assertEqual(
            {"public-edge", "public-entry", "antibot"},
            {c["name"] for c in self.pods["public-edge"]["containers"]},
        )
        self.assertEqual(
            {"opensearch-search"},
            {c["name"] for c in self.pods["opensearch-search"]["containers"]},
        )


def test_visitor_counters_resize_the_existing_claim():
    text = render(
        "--set", "storage.folder=/example,storage.visitorCounters=768Mi"
    )
    specs = {
        (row["kind"], row["metadata"]["name"]): row["spec"]
        for row in kubernetes_yaml.objects(text)
        if row["kind"] in {"PersistentVolume", "StatefulSet"}
    }
    redis = specs["StatefulSet", "quota-redis"]
    [claim] = redis["volumeClaimTemplates"]
    assert claim["metadata"]["name"] == "data-quota"
    assert claim["spec"]["resources"]["requests"]["storage"] == "768Mi"
    (volume,) = (
        spec
        for (kind, _), spec in specs.items()
        if kind == "PersistentVolume"
        and spec["claimRef"]["name"] == "data-quota-quota-redis-0"
    )
    assert volume["capacity"]["storage"] == "768Mi"
    assert volume["local"]["path"] == "/example/quota"


class PrivateFileTests(unittest.TestCase):
    def test_trace_is_off_by_default(self):
        text = render()
        for value in (
            "WEB_SHARED_SEARCHES_ROOT",
            "search-traces",
            "trace-notice",
        ):
            self.assertNotIn(value, text)

    def test_web_mounts_live_notice_without_trace_storage(self):
        text = render()
        objects = {
            (item["kind"], item["metadata"]["name"]): item
            for item in kubernetes_yaml.objects(text)
        }
        pod = objects["Deployment", "web"]["spec"]["template"]["spec"]
        (init,) = pod["initContainers"]
        (web,) = pod["containers"]
        root = str(site_notice.PROJECTED_MOUNT)
        self.assertEqual(
            [{"name": "notice", "mountPath": root, "readOnly": True}],
            [m for m in web["volumeMounts"] if m["name"] == "notice"],
        )
        self.assertIn(
            {"name": "WEB_PROJECTED_NOTICE_ROOT", "value": root},
            web["env"],
        )
        self.assertEqual(
            [{"name": "notice", "configMap": {"name": "test-notice"}}],
            [v for v in pod["volumes"] if v["name"] == "notice"],
        )
        self.assertNotIn("notice", {m["name"] for m in init["volumeMounts"]})
        self.assertNotIn(site_notice.FILENAME, init["args"][0])
        self.assertNotIn(
            str(site_notice.MOUNT),
            {m["mountPath"] for m in web["volumeMounts"]},
        )

    def test_trace_storage_and_secrets_are_private_to_web(self):
        text = render(
            "--set",
            "sharedSearches.enabled=true,sharedSearches.deletionTimerVerified=true",
            "--set-string",
            "sharedSearches.hostPath=/example/trace,"
            "sharedSearches.directory=/recordings,"
            "sharedSearches.nodeHostname=storage-node",
        )
        objects = {
            (item["kind"], item["metadata"]["name"]): item
            for item in kubernetes_yaml.objects(text)
        }
        volume_name = f"{NAMESPACE}-search-traces"
        volume = objects["PersistentVolume", volume_name]["spec"]
        claim = objects["PersistentVolumeClaim", "search-traces"]["spec"]
        self.assertEqual(volume["persistentVolumeReclaimPolicy"], "Retain")
        self.assertEqual(
            volume["claimRef"],
            {"namespace": NAMESPACE, "name": "search-traces"},
        )
        self.assertEqual(volume["local"]["path"], "/example/trace")
        (term,) = volume["nodeAffinity"]["required"]["nodeSelectorTerms"]
        self.assertEqual(
            term["matchExpressions"],
            [
                {
                    "key": "kubernetes.io/hostname",
                    "operator": "In",
                    "values": ["storage-node"],
                }
            ],
        )
        self.assertEqual(claim["volumeName"], volume_name)
        self.assertEqual(claim["storageClassName"], "")
        pod = objects["Deployment", "web"]["spec"]["template"]["spec"]
        volumes = {item["name"]: item for item in pod["volumes"]}
        self.assertEqual(
            volumes["search-traces"]["persistentVolumeClaim"]["claimName"],
            "search-traces",
        )
        secret = volumes["trace-notice"]["secret"]
        self.assertEqual(secret["secretName"], "site-notice")
        self.assertEqual(secret["defaultMode"], 0o600)
        self.assertEqual(
            secret["items"],
            [{"key": "trace-allowance-key", "path": "trace-allowance-key"}],
        )
        self.assertEqual(
            pod["securityContext"]["fsGroupChangePolicy"], "OnRootMismatch"
        )
        (init,) = pod["initContainers"]
        (web,) = pod["containers"]
        mounts = {item["mountPath"]: item for item in web["volumeMounts"]}
        self.assertEqual(
            mounts["/recordings"],
            {
                "name": "search-traces",
                "mountPath": "/recordings",
                "subPath": "records",
            },
        )
        self.assertTrue(mounts["/site-notice"]["readOnly"])
        self.assertEqual(mounts["/site-notice"]["subPath"], "site-notice")
        self.assertIn(
            {"name": "WEB_SHARED_SEARCHES_ROOT", "value": "/recordings"},
            web["env"],
        )
        self.assertIn(
            {"name": "WEB_SESSION_REDIS_HOST", "value": "session-redis"},
            web["env"],
        )
        self.assertIn(
            {
                "name": "trace-notice",
                "mountPath": "/trace-notice",
                "readOnly": True,
            },
            init["volumeMounts"],
        )
        self.assertNotIn(
            "search-traces", {item["name"] for item in init["volumeMounts"]}
        )
        self.assertIn(
            "chmod 00700 /private-files/site-notice", init["args"][0]
        )
        self.assertIn("install -m 0600 -- /trace-notice/*", init["args"][0])
        for key, item in objects.items():
            if key == ("Deployment", "web") or key[0] not in {
                "Deployment",
                "StatefulSet",
            }:
                continue
            with self.subTest(workload=key):
                template = json.dumps(item["spec"]["template"])
                for value in (
                    "search-traces",
                    "trace-notice",
                    "WEB_SHARED_SEARCHES_ROOT",
                ):
                    self.assertNotIn(value, template)

    def test_private_inputs_are_copied_under_the_pod_identity(self):
        text = render("--set", "identity.uid=12345,identity.gid=12346")
        pods = {
            item["metadata"]["name"]: item["spec"]["template"]["spec"]
            for item in kubernetes_yaml.objects(text)
            if item["kind"] == "Deployment"
        }
        expected = {
            "web": {"api_key", "public_edge_key", "session_redis_password"},
            "conversation-api": {
                "api_key",
                "index_query_password",
                "binding.json",
            },
        }
        for name, filenames in expected.items():
            with self.subTest(name=name):
                self.check_private_mounts(pods[name], filenames)

    def check_private_mounts(self, pod, filenames):
        (init,) = pod["initContainers"]
        (app,) = pod["containers"]
        self.assertEqual(app["image"], init["image"])
        self.assertEqual(12345, pod["securityContext"]["runAsUser"])
        self.assertEqual(12346, pod["securityContext"]["fsGroup"])
        self.assertEqual(
            "Memory",
            next(
                v["emptyDir"]["medium"]
                for v in pod["volumes"]
                if v["name"] == "private-files"
            ),
        )
        inputs = [
            m for m in init["volumeMounts"] if m["name"] != "private-files"
        ]
        self.assertEqual(
            filenames,
            {Path(m["mountPath"]).name for m in inputs if m["readOnly"]},
        )
        mounts = [
            m for m in app["volumeMounts"] if m["name"] == "private-files"
        ]
        self.assertEqual(
            filenames,
            {m["subPath"] for m in mounts if m["readOnly"]},
        )
        self.assertFalse(
            {m["name"] for m in app["volumeMounts"]}
            & {m["name"] for m in inputs}
        )

    def test_loader_reads_the_files_created_by_the_rendered_init_command(self):
        text = render()
        (pod,) = (
            item["spec"]["template"]["spec"]
            for item in kubernetes_yaml.objects(text)
            if item["kind"] == "Deployment"
            and item["metadata"]["name"] == "conversation-api"
        )
        (init,) = pod["initContainers"]
        bundle = SimpleNamespace(
            bundle_id="b" * 64,
            manifest_sha256="c" * 64,
            embedding_identity=None,
        )
        index = catalog_index(bundle.bundle_id)
        binding = {
            "index": index,
            "username": scoped_query_user(index),
            "bundle_id": bundle.bundle_id,
            "manifest_sha256": bundle.manifest_sha256,
            "projection_schema": index_fields.VERSION,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projected, private = root / "projected", root / "private-files"
            projected.mkdir()
            private.mkdir()
            members = {
                "api_key": "a" * 64,
                "index_query_password": "d" * 64,
                "binding.json": json.dumps(binding),
            }
            for name, value in members.items():
                source = projected / name
                source.write_text(value)
                source.chmod(0o440 if name != "binding.json" else 0o644)
            (command,) = init["args"]
            command = command.replace("/projected/", f"{projected}/")
            command = command.replace("/private-files/", f"{private}/")
            for _ in range(2):
                subprocess.run(
                    [*init["command"], command], check=True, timeout=5
                )
            for name in members:
                info = (private / name).stat()
                self.assertEqual(os.geteuid(), info.st_uid)
                self.assertEqual(0o400, info.st_mode & 0o777)
                self.assertEqual(1, info.st_nlink)
            self.assertEqual(
                members["api_key"], read_secret(private / "api_key")
            )
            self.assertEqual(
                members["index_query_password"],
                read_secret(private / "index_query_password"),
            )
            self.assertEqual(
                binding, load_binding(private / "binding.json", bundle)
            )
