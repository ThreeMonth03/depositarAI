"""Issue and rotate local trust material without replacing live files."""

import stat
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from depositarai.operations.deployment import tls
from tests.support.public_entry_antibot import generation_files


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
                set(generation_files(*peers)),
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
