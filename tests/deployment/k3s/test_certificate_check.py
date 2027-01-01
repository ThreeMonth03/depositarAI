"""Exercise index TLS generation and gates with throwaway certificates."""

import base64
import json
import ssl
import subprocess
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address
from unittest.mock import Mock, call

import pytest

from depositarai.operations import cli
from depositarai.operations.deployment import certificate_check, opensearch_tls
from depositarai.operations.deployment.refresh import preflight as refresh
from depositarai.operations.deployment.release import preflight
from depositarai.operations.shared import openssl

DNS = "index.depositarai.test"
LOOPBACK = str(IPv4Address(0x7F000001))


@pytest.fixture
def ca(tmp_path):
    path = tmp_path / "ca"
    opensearch_tls.create_ca(path)
    return path


def test_issue_and_inspect(ca, tmp_path, capsys):
    node = tmp_path / "node"
    assert (
        cli.main(
            [
                "index-tls",
                "issue-node",
                str(ca),
                str(node),
                "--dns-name",
                DNS,
                "--loopback-ip",
                LOOPBACK,
            ]
        )
        == 0
    )
    assert not capsys.readouterr().out
    assert node.stat().st_mode & 0o777 == 0o700
    assert {
        file.name: file.stat().st_mode & 0o777 for file in node.iterdir()
    } == {opensearch_tls.NODE_CERT: 0o600, opensearch_tls.NODE_KEY: 0o600}
    assert all(file.stat().st_mode & 0o777 == 0o600 for file in ca.iterdir())
    leaf, root = node / opensearch_tls.NODE_CERT, ca / opensearch_tls.CA_CERT
    for purpose in ("sslserver", "sslclient"):
        openssl.run("verify", "-CAfile", root, "-purpose", purpose, leaf)
    openssl.run("verify", "-CAfile", root, "-verify_ip", LOOPBACK, leaf)
    details = openssl.run("x509", "-in", leaf, "-noout", "-text")
    assert b"Public-Key: (2048 bit)" in details
    assert b"Digital Signature, Key Encipherment" in details
    subject = openssl.run(
        "x509", "-in", leaf, "-noout", "-subject", "-nameopt", "RFC2253"
    )
    assert b"OU=Search,O=depositar,C=TW" in subject
    dates = [
        (item, openssl.run("x509", "-in", item, "-noout", "-startdate"))
        for item in (leaf, root)
    ]
    for (item, text), days in zip(dates, (365, 3650), strict=True):
        start = ssl.cert_time_to_seconds(text.decode().strip()[10:])
        lifetime = openssl.expiry(item.read_bytes()) - datetime.fromtimestamp(
            start, timezone.utc
        )
        # OpenSSL reads the clock once for each of the two dates.
        assert round(lifetime / timedelta(days=1)) == days


def test_a_node_certificate_never_ends_after_its_ca(tmp_path, monkeypatch):
    monkeypatch.setattr(opensearch_tls, "CA_DAYS", 364)
    ca, node = tmp_path / "ca", tmp_path / "node"
    opensearch_tls.create_ca(ca)
    with pytest.raises(ValueError, match="issuer_expires_before_node"):
        opensearch_tls.issue_node(ca, node, dns_name=DNS, loopback_ip=LOOPBACK)
    assert not node.exists()


def as_secret(**data):
    return {
        "kind": "Secret",
        "metadata": {"name": "fixture-index-tls"},
        "data": {
            key: base64.b64encode(value).decode("ascii")
            for key, value in data.items()
        },
    }


def test_bundle_and_expiry(ca, tmp_path, capsys):
    new = tmp_path / "new"
    opensearch_tls.create_ca(new)
    old_root, new_root = (
        ca / opensearch_tls.CA_CERT,
        new / opensearch_tls.CA_CERT,
    )
    bundle = tmp_path / "bundle.pem"
    opensearch_tls.build_bundle(old_root, new_root, bundle)
    assert bundle.read_bytes() == old_root.read_bytes() + new_root.read_bytes()
    assert bundle.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        opensearch_tls.build_bundle(old_root, new_root, bundle)
    with pytest.raises(ValueError, match="duplicate_root"):
        opensearch_tls.build_bundle(old_root, old_root, tmp_path / "duplicate")
    assert cli.main(["index-tls", "expiry", str(bundle)]) == 0
    assert [
        row["certificate"] for row in json.loads(capsys.readouterr().out)
    ] == [1, 2]
    source = tmp_path / "secret.json"
    source.write_text(
        json.dumps(
            as_secret(
                **{
                    "root-ca.pem": bundle.read_bytes(),
                    "root-ca-key.pem": (
                        ca / opensearch_tls.CA_KEY
                    ).read_bytes(),
                }
            )
        )
    )
    assert cli.main(["index-tls", "expiry", str(source), "--secret-json"]) == 0
    report = capsys.readouterr().out
    assert "BEGIN" not in report and "root-ca-key.pem" not in report
    assert {row["key"] for row in json.loads(report)} == {"root-ca.pem"}


ISSUE = "issue-node ca new --dns-name index --loopback-ip ::1"


@pytest.mark.parametrize(
    ("arguments", "cause"),
    [
        ("create-ca ca", "directory: expected a new folder"),
        (ISSUE.replace("::1", "192.0.2.1"), "--loopback-ip: expected"),
        (ISSUE.replace("::1", "PRIVATE"), "--loopback-ip: expected"),
        (ISSUE.replace("index", "PRIVATE"), "--dns-name: expected"),
        (ISSUE.replace("ca", "missing"), "ca: expected your folder"),
        (ISSUE.replace("new", "ca"), "directory: expected a new folder"),
        ("bundle ca/node.pem ca/root-ca.pem new", "old: expected the root-ca"),
        ("bundle ca/root-ca.pem missing new", "new: expected the root-ca"),
        ("bundle ca/root-ca.pem ca/root-ca.pem ca", "output: expected a new"),
        (
            "bundle ca/root-ca.pem ca/root-ca.pem new",
            "index_tls_duplicate_root",
        ),
        ("expiry missing", "input: expected PEM"),
    ],
)
def test_a_failure_names_the_wrong_argument(
    ca, tmp_path, capsys, arguments, cause
):
    action, *others = arguments.split()
    files = {"ca", "new", "missing"}
    paths = [
        str(tmp_path / item) if item.split("/")[0] in files else item
        for item in others
    ]
    assert cli.main(["index-tls", action, *paths]) == 1
    code, line = capsys.readouterr().err.splitlines()
    assert code == "index_tls_failed"
    assert line.startswith(cause)
    assert "PRIVATE" not in line and str(tmp_path) not in line


def test_without_openssl_no_argument_is_blamed(ca, capsys, monkeypatch):
    monkeypatch.setenv("PATH", "")
    root = str(ca / opensearch_tls.CA_CERT)
    assert cli.main(["index-tls", "bundle", root, root, "new"]) == 1
    assert capsys.readouterr().err == (
        "index_tls_failed\nopenssl isn't on your PATH\n"
    )


def pod():
    return {
        "kind": "Pod",
        "status": {"phase": "Running"},
        "spec": {
            "containers": [
                {
                    "volumeMounts": [
                        {"name": "catalog-tls", "subPath": "root-ca.pem"}
                    ]
                }
            ],
            "volumes": [
                {
                    "name": "catalog-tls",
                    "secret": {"secretName": "fixture-index-tls"},
                }
            ],
        },
    }


@pytest.mark.parametrize(
    ("remaining", "state", "code"),
    [
        (timedelta(days=30, seconds=1), "ready", None),
        (timedelta(days=30), "ready", "certificate_warning"),
        (timedelta(days=14, seconds=1), "ready", "certificate_warning"),
        (timedelta(days=14), "blocked", "certificate_refused"),
        (timedelta(days=-1), "blocked", "certificate_refused"),
    ],
)
def test_expiry_boundaries(ca, remaining, state, code):
    pem = (ca / opensearch_tls.CA_CERT).read_bytes()
    get = Mock(
        return_value=as_secret(
            **{
                "root-ca.pem": pem + pem,
                "unmounted.crt": b"invalid",
            }
        )
    )
    workload = pod()
    report = certificate_check.inspect(
        [workload, workload], get, now=openssl.expiry(pem) - remaining
    )
    get.assert_called_once_with("fixture-index-tls")
    assert report["status"] == state
    assert [row["code"] for row in report["findings"]] == (
        [code, code] if code else []
    )
    assert all(row["key"] == "root-ca.pem" for row in report["findings"])


def test_unreadable_secret_names_mounted_keys():
    get = Mock(side_effect=OSError("sensitive diagnostic"))
    report = certificate_check.inspect([pod()], get)
    assert report["findings"] == [
        {
            "code": "secret_unavailable",
            "secret": "fixture-index-tls",
            "key": "root-ca.pem",
        }
    ]


def test_missing_certificate_blocks_the_release():
    get = Mock(return_value=as_secret(**{"other.pem": b"not mounted"}))
    report = certificate_check.inspect([pod()], get)
    assert report["status"] == "blocked"
    assert report["findings"] == [
        {
            "code": "certificate_input_invalid",
            "secret": "fixture-index-tls",
            "key": "root-ca.pem",
        }
    ]


def test_release_preflight(ca, tmp_path, monkeypatch, capsys):
    pem = (ca / opensearch_tls.CA_CERT).read_bytes()
    spec = pod()["spec"]
    spec["containers"][0]["volumeMounts"] = [{"name": "catalog-tls"}]
    spec["volumes"][0]["secret"]["items"] = [
        {"key": "root-ca.pem", "path": "trust.pem"},
        {"key": "password", "path": "password"},
    ]
    doc = {
        "kind": "Job",
        "metadata": {"namespace": "fixture"},
        "spec": {"template": {"spec": spec}},
    }
    path = tmp_path / "render.yaml"
    path.write_text(json.dumps(doc))
    result = Mock()
    kubectl = Mock(return_value=result)
    original = subprocess.run

    def execute(argv, **kwargs):
        if argv[0] == "kubectl" and "roles" in argv:
            raise AssertionError("No monitoring Role on this site")
        return (
            kubectl(argv, **kwargs)
            if argv[0] == "kubectl"
            else original(argv, **kwargs)
        )

    monkeypatch.setattr(preflight.subprocess, "run", execute)
    args = [
        "--release-tls",
        str(path),
        "--kubeconfig",
        "fixture",
        "--namespace",
        "fixture",
    ]
    result.stdout = json.dumps(as_secret(**{"root-ca.pem": pem})).encode()
    assert preflight.main(args) == 0
    assert json.loads(capsys.readouterr().out)["code"] == "ok"
    for certificate, status in ((pem, 0), (b"fixture broken cert", 1)):
        secret = as_secret(**{"root-ca.pem": certificate})
        secret["data"]["password"] = "%%%"
        result.stdout = json.dumps(secret).encode()
        assert preflight.main(args) == status
        report = json.loads(capsys.readouterr().out)
        if status:
            assert report["findings"][0]["secret"] == "fixture-index-tls"
            assert report["findings"][0]["key"] == "root-ca.pem"
    assert kubectl.call_args.args[0][-4:] == [
        "secret",
        "fixture-index-tls",
        "-o",
        "json",
    ]


def test_release_skips_credential_only_mounts_and_decoding(ca):
    pem = (ca / opensearch_tls.CA_CERT).read_bytes()
    workload = pod()
    spec = workload["spec"]
    spec["containers"][0]["volumeMounts"] = [
        {"name": "catalog-tls"},
        {"name": "credentials", "subPath": "password"},
        {"name": "private-key", "subPath": "node-key.pem"},
        {"name": "projected-credentials"},
    ]
    for volume in ("credentials", "private-key"):
        spec["volumes"].append(
            {"name": volume, "secret": {"secretName": "fixture-" + volume}}
        )
    spec["volumes"].append(
        {
            "name": "projected-credentials",
            "projected": {
                "sources": [
                    {
                        "secret": {
                            "name": "fixture-projected-credentials",
                            "items": [{"key": "token", "path": "token"}],
                        }
                    }
                ]
            },
        }
    )
    secret = as_secret(**{"root-ca.pem": pem, "leaf.CER": pem})
    secret["data"].update({"password": "%%%", "node-key.pem": "%%%"})
    get = Mock(return_value=secret)
    report = certificate_check.inspect(
        [workload],
        get,
        now=openssl.expiry(pem) - timedelta(days=30),
    )
    assert report["code"] == "k3s_certificate_preflight_warning"
    get.assert_called_once_with("fixture-index-tls")
    assert report["status"] == "ready"
    assert [row["key"] for row in report["findings"]] == [
        "leaf.CER",
        "root-ca.pem",
    ]


def test_refresh_checks_all_ca_and_served_certificates(
    ca, tmp_path, monkeypatch
):
    long = (ca / opensearch_tls.CA_CERT).read_bytes()
    short = tmp_path / "short"
    monkeypatch.setattr(opensearch_tls, "CA_DAYS", 14)
    opensearch_tls.create_ca(short)
    expiring = (short / opensearch_tls.CA_CERT).read_bytes()
    trust = tmp_path / "roots.pem"
    bundle = b"# Managed CA bundle\n" + long + expiring
    trust.write_bytes(bundle)
    password = tmp_path / "password"
    password.write_text("a" * 64)
    password.chmod(0o600)
    cfg = {"ca": str(trust), "admin_password": str(password)}
    cluster = Mock(spec=["peer", "deadline"], deadline=1)
    cluster.peer.return_value = DNS
    factory = Mock()
    client = factory.return_value
    client.peer_certificates.return_value = [
        ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))
        for pem in (expiring, long)
    ]
    monkeypatch.setattr(refresh, "OpenSearchClient", factory)

    with pytest.raises(certificate_check.CertificateRefusalError) as error:
        refresh.check_refresh_tls(cluster, cfg)
    factory.assert_called_once_with(DNS, bundle, "a" * 64, deadline=1)
    assert cluster.mock_calls == [call.peer("opensearch-search")]
    client.peer_certificates.assert_called_once_with()
    assert error.value.report == {
        "status": "blocked",
        "code": "k3s_certificate_preflight_blocked",
        "findings": [
            {
                "source": source,
                "code": "certificate_refused",
                "certificate": ordinal,
                "expires_at": openssl.expiry(expiring).isoformat(),
            }
            for source, ordinal in (("ca", 2), ("index", 1))
        ],
    }


def test_refresh_report_preserves_ca_warning_if_handshake_fails(ca):
    pem = (ca / opensearch_tls.CA_CERT).read_bytes()
    report = certificate_check.inspect_refresh(
        pem,
        Mock(side_effect=ssl.SSLCertVerificationError("private endpoint")),
        now=openssl.expiry(pem) - timedelta(days=30),
    )
    assert report["status"] == "blocked"
    assert report["findings"] == [
        {
            "source": "ca",
            "code": "certificate_warning",
            "certificate": 1,
            "expires_at": openssl.expiry(pem).isoformat(),
        },
        {"source": "index", "code": "certificate_chain_unavailable"},
    ]
