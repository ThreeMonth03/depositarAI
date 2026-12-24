"""Make the first catalog of a site. Later ones come from the refresh.

Before the Job builds the index, `download` copies the metadata. When the
index is complete, `create-user` creates the user with which the search API
reads it.
"""

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path

from depositarai import private_io
from depositarai.catalog import codec
from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.embedding import CATALOG_MANIFEST
from depositarai.catalog.errors import CatalogError
from depositarai.catalog.index_name import catalog_index
from depositarai.operations.catalog import access, projection
from depositarai.operations.catalog.chunks import embedding_identity, split
from depositarai.operations.catalog.transport import OpenSearchClient
from depositarai.operations.metadata_sync.storage import CatalogTarget
from depositarai.operations.metadata_sync.sync import (
    known_failure_diagnostic,
    sync,
)
from depositarai.operations.shared import source_identity
from depositarai.operations.shared.paths import repository_root
from depositarai.secrets import read_secret
from depositarai.serialization import strict_json


def download(options):
    """Copy the code and the metadata for the Job that builds the index.

    Returns the folder of the metadata and the values for the chart. Nothing is
    written or requested before all inputs are checked.
    """
    revision = source_identity.require_clean_revision(repository_root())
    identity = embedding_identity(
        {CATALOG_MANIFEST: options.embedding_manifest}
    )
    # Only for its check: the catalog stores the digest of the model.
    codec.gzip_embedding_field(identity)
    for folder in (options.code, options.cache):
        os.close(private_io.open_directory(folder))
    archive = _copy_code(revision, options.code)
    report = sync(
        CatalogTarget(options.cache, RECIPE_VERSION, identity),
        force=True,
        retry_source=True,
    )
    bundle = CatalogBundle.load(
        Path(report["bundle_path"]),
        expected_manifest_sha256=report["manifest_sha256"],
    )
    return {
        "bundle_path": report["bundle_path"],
        "values": {
            "identity": {
                "bundle": bundle.bundle_id,
                "manifest": bundle.manifest_sha256,
            },
            "catalogStaging": {
                "sourceRevision": revision,
                "sourceArchiveSHA256": archive,
                "documentCount": len(bundle.documents),
                "vectorChunkCount": sum(
                    len(split(row["content"])) for row in bundle.documents
                ),
                "knownID": bundle.documents[0]["dataset_id"],
            },
        },
    }


def _copy_code(revision, folder):
    """Unpack this commit, and return the digest of the archive beside it."""
    archive = folder / ".source.tar"
    for command in (
        ["git", "archive", f"--output={archive}", revision],
        ["tar", "-xf", archive, "-C", folder],
    ):
        subprocess.run(command, cwd=repository_root(), check=True)
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if not source_identity.verify_archive_revision(folder, revision, digest):
        raise ValueError("the folder for the code has other files too")
    return digest


def create_user(options):
    """Let a new user search the finished index, and do nothing else.

    The caller makes sure that nobody else writes to the index or the folder.
    The folder gets the password and the binding for the search API. If it
    has both already, this only checks everything again. If it has only the
    password, an earlier try broke off, and this starts from the beginning.
    """
    # The API key goes into the same Secret as the new password. Find out that
    # it is damaged while there is no user yet.
    read_secret(options.api_key)
    stage = strict_json(options.stage_result.read_bytes())
    bundle = CatalogBundle.load(
        options.bundle, expected_manifest_sha256=stage.get("manifest_sha256")
    )
    index = catalog_index(bundle.bundle_id)
    finished = {
        "status": "vectors-complete",
        "index": index,
        "bundle_id": bundle.bundle_id,
        "document_count": len(bundle.documents),
        "write_block": True,
        "known_id_hit": True,
    }
    if not projection.same_json(
        {key: stage.get(key) for key in finished}, finished
    ):
        raise ValueError("the Job did not finish this catalog")

    client = OpenSearchClient(
        options.peer,
        options.ca.read_bytes(),
        read_secret(options.admin_password),
    )
    secret = options.folder / access.SECRET_NAME
    if secret.exists() and not (options.folder / access.BINDING_NAME).exists():
        access.remove_user(client, index)
        secret.unlink()
    proof = access.provision_access(client, bundle, index, options.folder)
    known_id = bundle.documents[0]["dataset_id"]
    status, result = projection.request(
        client,
        "POST",
        f"/{index}/_search",
        {
            "size": 1,
            "_source": False,
            "query": {"ids": {"values": [known_id]}},
        },
        username=proof["binding"]["username"],
        password=read_secret(secret),
    )
    found = []
    if status == 200 and result and not result["timed_out"]:
        found = [(hit["_index"], hit["_id"]) for hit in result["hits"]["hits"]]
    if found != [(index, known_id)]:
        raise ValueError("the new user can't find a known dataset")
    projection.require_complete_shards(result)
    return {**proof, "known_id_hit": True}


def _action(actions, function, description, files):
    name = function.__name__.replace("_", "-")
    parser = actions.add_parser(name, help=description)
    parser.set_defaults(run=function)
    for option, meaning in files.items():
        parser.add_argument(
            f"--{option}", type=Path, required=True, help=meaning
        )
    return parser


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    _action(
        actions,
        download,
        "copy code and metadata and print the values for the chart",
        {
            "code": "empty private folder for the code of the Job",
            "cache": "empty private folder for the copy",
        },
    ).add_argument(
        "--embedding-manifest",
        required=True,
        help="identity.embeddingManifest of the site",
    )
    _action(
        actions,
        create_user,
        "create the read-only user of the search API",
        {
            "stage-result": "what the Job that built the index printed",
            "bundle": "the folder bundle_path of the download",
            "ca": "root-ca.pem of the index",
            "admin-password": "file with the administrator's password",
            "api-key": "file with the key of the search API",
            "folder": "private folder for the password and the binding",
        },
    ).add_argument("peer", help="IP address of the Pod of OpenSearch")

    options = parser.parse_args()
    try:
        result = options.run(options)
    except (
        OSError,
        ValueError,
        CatalogError,
        subprocess.CalledProcessError,
    ) as error:
        known = known_failure_diagnostic(error)
        reason = known.get("error_description", error)
        parser.exit(1, f"{options.action} failed: {reason}\n")
    print(json.dumps(result))
