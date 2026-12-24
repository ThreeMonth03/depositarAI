"""Make the first catalog from a snapshot, without network and OpenSearch."""

import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from depositarai.catalog.embedding import MODEL_DIGEST
from depositarai.catalog.index_name import catalog_index
from depositarai.operations import cli, first_catalog
from depositarai.operations.catalog import access
from depositarai.operations.metadata_sync import source, sync
from tests.catalog.test_access import AccessClient
from tests.support.sealed_catalog_fixture import _record

SECRET = "5" * 64


class IndexClient(AccessClient):
    """Find a dataset by its ID too, if the index has it."""

    def __init__(self, datasets, *, index):
        super().__init__(len(datasets), index=index)
        self.datasets = datasets

    def query_user_response(self, method, path, credentials):
        status, body = super().query_user_response(method, path, credentials)
        query = (self.calls[-1][2] or {}).get("query", {})
        if status == 200 and "ids" in query:
            body["hits"]["hits"] = [
                {"_index": self.index, "_id": wanted}
                for wanted in query["ids"]["values"]
                if wanted in self.datasets
            ]
        return status, body


class FirstCatalogTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.checkout = self.root / "checkout"
        self.revision = self.commit("src/program.py", "print('fixture')\n")
        for name in ("code", "cache", "query"):
            (self.root / name).mkdir(mode=0o700)
        self.client = None
        records = [_record(number, f"set-{number}") for number in (1, 2)]
        self.datasets = [record["id"] for record in records]
        self.snapshot = self.root / "snapshot.jsonl"
        self.snapshot.write_text(
            "".join(json.dumps(record) + "\n" for record in records)
        )

    def commit(self, name, text):
        file = self.checkout / name
        file.parent.mkdir(parents=True)
        file.write_text(text)
        settings = ("user.name=Fixture", "user.email=fixture@example.test")
        git = ["git", "-C", self.checkout]
        for setting in (*settings, "commit.gpgsign=false"):
            git += ["-c", setting]
        for command in ("init -q --template=", "add .", "commit -qm Fixture"):
            subprocess.run([*git, *command.split()], check=True)
        return subprocess.check_output(
            [*git, "rev-parse", "HEAD"], text=True
        ).strip()

    def invoke(self, action, *arguments):
        out, err = io.StringIO(), io.StringIO()
        with (
            redirect_stdout(out),
            redirect_stderr(err),
            patch.object(
                first_catalog, "repository_root", return_value=self.checkout
            ),
        ):
            try:
                status = cli.main(["first-catalog", action, *arguments]) or 0
            except SystemExit as stopped:
                status = stopped.code
        return status, out.getvalue(), err.getvalue()

    def download(self, *, manifest=MODEL_DIGEST):
        def offline(target, *, force, retry_source):
            self.assertTrue(force and retry_source)
            return sync.sync(target, snapshot=self.snapshot)

        with patch.object(first_catalog, "sync", side_effect=offline) as copy:
            answer = self.invoke(
                "download",
                f"--code={self.root / 'code'}",
                f"--cache={self.root / 'cache'}",
                f"--embedding-manifest={manifest}",
            )
        return copy, *answer

    def create_user(self, result, bundle, *, key="key", **changes):
        """Run the second step with the result of a Job that succeeded."""
        values = result["identity"] | result["catalogStaging"]
        index = catalog_index(values["bundle"])
        stage = {
            "status": "vectors-complete",
            "index": index,
            "bundle_id": values["bundle"],
            "manifest_sha256": values["manifest"],
            "document_count": values["documentCount"],
            "write_block": True,
            "known_id_hit": True,
        } | changes
        (self.root / "stage.json").write_text(json.dumps(stage))
        (self.root / "ca").write_text("fixture CA")
        for name in ("admin", "key"):
            (self.root / name).write_text(SECRET)
            (self.root / name).chmod(0o600)
        self.client = self.client or IndexClient(self.datasets, index=index)
        with patch.object(
            first_catalog, "OpenSearchClient", return_value=self.client
        ) as connect:
            answer = self.invoke(
                "create-user",
                "192.0.2.7",
                f"--stage-result={self.root / 'stage.json'}",
                f"--bundle={bundle}",
                f"--ca={self.root / 'ca'}",
                f"--admin-password={self.root / 'admin'}",
                f"--api-key={self.root / key}",
                f"--folder={self.root / 'query'}",
            )
        return connect, *answer

    def downloaded(self):
        _, status, out, err = self.download()
        self.assertEqual(0, status, err)
        report = json.loads(out)
        return report["values"], report["bundle_path"]

    def test_the_new_user_searches_the_downloaded_catalog(self):
        values, bundle = self.downloaded()
        code = self.root / "code"
        archive = (code / ".source.tar").read_bytes()
        self.assertEqual(
            "print('fixture')\n", (code / "src/program.py").read_text()
        )
        self.assertEqual(
            {
                "sourceRevision": self.revision,
                "sourceArchiveSHA256": hashlib.sha256(archive).hexdigest(),
                "documentCount": 2,
                "vectorChunkCount": 2,
                "knownID": self.datasets[0],
            },
            values["catalogStaging"],
        )

        connect, status, out, err = self.create_user(values, bundle)
        self.assertEqual(0, status, err)
        connect.assert_called_once_with("192.0.2.7", b"fixture CA", SECRET)
        proof = json.loads(out)
        self.assertEqual(
            (True, True), (proof["created"], proof["known_id_hit"])
        )
        self.assertNotIn(self.client.password, out + err)
        folder = self.root / "query"
        binding = json.loads((folder / access.BINDING_NAME).read_text())
        self.assertEqual(proof["binding"], binding)

        _, status, out, _ = self.create_user(values, bundle)
        self.assertEqual((0, False), (status, json.loads(out)["created"]))

    def test_a_wrong_input_stops_before_anything_is_written(self):
        self.assert_no_download(
            "catalog embedding identity is invalid", manifest="bad"
        )
        (self.root / "cache").chmod(0o755)
        self.assert_no_download("private_io_directory_unsafe")
        (self.root / "cache").chmod(0o700)
        (self.checkout / "src/new.py").touch()
        self.assert_no_download("product_source_dirty")
        self.assertEqual([], list((self.root / "code").iterdir()))

    def test_refuses_a_folder_with_other_code(self):
        (self.root / "code/other.py").touch()
        self.assert_no_download("the folder for the code has other files")

    def test_the_download_can_run_again(self):
        self.assertEqual(self.downloaded(), self.downloaded())

    def assert_no_download(self, reason, **options):
        copy, status, out, err = self.download(**options)
        self.assertEqual((1, ""), (status, out))
        self.assertIn(f"download failed: {reason}", err)
        copy.assert_not_called()

    def test_says_why_the_download_failed(self):
        error = source.MetadataSourceError(
            "fixture", code="source_snapshot_limit"
        )
        with patch.object(sync, "sync", side_effect=error):
            _, status, _, err = self.download()
        self.assertEqual(1, status)
        self.assertIn("The source snapshot exceeded a dataset limit.", err)

    def test_no_user_for_an_unfinished_index_or_with_a_damaged_key(self):
        values, bundle = self.downloaded()
        for changes in (
            {"status": "checkpoint"},
            {"write_block": False},
            {"write_block": 1},
            {"known_id_hit": None},
            {"document_count": 3},
            {"index": catalog_index("0" * 64)},
            {"manifest_sha256": "0" * 64},
            {"key": "ca"},
        ):
            with self.subTest(changes=changes):
                connect, status, out, err = self.create_user(
                    values, bundle, **changes
                )
                self.assertEqual((1, ""), (status, out))
                self.assertIn("create-user failed: ", err)
                connect.assert_not_called()

    def test_refuses_a_user_that_does_not_find_the_known_dataset(self):
        values, bundle = self.downloaded()
        self.datasets[0] = "another"
        _, status, out, err = self.create_user(values, bundle)
        self.assertEqual((1, ""), (status, out))
        self.assertIn("the new user can't find a known dataset", err)

    def test_starts_again_after_a_half_finished_user(self):
        values, bundle = self.downloaded()
        self.client = IndexClient(
            self.datasets, index=catalog_index(values["identity"]["bundle"])
        )
        for kind in access.KINDS:
            with self.subTest(kind=kind):
                self.client.fail_put = kind
                _, status, _, err = self.create_user(values, bundle)
                self.assertEqual(1, status)
                self.assertIn("catalog_access_provision_failed", err)
        self.client.fail_put = None
        _, status, out, err = self.create_user(values, bundle)
        self.assertEqual((0, True), (status, json.loads(out)["created"]), err)
        secret = self.root / "query" / access.SECRET_NAME
        self.assertEqual(self.client.password, secret.read_text().strip())


if __name__ == "__main__":
    unittest.main()
