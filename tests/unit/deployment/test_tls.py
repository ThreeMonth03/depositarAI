"""Issue and rotate local trust material without replacing live files."""

from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest

from search.operations.deployment import tls


class LocalTLSTests(unittest.TestCase):
    def test_rotation_creates_distinct_identities_from_same_ca(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            ca, first, second = (root / name for name in ("ca", "one", "two"))
            tls.create_ca(ca)
            peers = {
                "origin.example.test": "server",
                "proxy.example.test": "client",
            }
            tls.issue_generation(ca, first, peers)
            original = {
                path.name: path.read_bytes() for path in first.iterdir()
            }
            tls.issue_generation(ca, second, peers)
            with self.assertRaises(FileExistsError):
                tls.issue_generation(ca, first, peers)
            self.assertEqual(
                original,
                {path.name: path.read_bytes() for path in first.iterdir()},
            )
            self.assertEqual(
                set(tls.generation_files(*peers)),
                {path.name for path in second.iterdir()},
            )
            self.assertEqual(
                (ca / tls.CA_CERT).read_bytes(),
                (second / tls.CA_CERT).read_bytes(),
            )
            for peer, usage in peers.items():
                with self.subTest(peer=peer):
                    self.verify_peer(
                        first / (peer + ".pem"), second, "ssl" + usage
                    )
                    self.verify_peer(
                        second / (peer + ".pem"), second, "ssl" + usage
                    )
                    self.assertNotEqual(
                        tls.certificate_serial(first / (peer + ".pem")),
                        tls.certificate_serial(second / (peer + ".pem")),
                    )
            for path in second.iterdir():
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def verify_peer(self, certificate, generation, purpose):
        result = subprocess.run(
            [
                "openssl",
                "verify",
                "-purpose",
                purpose,
                "-CAfile",
                generation / tls.CA_CERT,
                certificate,
            ],
            capture_output=True,
            check=False,
            timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())


class TLSRotationTests(unittest.TestCase):
    def setUp(self):
        from datetime import datetime, timezone

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.root = root
        self.ca = root / "ca"
        self.old = root / "old"
        self.new = root / "new"
        self.managed = root / "managed"
        tls.create_ca(self.ca)
        tls.issue_generation(self.ca, self.old, tls.NATIVE_PEERS)
        tls.issue_generation(self.ca, self.new, tls.NATIVE_PEERS)
        self.now = datetime.now(timezone.utc)

    def test_leaf_validation_rejects_four_conditions(self):
        from datetime import timedelta

        leaf = self.new / "public-entry.pem"
        key = self.new / "public-entry.key"
        ca = self.ca / tls.CA_CERT
        wrong_ca = self.root / "wrong-ca"
        tls.create_ca(wrong_ca)
        tls.validate_leaf(leaf, key, ca, "peer", hostname="public-entry")
        for args, now, code in (
            (
                (leaf, key, wrong_ca / tls.CA_CERT),
                self.now,
                "tls_certificate_untrusted",
            ),
            (
                (leaf, key, ca),
                self.now + timedelta(days=91),
                "tls_certificate_expired",
            ),
            (
                (leaf, key, ca),
                self.now - timedelta(days=1),
                "tls_certificate_not_yet_valid",
            ),
            (
                (leaf, self.old / "public-entry.key", ca),
                self.now,
                "tls_key_mismatch",
            ),
        ):
            with (
                self.subTest(code=code),
                self.assertRaisesRegex(tls.RotationError, "^" + code + "$"),
            ):
                tls.validate_leaf(*args, "peer", now=now)

    def test_native_rolls_back_pins_and_all_selectors_after_probe_failure(
        self,
    ):
        from search.operations.deployment import tls_reload

        tls_reload.initialize_native(self.managed, self.old)
        previous = {
            role: tls_reload.current(self.managed / role)
            for role in tls.NATIVE_PEERS
        }
        reloads = []
        probes = []

        def reload():
            reloads.append(
                (self.managed / "native-gateway" / tls.PEER_PINS).read_text()
            )

        def probe():
            probes.append(True)
            if len(probes) == 1:
                self.assertNotEqual(
                    previous["public-entry"],
                    tls_reload.current(self.managed / "public-entry"),
                )
                raise OSError

        with self.assertRaisesRegex(tls.RotationError, "^tls_reload_failed$"):
            tls_reload.rotate_native(self.managed, self.new, reload, probe)
        for role, selected in previous.items():
            self.assertEqual(tls_reload.current(self.managed / role), selected)
        old = tls.certificate_serial(self.old / "public-entry.pem")
        new = tls.certificate_serial(self.new / "public-entry.pem")
        self.assertIn(old + "|" + new, reloads[0])
        self.assertIn(old, reloads[-1])
        self.assertNotIn(new, reloads[-1])

    def test_native_restores_selectors_before_retrying_a_failed_reload(self):
        from search.operations.deployment import tls_reload

        tls_reload.initialize_native(self.managed, self.old)
        edge = self.managed / "public-edge"
        old = tls_reload.current(edge)

        def reload():
            if tls_reload.current(edge) != old:
                raise ValueError("nginx test rejected the candidate")

        with self.assertRaisesRegex(tls.RotationError, "^tls_reload_failed$"):
            tls_reload.rotate_native(
                self.managed, self.new, reload, lambda: None
            )
        self.assertEqual(tls_reload.current(edge), old)

    def test_native_wrong_ca_leaves_all_reload_callbacks_untouched(self):
        from search.operations.deployment import tls_reload

        tls_reload.initialize_native(self.managed, self.old)
        ca, foreign = self.root / "other-ca", self.root / "foreign"
        tls.create_ca(ca)
        tls.issue_generation(ca, foreign, tls.NATIVE_PEERS)
        with self.assertRaisesRegex(tls.RotationError, "^tls_ca_mismatch$"):
            tls_reload.rotate_native(
                self.managed, foreign, self.fail, self.fail
            )
