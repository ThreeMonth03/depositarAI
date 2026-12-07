"""Check origin seal and GPU admission against synthetic Docker evidence."""

from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from search.operations.deployment import edge_tls, edge_tls_config as edge
from search.operations.deployment.gpu import collect
from search.operations.deployment.source_bundle import NGINX_BASE
from search.operations.shared import private_io
from tests.unit.deployment.gpu.fixtures import (
    CONFIG,
    CPU_ID,
    FakeRunner,
    container,
)


NETWORK = "b" * 64
SUBNET = edge.link_network("10.240.10.0/29")


class OriginRunner(FakeRunner):
    def __init__(self, directory):
        row = container()
        row["NVIDIAEnv"] = ["NVIDIA_VISIBLE_DEVICES=void"]
        row["Mounts"] = [
            {
                "Type": "bind",
                "Source": str(directory / name),
                "Destination": f"{edge.DIRECTORY}/{name}",
                "Propagation": "rprivate",
                "RW": False,
            }
            for name in edge.FILES
        ]
        row["HostConfig"]["MountSpecsCount"] = len(row["Mounts"])
        super().__init__([row])
        self.network = {
            "Name": edge.LINK,
            "Id": NETWORK,
            "Driver": "bridge",
            "Scope": "local",
            "Internal": False,
            "EnableIPv6": False,
            "Labels": {edge.LINK_LABEL: "1"},
            "IPAM": {"Driver": "default", "Config": [edge.link_ipam(SUBNET)]},
        }
        self.settings = {
            "ImageRef": NGINX_BASE,
            "User": f"{os.geteuid()}:{os.getegid()}",
            "Entrypoint": [edge.ENTRYPOINT],
            "Args": list(edge.ARGS),
            "Host": {
                "NetworkMode": edge.LINK,
                "PortBindings": {
                    "8443/tcp": [
                        {"HostIp": "192.0.2.10", "HostPort": "9443"},
                    ]
                },
                "ReadonlyRootfs": True,
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"],
                "Tmpfs": {"/tmp": edge.TMPFS},
            },
            "Networks": {
                edge.LINK: {"NetworkID": NETWORK, "IPAddress": str(SUBNET[2])},
            },
        }

    def _docker_output(self, argv):
        action = argv[len(collect.DOCKER_PREFIX) :][:2]
        if action == ["network", "inspect"]:
            return json.dumps(self.network)
        if action == ["container", "inspect"]:
            return json.dumps(self.settings)
        return super()._docker_output(argv)


class EdgeOriginTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        materials = self.root / "materials"
        materials.mkdir(mode=0o700)
        for name in edge.MATERIAL:
            file = materials / name
            file.write_text("fixture material\n")
            file.chmod(0o600)
        profile = SimpleNamespace(
            edge_tls_subnet=str(SUBNET),
            public_origin="https://office.example.test",
        )
        generation = edge_tls.prepare(
            self.root,
            profile,
            materials,
            bind_address="192.0.2.10",
            port=9443,
            vm_address="192.0.2.20",
            serials=["12"],
        )
        state = self.root / edge_tls.STATE
        self.generation_dir = state / generation
        self.active = state / edge_tls.ACTIVE
        self.runner = OriginRunner(self.generation_dir)
        with edge_tls._directory(state) as fd:
            private_io.write_json(
                fd,
                edge_tls.ACTIVE,
                {
                    "generation": generation,
                    "container": CPU_ID,
                    "network": NETWORK,
                    "image": self.runner.containers[CPU_ID]["Image"],
                },
                max_bytes=4096,
            )

    def gather(self):
        return collect.run_gpu_ownership(
            replace(CONFIG, state_root=self.root),
            runner=self.runner,
            clock=lambda: 0,
        )

    def test_exact_origin_passes_but_identical_unsealed_container_fails(self):
        self.assertEqual(self.gather()["status"], "ok")
        self.active.unlink()
        self.assertEqual(
            self.gather()["code"], "gpu_ownership_host_access_mount"
        )

    def test_mutated_origin_bundle_is_refused(self):
        self.assertEqual(self.gather()["status"], "ok")
        (self.generation_dir / "nginx.conf").write_text("modified\n")
        self.assertEqual(self.gather()["status"], "blocked")

    def test_extra_mount_or_privilege_is_refused_even_with_the_right_id(self):
        row = self.runner.containers[CPU_ID]
        self.assertEqual(self.gather()["status"], "ok")
        row["Mounts"].append(
            {
                **row["Mounts"][0],
                "Source": "/other",
                "Destination": "/data",
            }
        )
        self.assertEqual(
            self.gather()["code"], "gpu_ownership_preflight_failed"
        )
        row["Mounts"].pop()
        row["HostConfig"]["Privileged"] = True
        self.assertEqual(
            self.gather()["code"], "gpu_ownership_container_host_access"
        )

    def test_changed_origin_link_is_refused(self):
        self.assertEqual(self.gather()["status"], "ok")
        self.runner.settings["Networks"][edge.LINK]["NetworkID"] = "c" * 64
        self.assertEqual(self.gather()["status"], "blocked")
