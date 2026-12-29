"""Read the journal and verify the serving catalog and its certificates."""

import time
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog.errors import BundleError
from depositarai.catalog.index_name import catalog_index
from depositarai.operations.catalog.transport import (
    MAX_CA_BYTES,
    OpenSearchClient,
)
from depositarai.operations.deployment import certificate_check, opensearch_tls
from depositarai.operations.metadata_sync.storage import Baseline
from depositarai.secrets import read_secret

from . import reader
from . import status as refresh_status
from .cluster import (
    Cluster,
    check,
)
from .record import (
    API,
    first_state,
    read_record,
    require_clear_journal,
    require_current,
)


def catalog_index_name(release: Mapping[str, Any]):
    return catalog_index(release["bundle_id"], release.get("generation"))


def load_catalog(release: Mapping[str, Any]):
    """Identify a missing catalog at the read, not by the stage alone."""
    try:
        return Baseline(Path(release["bundle_path"]), release["manifest"])
    except FileNotFoundError as error:
        raise BundleError("k3s_refresh_catalog_unreadable") from error


def admin(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    peer: str,
    *,
    ca_pem: bytes | None = None,
    **options: Any,
):
    return OpenSearchClient(
        peer,
        Path(cfg["ca"]).read_bytes() if ca_pem is None else ca_pem,
        read_secret(Path(cfg["admin_password"])),
        deadline=cluster.deadline,
        **options,
    )


def read_state(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    fd: int,
):
    """Return the journal and whether it was just inferred from the site."""
    try:
        state = read_record(fd)
    except FileNotFoundError:
        return first_state(cfg["seed"], cluster.get("service", API)), True
    if "pending" not in state:
        state["catalog_switch"] = require_current(
            state, cluster.get("service", API)
        )
    return state, False


def check_refresh_tls(cluster: Cluster, cfg: Mapping[str, Any]):
    """Check the local CA bundle and the index's presented certificates."""
    ca_pem = opensearch_tls.read_bounded(Path(cfg["ca"]), MAX_CA_BYTES)
    client = admin(
        cluster, cfg, cluster.peer("opensearch-search"), ca_pem=ca_pem
    )
    report = certificate_check.inspect_refresh(
        ca_pem, client.peer_certificates
    )
    if report["status"] == "blocked":
        raise certificate_check.CertificateRefusalError(report)
    return client, report


def verify_index(client: OpenSearchClient, release: Mapping[str, Any]):
    status, _ = client.request(
        "GET", f"/{catalog_index_name(release)}/_mapping"
    )
    check(status == 200)


def run_preflight(cfg: Mapping[str, Any], progress: refresh_status.Progress):
    """Verify refresh TLS, the routed API and index mapping read-only."""
    progress.stage = "initialize"
    # Without a refresh, install leaves out the CA and the index password.
    if "embedding" not in cfg:
        return {"status": "failed", "reason": "refresh_disabled"}
    reader.limits(cfg)
    with private_io.locked_directory(Path(cfg["root"])) as fd:
        cluster = Cluster(cfg, time.monotonic() + 120)
        progress.stage = "certificates"
        client, report = check_refresh_tls(cluster, cfg)
        progress.stage = "verify_active"
        state, _ = read_state(cluster, cfg, fd)
        require_clear_journal(state)
        active = state["active"]
        cluster.verify_route(active, state["service_uid"])
        progress.stage = "verify_refresh_ca"
        index = catalog_index_name(active)
        verify_index(client, active)
        day = active.get("catalog_day")
        return {
            **report,
            "live": {
                "slot": active["slot"],
                "revision": active["revision"],
                "catalog_day": date.fromisoformat(day).isoformat()
                if day
                else None,
                "index": index,
            },
            "last_refresh": refresh_status.last_refresh(state),
        }
