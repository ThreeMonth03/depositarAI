"""Query-only operator provisioning with fake HTTP and private temporary
state."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from depositarai import private_io
from depositarai.api.retrieval import index as index_client
from depositarai.catalog.index_name import catalog_index, scoped_query_user
from depositarai.operations.catalog import access, transport
from tests.support.projection import (
    OTHER_INDEX,
    make_bundle,
    shards,
)


class AccessClient:
    def __init__(self, count, *, index):
        self.count = count
        self.index = index
        self.user = scoped_query_user(index)
        self.values = {}
        self.password = None
        self.calls = []
        self.fail_put = None
        self.after_delete = None
        self.role_fault = None
        self.probe_status = {}
        self.search_fault = None

    def request(self, method, path, payload=None, **kwargs):
        self.calls.append(
            (method, path, copy.deepcopy(payload), copy.deepcopy(kwargs))
        )
        if kwargs:
            return self.query_user_response(method, path, kwargs)
        for kind in access.KINDS:
            if path != access.SECURITY_PATH + kind + "/" + self.user:
                continue
            if method == "GET":
                return self.read_security_value(kind)
            if method == "PUT":
                return self.write_security_value(kind, payload)
            if method == "DELETE":
                return self.delete_security_value(kind)
        raise AssertionError("unexpected fixed operator request")

    def query_user_response(self, method, path, credentials):
        assert set(credentials) == {"username", "password"}
        assert credentials["username"] == self.user
        if credentials["password"] != self.password:
            return 401, None
        if "rolesmapping" not in self.values or "roles" not in self.values:
            return 403, None
        if method == "POST" and path == "/" + self.index + "/_search":
            response = {
                "timed_out": False,
                "_shards": shards(),
                "hits": {
                    "total": {"value": self.count, "relation": "eq"},
                    "hits": [],
                },
            }
            if self.search_fault:
                self.search_fault(response)
            return self.probe_status.get((method, path), 200), response
        return self.probe_status.get((method, path), 403), None

    def read_security_value(self, kind):
        if kind not in self.values:
            return 404, None
        value = copy.deepcopy(self.values[kind])
        if self.role_fault and kind == "roles":
            self.role_fault(value)
        return 200, {self.user: value}

    def write_security_value(self, kind, payload):
        if self.fail_put == kind:
            return 500, None
        value = copy.deepcopy(payload)
        if kind == "internalusers":
            self.password = value.pop("password")
            value.update(
                hash="redacted-private-hash",
                opendistro_security_roles=[],
            )
        value.update(reserved=False, hidden=False, static=False)
        self.values[kind] = value
        return 201, {"status": "CREATED"}

    def admin_writes(self):
        return [
            call
            for call in self.calls
            if call[0] in {"PUT", "DELETE"} and not call[3]
        ]

    def delete_security_value(self, kind):
        if kind not in self.values:
            return 404, None
        del self.values[kind]
        if kind == "internalusers":
            self.password = None
        if self.after_delete is not None:
            self.after_delete(kind)
        return 200, {"status": "OK"}


class CatalogAccessTests(unittest.TestCase):
    def test_only_a_private_ipv4_address_can_name_the_index(self):
        self.assertEqual("172.16.0.0", transport._peer("172.16.0.0"))
        for value in ("192.0.2.1", "127.0.0.1", "169.254.0.0"):
            with self.assertRaises(transport.TransportError):
                transport._peer(value)

    @classmethod
    def setUpClass(cls):
        cls.bundle_temporary = tempfile.TemporaryDirectory(
            prefix="depositar-access-bundle-"
        )
        cls.bundle = make_bundle(Path(cls.bundle_temporary.name), count=2)
        cls.index = catalog_index(cls.bundle.bundle_id)

    @classmethod
    def tearDownClass(cls):
        cls.bundle_temporary.cleanup()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-access-state-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.client = self.access_client()

    def access_client(self):
        return AccessClient(len(self.bundle.documents), index=self.index)

    def provision(self, root=None):
        return access.provision_access(
            self.client, self.bundle, self.index, root or self.root
        )

    def save(self, name, encoded):
        fd = private_io.open_directory(self.root)
        try:
            private_io.write_file(fd, name, encoded, max_bytes=4096)
        finally:
            os.close(fd)

    def test_creates_private_secret_exact_binding_and_query_only_privileges(
        self,
    ):
        proof = self.provision()
        self.assertEqual("ready", proof["status"])
        self.assertIs(proof["created"], True)
        self.assertIs(proof["admin_mounted_in_api"], False)
        self.assertEqual(6, len(proof["probes"]))
        self.assertEqual(self.client.count, proof["document_count"])
        probes = [payload for _, _, payload, auth in self.client.calls if auth]
        self.assertTrue(probes[0]["track_total_hits"])
        self.assertIn({"authorization_probe": True}, probes)
        self.assertTrue(all(row["passed"] for row in proof["probes"]))
        self.assertEqual(3, len(self.client.admin_writes()))
        self.assertEqual(access.role_definition(self.index), proof["role"])
        secret = self.root / access.SECRET_NAME
        self.assertRegex(secret.read_text(), r"\A[0-9a-f]{64}\n\Z")
        for name in (access.SECRET_NAME, access.BINDING_NAME):
            info = (self.root / name).stat()
            self.assertEqual(0o600, info.st_mode & 0o777)
            self.assertEqual(1, info.st_nlink)
        binding = json.loads((self.root / access.BINDING_NAME).read_text())
        self.assertEqual(proof["binding"], binding)
        # Actual API parser, not a duplicated expectation of its contract.
        self.assertEqual(
            binding,
            index_client.load_binding(
                self.root / access.BINDING_NAME, self.bundle
            ),
        )
        self.assertNotIn(self.client.password, json.dumps(proof))
        self.assertNotIn("redacted-private-hash", json.dumps(proof))

    def test_exact_completed_repeat_is_readback_only_no_secret_rotation(self):
        self.provision()
        old = {
            name: (
                (self.root / name).stat().st_ino,
                (self.root / name).read_bytes(),
            )
            for name in (access.SECRET_NAME, access.BINDING_NAME)
        }
        self.client.calls.clear()
        proof = self.provision()
        self.assertIs(proof["created"], False)
        self.assertEqual([], self.client.admin_writes())
        for name, identity in old.items():
            self.assertEqual(
                identity,
                (
                    (self.root / name).stat().st_ino,
                    (self.root / name).read_bytes(),
                ),
            )

    def test_secret_without_binding_requires_explicit_recovery_without_http(
        self,
    ):
        secret = b"a" * 64 + b"\n"
        self.save(access.SECRET_NAME, secret)
        with self.assertRaisesRegex(access.AccessError, "recovery_required"):
            self.provision()
        self.assertEqual(secret, (self.root / access.SECRET_NAME).read_bytes())
        self.assertEqual([], self.client.calls)
        self.assertFalse((self.root / access.BINDING_NAME).exists())

    def test_binding_without_secret_requires_recovery(self):
        self.save(
            access.BINDING_NAME,
            private_io.canonical(access._binding(self.bundle, self.index)),
        )
        with self.assertRaisesRegex(access.AccessError, "recovery_required"):
            self.provision()
        self.assertEqual([], self.client.calls)

    def test_remote_existing_or_partial_identity_is_never_overwritten(self):
        for kind in access.KINDS:
            self.client = self.access_client()
            self.client.values[kind] = {"unrelated": "existing-identity"}
            with (
                self.subTest(kind=kind),
                self.assertRaisesRegex(
                    access.AccessError, "recovery_required"
                ),
            ):
                self.provision()
            self.assertEqual([], self.client.admin_writes())
            self.assertFalse((self.root / access.SECRET_NAME).exists())

    def test_uncertain_put_preserves_secret_and_blocks_a_second_attempt(self):
        self.client.fail_put = "internalusers"
        with self.assertRaisesRegex(access.AccessError, "provision_failed"):
            self.provision()
        secret = (self.root / access.SECRET_NAME).read_bytes()
        self.assertFalse((self.root / access.BINDING_NAME).exists())
        self.client.calls.clear()
        with self.assertRaisesRegex(access.AccessError, "recovery_required"):
            self.provision()
        self.assertEqual([], self.client.calls)
        self.assertEqual(secret, (self.root / access.SECRET_NAME).read_bytes())

    def test_widened_role_is_not_repaired_or_accepted_on_repeat(self):
        self.provision()
        for fault in (
            lambda value: value.update(cluster_permissions=["cluster_all"]),
            lambda value: value.update(
                tenant_permissions=[{"tenant_patterns": ["*"]}]
            ),
            lambda value: value["index_permissions"][0].update(
                index_patterns=["*"]
            ),
            lambda value: value["index_permissions"][0].update(
                allowed_actions=["indices_all"]
            ),
            lambda value: value["index_permissions"].append(
                copy.deepcopy(value["index_permissions"][0])
            ),
            lambda value: value.update(hidden=True),
            lambda value: value.update(reserved=True),
            lambda value: value.update(static=0),
            lambda value: value.update(index_permissions=[None]),
            lambda value: value.update(
                index_permissions=tuple(value["index_permissions"])
            ),
            lambda value: value["index_permissions"][0].update(dls="{}"),
            lambda value: value["index_permissions"][0].update(fls=["*"]),
            lambda value: value["index_permissions"][0].update(
                masked_fields=["name"]
            ),
            lambda value: value["index_permissions"][0].update(extra=True),
            lambda value: value.update(unknown_permissions=["admin"]),
        ):
            self.client.calls.clear()
            self.client.role_fault = fault
            with (
                self.subTest(fault=fault),
                self.assertRaisesRegex(
                    access.AccessError, "permissions_changed"
                ),
            ):
                self.provision()
            self.assertEqual([], self.client.admin_writes())

    def test_user_or_mapping_permissions_drift_is_rejected(self):
        self.provision()
        original = copy.deepcopy(self.client.values)
        for kind, key, value in (
            ("internalusers", "backend_roles", ["admin"]),
            ("internalusers", "attributes", {"group": "admin"}),
            ("internalusers", "extra", True),
            ("rolesmapping", "extra", True),
            ("rolesmapping", "backend_roles", ["admin"]),
            ("internalusers", "opendistro_security_roles", ["all_access"]),
            ("rolesmapping", "users", [self.client.user, "admin"]),
            ("rolesmapping", "hosts", ["*"]),
            ("rolesmapping", "and_backend_roles", ["admin"]),
        ):
            self.client.values = copy.deepcopy(original)
            self.client.values[kind][key] = value
            with (
                self.subTest(kind=kind, key=key),
                self.assertRaisesRegex(
                    access.AccessError, "permissions_changed"
                ),
            ):
                self.provision()

    def test_each_negative_probe_must_really_deny_access(self):
        self.provision()
        for method, path in (
            ("PUT", "/" + self.index + "/_doc/authorization-probe"),
            ("POST", transport.OFF_INDEX),
            ("GET", access.SECURITY_PATH + "internalusers"),
            ("PUT", "/" + self.index + "/_mapping"),
        ):
            self.client.probe_status = {(method, path): 200}
            with (
                self.subTest(path=path),
                self.assertRaisesRegex(
                    access.AccessError, "privilege_probe_failed"
                ),
            ):
                self.provision()

    def test_allowed_search_requires_complete_inventory_and_shards(self):
        self.provision()
        for fault in (
            lambda value: value["hits"]["total"].update(value=1),
            lambda value: value["hits"]["total"].update(relation="gte"),
            lambda value: value["_shards"].update(failed=1),
            lambda value: value.update(timed_out=True),
            lambda value: value.update(terminated_early=True),
            lambda value: value["hits"].update(hits=[{}]),
            lambda value: value.update(hits=[]),
        ):
            self.client.search_fault = fault
            with (
                self.subTest(fault=fault),
                self.assertRaisesRegex(
                    access.AccessError, "search_incomplete"
                ),
            ):
                self.provision()

    def test_missing_search_body_does_not_prove_read_access(self):
        with (
            patch.object(
                self.client, "query_user_response", return_value=(200, None)
            ),
            self.assertRaisesRegex(access.AccessError, "search_incomplete"),
        ):
            self.provision()
        self.assertFalse((self.root / access.BINDING_NAME).exists())

    def test_ambiguous_readback_cannot_authorize_a_new_user(self):
        user = self.client.user
        for response in (
            (500, None),
            (200, {user: None}),
            (200, {user: {}, "other": {}}),
        ):
            with (
                self.subTest(response=response),
                patch.object(self.client, "request", return_value=response),
                self.assertRaisesRegex(access.AccessError, "identity_invalid"),
            ):
                self.provision()
        self.assertEqual([], list(self.root.iterdir()))

    def test_invalid_bundle_cannot_allocate_credentials(self):
        for bundle in (
            replace(self.bundle, documents=()),
            replace(self.bundle, manifest_sha256="invalid"),
        ):
            with self.assertRaisesRegex(access.AccessError, "bundle_invalid"):
                access.provision_access(
                    self.client, bundle, self.index, self.root
                )
        self.assertEqual([], self.client.calls)

    def test_malformed_secret_is_neither_sent_nor_saved(self):
        with (
            patch.object(access.secrets, "token_hex", return_value="short"),
            self.assertRaisesRegex(access.AccessError, "secret_invalid"),
        ):
            self.provision()
        self.assertEqual([], list(self.root.iterdir()))
        self.provision()
        self.client.calls.clear()
        (self.root / access.SECRET_NAME).write_bytes(b"short")
        with self.assertRaisesRegex(access.AccessError, "secret_invalid"):
            self.provision()
        self.assertEqual([], self.client.calls)

    def test_retirement_revokes_the_mapping_first_and_stops_on_failure(self):
        self.provision()
        del self.client.values["internalusers"]
        self.client.calls.clear()
        access.remove_user(self.client, self.index)
        self.assertEqual({}, self.client.values)
        self.assertIn("/rolesmapping/", self.client.calls[0][1])
        with (
            patch.object(
                self.client, "request", return_value=(500, None)
            ) as call,
            self.assertRaisesRegex(access.AccessError, "removal_failed"),
        ):
            access.remove_user(self.client, self.index)
        self.assertEqual(1, call.call_count)

    def test_wrong_password_prevents_binding_publication(self):
        original = self.client.request

        def wrong(method, path, payload=None, **kwargs):
            result = original(method, path, payload, **kwargs)
            if method == "PUT" and path.endswith(
                "internalusers/" + self.client.user
            ):
                self.client.password = "b" * 64
            return result

        with patch.object(self.client, "request", side_effect=wrong):
            with self.assertRaisesRegex(
                access.AccessError, "privilege_probe_failed"
            ):
                self.provision()
        self.assertTrue((self.root / access.SECRET_NAME).exists())
        self.assertFalse((self.root / access.BINDING_NAME).exists())

    def test_secret_changed_during_the_probes_is_rejected(self):
        original = self.client.request
        secret = self.root / access.SECRET_NAME

        def change(method, path, payload=None, **kwargs):
            if path.endswith("/_mapping"):
                secret.write_text("b" * 64 + "\n")
            return original(method, path, payload, **kwargs)

        with (
            patch.object(self.client, "request", side_effect=change),
            self.assertRaisesRegex(access.AccessError, "secret_changed"),
        ):
            self.provision()
        self.assertFalse((self.root / access.BINDING_NAME).exists())

    def test_readback_rejects_a_binding_changed_at_publication(self):
        write = private_io.write_json

        def change(*args, **kwargs):
            write(*args, **kwargs)
            (self.root / access.BINDING_NAME).write_text("{}")

        with (
            patch.object(private_io, "write_json", side_effect=change),
            self.assertRaisesRegex(access.AccessError, "binding_changed"),
        ):
            self.provision()

    def test_a_lost_pair_after_publication_requires_recovery(self):
        write = private_io.write_json

        def lose(*args, **kwargs):
            write(*args, **kwargs)
            (self.root / access.SECRET_NAME).unlink()
            (self.root / access.BINDING_NAME).unlink()

        with (
            patch.object(private_io, "write_json", side_effect=lose),
            self.assertRaisesRegex(access.AccessError, "recovery_required"),
        ):
            self.provision()
        self.assertEqual(3, len(self.client.admin_writes()))

    def test_a_replaced_folder_stops_the_next_remote_write(self):
        old = self.root / "old"
        self.root = self.root / "current"
        self.root.mkdir(mode=0o700)
        request = self.client.request

        def move(*args, **kwargs):
            result = request(*args, **kwargs)
            if args[0] == "PUT" and not old.exists():
                self.root.rename(old)
                self.root.mkdir(mode=0o700)
            return result

        with (
            patch.object(self.client, "request", side_effect=move),
            self.assertRaisesRegex(ValueError, "directory_changed"),
        ):
            self.provision()
        self.assertEqual(["roles"], list(self.client.values))

    def test_a_replaced_folder_stops_before_a_secret_or_binding_write(self):
        for stage in ("open", "read", "lookup", "probe", "readback"):
            with self.subTest(stage=stage):
                self.provision_with_swap(stage)

    def provision_with_swap(self, stage):
        old = self.root / stage
        old.mkdir(mode=0o700)
        root = old / "live"
        root.mkdir(mode=0o700)
        self.client = self.access_client()
        if stage == "read":
            self.provision(root)
        request = self.client.request
        read = private_io.read_file
        open_dir = private_io.open_directory
        switched = False

        def replace_folder():
            nonlocal switched
            if not switched:
                root.rename(old / "saved")
                root.mkdir(mode=0o700)
                switched = True

        def opened(*args, **kwargs):
            fd = open_dir(*args, **kwargs)
            if stage == "open":
                replace_folder()
            return fd

        def read_file(*args, **kwargs):
            value = read(*args, **kwargs)
            if stage == "read" and args[1] == access.BINDING_NAME:
                replace_folder()
            return value

        def answer(method, path, payload=None, **kwargs):
            result = request(method, path, payload, **kwargs)
            if self.swap_at_request(stage, method, path, kwargs):
                replace_folder()
            return result

        self.client.calls.clear()
        with (
            patch.object(private_io, "open_directory", opened),
            patch.object(private_io, "read_file", read_file),
            patch.object(self.client, "request", answer),
            self.assertRaisesRegex(ValueError, "directory_changed"),
        ):
            self.provision(root)
        self.assertTrue(switched)
        self.check_swap_result(stage, old / "saved")

    def swap_at_request(self, stage, method, path, credentials):
        if stage == "probe":
            return path.endswith("/_mapping")
        if (
            credentials
            or method != "GET"
            or stage not in ("lookup", "readback")
        ):
            return False
        after_probes = any(call[3] for call in self.client.calls)
        return after_probes == (stage == "readback")

    def check_swap_result(self, stage, saved):
        if stage in ("open", "read"):
            self.assertEqual([], self.client.calls)
        if stage == "lookup":
            self.assertFalse((saved / access.SECRET_NAME).exists())
        if stage == "probe":
            self.assertNotEqual("GET", self.client.calls[-1][0])
        if stage == "readback":
            self.assertFalse((saved / access.BINDING_NAME).exists())

    def test_a_failed_provision_releases_the_folder(self):
        opened = []
        real_open = private_io.open_directory

        def remember(*args, **kwargs):
            fd = real_open(*args, **kwargs)
            opened.append(fd)
            return fd

        self.client.fail_put = "roles"
        with (
            patch.object(private_io, "open_directory", remember),
            self.assertRaises(access.AccessError),
        ):
            self.provision()
        with self.assertRaises(OSError):
            os.fstat(opened[0])

    def test_a_widened_role_stops_before_any_query_probe(self):
        self.client.role_fault = lambda role: role.update(
            cluster_permissions=["cluster_all"]
        )
        with self.assertRaisesRegex(access.AccessError, "permissions_changed"):
            self.provision()
        self.assertFalse(any(auth for _, _, _, auth in self.client.calls))

    def test_an_existing_role_can_be_updated_with_http_200(self):
        write = self.client.write_security_value

        def accepted(kind, payload):
            write(kind, payload)
            return 200, {"status": "OK"}

        with patch.object(
            self.client, "write_security_value", side_effect=accepted
        ):
            self.assertEqual("ready", self.provision()["status"])

    def test_role_widened_during_the_probes_is_rejected(self):
        original = self.client.request

        def widen(method, path, payload=None, **kwargs):
            if path.endswith("/_mapping"):
                self.client.role_fault = lambda role: role.update(
                    cluster_permissions=["cluster_all"]
                )
            return original(method, path, payload, **kwargs)

        with (
            patch.object(self.client, "request", side_effect=widen),
            self.assertRaisesRegex(access.AccessError, "permissions_changed"),
        ):
            self.provision()
        self.assertFalse((self.root / access.BINDING_NAME).exists())

    def test_binding_change_and_duplicate_json_keys_are_rejected(self):
        self.provision()
        path = self.root / access.BINDING_NAME
        for encoded in (
            private_io.canonical(
                {
                    **access._binding(self.bundle, self.index),
                    "index": OTHER_INDEX,
                }
            ),
            b'{"index":"wrong","index":"' + self.index.encode() + b'"}\n',
        ):
            path.write_bytes(encoded)
            self.client.calls.clear()
            with self.assertRaises(access.AccessError):
                self.provision()
            self.assertEqual([], self.client.calls)

    def test_private_modes_symlink_and_hardlink_are_not_relaxed(self):
        self.provision()
        secret = self.root / access.SECRET_NAME
        secret.chmod(0o644)
        with self.assertRaises(ValueError):
            self.provision()
        secret.chmod(0o600)
        os.link(secret, self.root / "hardlink")
        with self.assertRaises(ValueError):
            self.provision()
        with tempfile.TemporaryDirectory(
            prefix="depositar-access-link-"
        ) as temporary:
            root = Path(temporary)
            (root / access.SECRET_NAME).symlink_to(secret)
            with self.assertRaises(OSError):
                self.provision(root)

    def test_directory_must_exist_be_private_and_not_a_symlink(self):
        public = self.root / "public"
        public.mkdir(mode=0o755)
        link = self.root / "linked"
        link.symlink_to(self.root, target_is_directory=True)
        for path in (public, link, self.root / "absent"):
            with (
                self.subTest(path=path.name),
                self.assertRaises((OSError, ValueError)),
            ):
                self.provision(path)
        self.assertEqual([], self.client.calls)

    def test_different_index_cannot_relabel_an_existing_binding(self):
        self.provision()
        self.client.calls.clear()
        with self.assertRaisesRegex(access.AccessError, "binding_changed"):
            access.provision_access(
                self.client, self.bundle, OTHER_INDEX, self.root
            )
        self.assertEqual([], self.client.calls)

    def test_physical_index_not_wildcard_alias_or_url(self):
        for index in (
            "fess.20261008120001",
            "depositar-catalog.*",
            "*",
            "https://evil.invalid",
            self.index + "\n",
        ):
            with self.subTest(index=index), self.assertRaises(ValueError):
                access.provision_access(
                    self.client, self.bundle, index, self.root
                )
        self.assertEqual([], self.client.calls)

    def test_transport_output_is_sanitized_and_secret_stays_out_of_reports(
        self,
    ):
        class Broken:
            def request(self, *_args, **_kwargs):
                raise OSError("administrator-password-sensitive-server-body")

        self.client = Broken()
        with self.assertRaises(access.AccessError) as error:
            self.provision()
        self.assertNotIn("administrator-password", str(error.exception))
        self.assertTrue(error.exception.__suppress_context__)
        self.assertEqual([], list(self.root.iterdir()))

    def test_all_zero_generated_secret_has_a_different_negative_probe_password(
        self,
    ):
        with patch.object(access.secrets, "token_hex", return_value="0" * 64):
            proof = self.provision()
        self.assertTrue(all(row["passed"] for row in proof["probes"]))
        query_credentials = [
            kwargs["password"]
            for _, _, _, kwargs in self.client.calls
            if kwargs
        ]
        self.assertIn("1" * 64, query_credentials)


if __name__ == "__main__":
    unittest.main()
