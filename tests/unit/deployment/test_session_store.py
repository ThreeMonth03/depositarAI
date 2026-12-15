"""Private session infrastructure uses a single pinned, sealed CPU service."""

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from search.operations.config import DEFAULT_SESSION_PROJECT
from search.operations.deployment import session_store, session_transition
from search.operations.deployment.public_entry.profile import REDIS_IMAGE
from search.operations.shared import private_io
from search.web import session_limits
from tests.unit.deployment.network_fixtures import NetworkCommands


CONTAINER = "63" * 32
NETWORK_ID = "f" * 64
DAEMON_INFO = ["info", "--format", "{{json .ID}}"]
IDENTITY = {
    "container": CONTAINER,
    "image": "sha256:" + "63" * 32,
    "network": NETWORK_ID,
}


def snapshot(root, webs=(), *, project=DEFAULT_SESSION_PROJECT):
    """Synthetic Docker inspections matching the Redis capability profile."""
    compose = session_store._config(root, project)
    profile = compose["services"][session_store.SERVICE]
    name = compose["networks"]["private"]["name"]
    row = {
        "Id": CONTAINER,
        "Image": IDENTITY["image"],
        "RestartCount": 0,
        "Config": {
            "Labels": {
                "com.docker.compose.project": project,
                "com.docker.compose.service": session_store.SERVICE,
                "com.docker.compose.oneoff": "False",
            },
            "Image": REDIS_IMAGE,
            "Cmd": [],
            "Entrypoint": profile["entrypoint"],
            "User": profile["user"],
            "Env": ["NVIDIA_VISIBLE_DEVICES=void"],
            "Healthcheck": {"Test": profile["healthcheck"]["test"]},
        },
        "HostConfig": {
            "Runtime": "runc",
            "Privileged": False,
            "Init": True,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "RestartPolicy": {"Name": "unless-stopped"},
            "NanoCpus": 500_000_000,
            "Memory": profile["mem_limit"],
            "MemorySwap": profile["memswap_limit"],
            "PidsLimit": profile["pids_limit"],
        },
        "Mounts": [
            {
                "Type": item["type"],
                "Source": item["source"],
                "Destination": item["target"],
                "RW": not item["read_only"],
            }
            for item in profile["volumes"]
        ],
        "NetworkSettings": {
            "Networks": {
                name: {
                    "NetworkID": NETWORK_ID,
                    "Aliases": [session_store.SERVICE],
                }
            }
        },
        "State": {
            "Status": "running",
            "Running": True,
            "Dead": False,
            "Paused": False,
            "Restarting": False,
            "Health": {"Status": "healthy"},
        },
    }
    network = {
        "Name": name,
        "Id": NETWORK_ID,
        "Driver": "bridge",
        "Scope": "local",
        "Internal": True,
        "Attachable": False,
        "Ingress": False,
        "EnableIPv6": False,
        "Labels": {
            "com.docker.compose.project": project,
            "com.docker.compose.network": "private",
        },
        "Containers": {CONTAINER: {}},
    }
    for web in webs:
        attachment = web["NetworkSettings"]["Networks"][name]
        attachment["EndpointID"] = web["Id"]
        network["Containers"][web["Id"]] = {"EndpointID": web["Id"]}
    return [row], network


class SessionStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        state = Path(temporary.name)
        fd = private_io.open_directory(state)
        self.addCleanup(os.close, fd)
        self.store = SimpleNamespace(root=state, fd=fd)
        self.root = state / session_store.DIRECTORY
        self.release = {
            "services": {"web": {"volumes": [session_store.web_mount(state)]}},
            "networks": {
                "sessions": {"name": "depositar-search-sessions_private"}
            },
        }
        self.docker = mock.Mock()
        self.docker.inspect.return_value = {"Id": IDENTITY["image"]}
        self.docker.call.return_value = b'"fixture-daemon"\n'
        runtime = tempfile.TemporaryDirectory()
        self.addCleanup(runtime.cleanup)
        self.runtime = Path(runtime.name) / str(os.geteuid())
        self.runtime.mkdir(mode=0o700)
        self.enterContext(
            mock.patch.object(session_store, "LOCK_ROOT", self.runtime.parent)
        )

    def provision(self):
        fd = private_io.open_child_directory(
            self.store.fd, session_store.DIRECTORY, create=True
        )
        try:
            session_store._provision(
                self.root, fd, session_store._config(self.root)
            )
            private_io.write_json(
                fd, "identity.json", IDENTITY, max_bytes=16384
            )
        finally:
            os.close(fd)
        return self.root / "data" / "appendonlydir"

    def test_previous_pin_is_admitted_only_for_maintenance_preflight(self):
        self.provision()
        project = DEFAULT_SESSION_PROJECT
        previous = session_store.PREVIOUS_REDIS_IMAGE
        compose = session_store._config(self.root, project, image=previous)
        (self.root / "compose.json").write_bytes(private_io.canonical(compose))
        rows, network = snapshot(self.root)
        rows[0]["Config"]["Image"] = previous
        with self.assertRaisesRegex(
            session_store.SessionStoreError, "release_session_store_unverified"
        ):
            session_store.verify(self.release, rows, network, [])
        session_store.verify(
            self.release, rows, network, [], maintenance_preflight=True
        )
        self.docker.call.assert_not_called()

    def test_pending_transition_fences_release_even_with_target_assets(self):
        self.provision()
        (self.root / session_store.TRANSITION_PENDING).touch(mode=0o600)
        with self.assertRaises(session_store.SessionStoreError):
            session_store.recorded(self.release)
        with self.assertRaises(session_store.SessionStoreError):
            session_store.ensure(self.store, self.docker)
        self.docker.call.assert_not_called()

    def test_transition_retries_with_retained_data_after_container_removal(
        self,
    ):
        aof = self.provision()
        pin = session_store.REDIS_IMAGE
        other = session_store.PREVIOUS_REDIS_IMAGE
        project = DEFAULT_SESSION_PROJECT
        revision = "a" * 40
        image = "sha256:" + "9" * 64
        plan = session_store._config(self.root, project, image=other)
        (self.root / "compose.json").write_bytes(private_io.canonical(plan))
        rows, network = snapshot(self.root)
        rows[0]["Config"]["Image"] = other
        final, _ = snapshot(self.root)
        final[0]["Id"], final[0]["Image"] = "9" * 64, image
        final_network = {**network, "Containers": {final[0]["Id"]: {}}}
        empty = {**network, "Containers": {}}
        observed = [
            (rows[0], network),
            (None, empty),
            (None, empty),
            (final[0], final_network),
        ]
        self.docker.inspect.side_effect = lambda ref: {
            "Id": image if ref == pin else IDENTITY["image"]
        }
        options = dict(project=project, direction="upgrade", revision=revision)
        with (
            mock.patch.object(
                session_transition, "_inspect", side_effect=observed
            ),
            mock.patch.object(
                session_store, "_start", side_effect=[OSError(), None]
            ),
        ):
            with self.assertRaises(session_transition.SessionTransitionError):
                session_transition.transition(
                    self.store, self.docker, **options
                )
            self.assertTrue(
                (self.root / session_store.TRANSITION_PENDING).exists()
            )
            receipt = session_transition.transition(
                self.store, self.docker, **options
            )
        self.assertEqual(receipt["to"], pin)
        self.assertEqual(session_store.recorded(self.release)["image"], image)
        self.assertFalse(
            (self.root / session_store.TRANSITION_PENDING).exists()
        )
        self.assertTrue((aof / session_store.AOF_INITIAL_LOG).is_file())

    def test_redis_memory_reserves_all_session_slots_and_snapshots(self):
        config = dict(
            line.split(maxsplit=1)
            for line in session_store.CONFIG.splitlines()
        )
        maxmemory = int(config["maxmemory"])
        self.assertGreaterEqual(session_limits.SESSION_CAPACITY, 1000)
        state_bytes = (
            session_limits.SESSION_CAPACITY * session_limits.STATE_SLOT_BYTES
        )
        snapshot_bytes = (
            session_limits.SNAPSHOT_CAPACITY
            * session_limits.SNAPSHOT_SLOT_BYTES
        )
        self.assertGreaterEqual(
            maxmemory,
            state_bytes + snapshot_bytes + session_limits.REDIS_HEADROOM_BYTES,
        )
        self.assertEqual(config["maxmemory-policy"], "noeviction")
        profile = session_store._config(self.root)["services"][
            session_store.SERVICE
        ]
        self.assertGreaterEqual(profile["mem_limit"], maxmemory * 2)

    def test_existing_store_refuses_missing_or_unsafe_aof(self):
        aof = self.provision()
        manifest = aof / "appendonly.aof.manifest"
        data = aof / "appendonly.aof.1.incr.aof"
        with mock.patch.object(
            session_store, "_observe", return_value=snapshot(self.root)
        ):
            for path, mode in ((aof, 0o755), (manifest, 0o644), (data, 0o644)):
                with self.subTest(path=path.name):
                    path.chmod(mode)
                    with self.assertRaises(session_store.SessionStoreError):
                        session_store.ensure(self.store, self.docker)
                    self.docker.call.assert_not_called()
                    path.chmod(0o700 if path == aof else 0o600)
            for path in (data, manifest, aof):
                with self.subTest(missing=path.name):
                    moved = path.with_suffix(".removed")
                    path.rename(moved)
                    with self.assertRaises(session_store.SessionStoreError):
                        session_store.ensure(self.store, self.docker)
                    self.docker.call.assert_not_called()
                    moved.rename(path)

    def test_aof_manifest_cannot_substitute_a_different_sequence(self):
        aof = self.provision()
        manifest = aof / "appendonly.aof.manifest"
        manifest.write_text("file appendonly.aof.1.incr.aof seq 3 type i\n")
        with (
            mock.patch.object(
                session_store, "_observe", return_value=snapshot(self.root)
            ),
            self.assertRaises(session_store.SessionStoreError),
        ):
            session_store.ensure(self.store, self.docker)
        self.docker.call.assert_not_called()

    def test_provision_is_product_owned_and_reuses_identity_and_password(self):
        rows, network = snapshot(self.root)
        pool = NetworkCommands()
        pool.mock_routes(self)

        def call(args, **_options):
            if args == DAEMON_INFO:
                return self.docker.call.return_value
            return pool.call(args)

        self.docker.call.side_effect = call
        with (
            mock.patch.object(
                session_store.runtime_docker,
                "project_inventory",
                return_value=([], set()),
            ),
            mock.patch.object(
                session_store, "_observe", return_value=(rows, network)
            ),
        ):
            session_store.ensure(self.store, self.docker)
            self.assertEqual(session_store.recorded(self.release), IDENTITY)
            calls = self.docker.call.call_args_list
            (command,) = [
                call.args[0] for call in calls if call.args[0][0] == "compose"
            ]
            self.assertTrue(
                any(
                    call.args[0][:2] == ["network", "create"] for call in calls
                )
            )
            self.assertEqual(command[command.index("--pull") + 1], "missing")
            password = self.root / session_store.PASSWORD
            inode = password.stat().st_ino
            checkpoint = self.root / "data" / "fixture-aof"
            checkpoint.touch(mode=0o600)
            self.runtime.chmod(0o755)
            session_store.ensure(self.store, self.docker)
            self.assertEqual(calls, self.docker.call.call_args_list)
            self.assertEqual(password.stat().st_ino, inode)
            self.assertTrue(checkpoint.is_file())

    def test_first_provisioning_refuses_unsafe_lock_directory(self):
        self.runtime.chmod(0o755)
        with self.assertRaises(session_store.SessionStoreError):
            session_store.ensure(self.store, self.docker)
        self.docker.call.assert_not_called()
        self.assertFalse((self.root / "compose.json").exists())

    def test_first_provisioning_refuses_wrong_lock_owner_or_mode(self):
        with session_store._project_lock(self.docker, DEFAULT_SESSION_PROJECT):
            (lock,) = self.runtime.iterdir()
        lock_info = lock.stat()
        real_fstat = os.fstat

        def wrong_lock_owner(fd):
            info = real_fstat(fd)
            if (info.st_dev, info.st_ino) == (
                lock_info.st_dev,
                lock_info.st_ino,
            ):
                return SimpleNamespace(
                    st_mode=info.st_mode, st_uid=info.st_uid + 1
                )
            return info

        with (
            mock.patch.object(os, "fstat", side_effect=wrong_lock_owner),
            self.assertRaises(session_store.SessionStoreError),
        ):
            session_store.ensure(self.store, self.docker)
        lock.chmod(0o640)
        with self.assertRaises(session_store.SessionStoreError):
            session_store.ensure(self.store, self.docker)
        self.assertFalse((self.root / "compose.json").exists())
        self.assertTrue(
            all(
                call.args[0] == DAEMON_INFO
                for call in self.docker.call.call_args_list
            )
        )

    def test_first_provisioning_excludes_same_daemon_and_project_across_roots(
        self,
    ):
        other = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fd = private_io.open_directory(other)
        self.addCleanup(os.close, fd)
        other_store = SimpleNamespace(root=other, fd=fd)
        other_docker = mock.Mock()
        other_docker.call.return_value = self.docker.call.return_value
        with mock.patch.object(
            session_store, "_provision_runtime"
        ) as provision:
            provision.side_effect = lambda *_args: self.assertRaisesRegex(
                session_store.SessionStoreError,
                session_store.PROJECT_COLLISION,
                session_store.ensure,
                other_store,
                other_docker,
            )
            session_store.ensure(self.store, self.docker)
            provision.assert_called_once()
            provision.side_effect = None
            session_store.ensure(other_store, other_docker)
            self.assertEqual(provision.call_count, 2)

    def test_lock_keys_allow_another_daemon_or_project(self):
        other_docker = mock.Mock()
        other_docker.call.return_value = b'"other-daemon"\n'
        with (
            session_store._project_lock(self.docker, DEFAULT_SESSION_PROJECT),
            session_store._project_lock(other_docker, DEFAULT_SESSION_PROJECT),
            session_store._project_lock(self.docker, "other-sessions"),
        ):
            self.assertEqual(len(list(self.runtime.iterdir())), 3)

    def test_render_has_one_private_network_and_no_port_or_gpu(self):
        compose = session_store._config(self.root)
        service = compose["services"][session_store.SERVICE]
        self.assertEqual(service["image"], REDIS_IMAGE)
        self.assertIn("@sha256:", service["image"])
        self.assertEqual(service["networks"], ["private"])
        self.assertTrue(compose["networks"]["private"]["internal"])
        self.assertNotIn("ports", service)
        self.assertEqual(service["runtime"], "runc")
        self.assertEqual(
            service["environment"], {"NVIDIA_VISIBLE_DEVICES": "void"}
        )
        self.assertEqual(service["restart"], "unless-stopped")

    def test_foreign_state_collision_refuses_before_compose(self):
        project = "rehearsal-sessions"
        rows, network = snapshot(self.root / "incumbent", project=project)
        self.docker.call.side_effect = [
            self.docker.call.return_value,
            (CONTAINER + "\n").encode(),
            private_io.canonical({"Name": network["Name"]}),
            private_io.canonical(rows),
            private_io.canonical([network]),
        ]
        with self.assertRaisesRegex(
            session_store.SessionStoreError,
            "^release_session_project_collision$",
        ):
            session_store.ensure(self.store, self.docker, project=project)
        self.assertEqual(self.docker.call.call_count, 5)
        self.assertFalse((self.root / "compose.json").exists())

    def test_proof_refuses_unknown_network_peers_and_published_port(self):
        for kind in ("peer", "port", "image"):
            with self.subTest(kind=kind):
                rows, network = snapshot(self.root)
                if kind == "peer":
                    network["Containers"]["9" * 64] = {}
                elif kind == "port":
                    rows[0]["HostConfig"]["PortBindings"] = {"6379/tcp": [{}]}
                else:
                    rows[0]["Image"] = "sha256:" + "8" * 64
                with (
                    mock.patch.object(
                        session_store, "recorded", return_value=IDENTITY
                    ),
                    self.assertRaises(session_store.SessionStoreError),
                ):
                    session_store.verify(self.release, rows, network, [])
