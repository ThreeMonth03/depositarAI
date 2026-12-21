"""Exercise the rendered k3s office hops with native nginx and njs."""

import http.client
import os
import socket
import ssl
import subprocess
import time
from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
from pathlib import Path
from shutil import copyfile

import pytest

from search.operations.deployment import (
    edge_tls_assets,
    k3s_assets,
    office_edge_config,
    tls,
)
from search.operations.image_recipes import NGINX_BASE

pytestmark = [pytest.mark.web, pytest.mark.oss_policy_runtime]

ROOT = Path(__file__).resolve().parents[3]
OFFICE_HOST = "office.example.test"
ORIGIN_HOST = "origin.example.test"
PUBLIC_ORIGIN = f"https://{OFFICE_HOST}"
CLIENT_IP = "127.0.0.3"
ORIGIN_POD_IP = "127.0.0.2"
LOOPBACK = "127.0.0.1"


def reserve_ports():
    with ExitStack() as stack:
        addresses = []
        for _ in range(5):
            sock = stack.enter_context(socket.socket())
            sock.bind((LOOPBACK, 0))
            addresses.append(sock.getsockname()[1])
        return addresses


def local_config(directory, config, module, port):
    return (
        config.replace("/tmp/", f"{directory}/")
        .replace("listen 8443 ", f"listen {LOOPBACK}:{port} ")
        .replace("/usr/lib/nginx/modules/ngx_http_js_module.so", module)
        .replace("/run/edge-tls/", f"{directory}/")
        .replace("/run/secrets/local-tls/", f"{directory}/")
        .replace("/etc/nginx/", f"{directory}/")
    )


@contextmanager
def running_proxy(launcher, directory, config, port):
    path = directory / "nginx.conf"
    path.write_text(config)
    command = [
        *launcher,
        "-p",
        str(directory),
        "-c",
        str(path),
        "-e",
        "stderr",
    ]
    subprocess.run([*command, "-t"], check=True, timeout=5)
    with (
        (directory / "nginx.stderr").open("w+") as log,
        subprocess.Popen(
            [*command, "-g", "daemon off;"], stderr=log
        ) as process,
    ):
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    with socket.create_connection((LOOPBACK, port), 0.25):
                        break
                except ConnectionRefusedError:
                    time.sleep(0.05)
            else:
                log.seek(0)
                raise AssertionError(log.read())
            yield
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


def render_edge(certs, edge_dir, edge_port, hop_port, gateway_port):
    edge_dir.mkdir()
    for key, source in {
        "public-edge.pem": certs / "vm/client.crt",
        "public-edge.key": certs / "vm/client.key",
        "public-entry.pem": certs / "origin/server.crt",
        "ca.pem": certs / "ca/origin.crt",
        "public-edge-hop.pem": certs / "hop/public-edge-hop.pem",
        "public-edge-hop.key": certs / "hop/public-edge-hop.key",
        "office-hop-ca.pem": certs / "hop/ca.pem",
    }.items():
        (edge_dir / key).symlink_to(source)
    vm_cert = (certs / "vm/client.crt").read_text()
    assets = k3s_assets.render(
        k3s_assets.K3sEntryPolicy(PUBLIC_ORIGIN, edge_dir),
        dns_service_ip=LOOPBACK,
        internal_cidrs=[f"{ORIGIN_POD_IP}/32"],
        office_peer=LOOPBACK,
        client_fingerprints=[
            sha256(ssl.PEM_cert_to_DER_cert(vm_cert)).hexdigest()
        ],
    )
    entry = assets["entrySettings"]
    for name in ("antibot-errors.conf", "antibot-request.js", "abuse.js"):
        (edge_dir / name).write_text(entry[name])
    # Terminate the real edge's authenticated gateway hop at a test echo.
    material = Path("..") / certs.name
    echo = f"""
    server {{
        listen {LOOPBACK}:{gateway_port} ssl;
        ssl_certificate {material}/origin/server.crt;
        ssl_certificate_key {material}/origin/server.key;
        ssl_client_certificate {material}/ca/vm.crt;
        ssl_verify_client on;
        return 200 "$http_x_real_ip|$http_x_forwarded_for|$http_forwarded";
    }}
}}
"""
    config = (
        entry["antibot-nginx.conf"]
        .replace("listen 8080;", f"listen {LOOPBACK}:{edge_port};")
        .replace(
            f"listen {k3s_assets.OFFICE_EDGE_PORT} ssl;",
            f"listen {LOOPBACK}:{hop_port} ssl;",
        )
        .replace("127.0.0.1:9443", f"{LOOPBACK}:{gateway_port}")
        .replace(
            "proxy_ssl_name public-entry;", f"proxy_ssl_name {ORIGIN_HOST};"
        )
    )
    origin = assets["officeOriginSettings"]
    (certs / "origin/client-fingerprint.js").write_text(
        origin["client-fingerprint.js"]
    )
    return config.rstrip().removesuffix("}") + echo, origin["nginx.conf"]


def render_vm(directory: Path, origin_port: int) -> str:
    config = office_edge_config.render_vm(
        PUBLIC_ORIGIN,
        ORIGIN_HOST,
        LOOPBACK,
        origin_port,
        client_cidrs=(f"{CLIENT_IP}/32",),
    )
    # The container mounts only the fixture tree. Use the same files that the
    # office VM mounts, with their contents available inside the fixture.
    for name in ("vm-maintenance.js", edge_tls_assets.ABUSE_SCRIPT):
        copyfile(edge_tls_assets.ASSETS / name, directory / name)
    return config.decode()


def send_request(connection, expected=200):
    with closing(connection):
        connection.request(
            "GET",
            "/healthz",
            headers={
                "Host": OFFICE_HOST,
                "X-Real-IP": "192.0.2.9",
                "X-Forwarded-For": "192.0.2.8",
                "Forwarded": "for=192.0.2.7",
            },
        )
        response = connection.getresponse()
        body = response.read().decode()
        assert response.status == expected, (response.status, body)
        return body


def nginx_launcher(tmp_path):
    module = "/usr/lib/nginx/modules/ngx_http_js_module.so"
    if os.environ.get("DEPOSITAR_TEST_NGINX_CONTAINER") == "1":
        return [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network=host",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--volume",
            f"{tmp_path}:{tmp_path}",
            "--entrypoint",
            "nginx",
            NGINX_BASE,
        ], module
    binary = os.environ.get("DEPOSITAR_TEST_NGINX")
    module = os.environ.get("DEPOSITAR_TEST_NJS_MODULE")
    if not (binary and module):
        pytest.skip("Set DEPOSITAR_TEST_NGINX and DEPOSITAR_TEST_NJS_MODULE")
    return [binary], module


def issue_certificates(certs):
    subprocess.run(
        [
            "bash",
            str(ROOT / "scripts/generate-edge-tls-test-certs.sh"),
            str(certs),
            OFFICE_HOST,
            ORIGIN_HOST,
        ],
        check=True,
        timeout=15,
    )
    ca = certs / "hop-ca"
    tls.create_ca(ca)
    tls.issue_generation(ca, certs / "hop", tls.OFFICE_HOP_PEERS)
    for name in ("office-origin-hop.pem", "office-origin-hop.key"):
        (certs / "origin" / name).symlink_to(certs / "hop" / name)
    (certs / "origin/office-hop-ca.pem").symlink_to(certs / "hop/ca.pem")


def test_k3s_office_preserves_client_address(tmp_path):
    launcher, module = nginx_launcher(tmp_path)
    vm_port, origin_port, edge_port, hop_port, gateway_port = reserve_ports()
    certs = tmp_path / "tls"
    issue_certificates(certs)
    edge_dir = tmp_path / "edge"
    edge, origin = render_edge(
        certs, edge_dir, edge_port, hop_port, gateway_port
    )
    vm_dir = certs / "vm"
    vm = render_vm(vm_dir, origin_port)
    # Use loopback only for transport in the fixture, with a distinct source
    # address for the origin Pod and the origin's Service hop.
    service = f"{k3s_assets.OFFICE_EDGE_SERVICE}:{k3s_assets.OFFICE_EDGE_PORT}"
    assert f"set $office_edge {service};" in origin
    origin = origin.replace(
        f"set $office_edge {service};",
        f"proxy_bind {ORIGIN_POD_IP}; set $office_edge {LOOPBACK}:{hop_port};",
    )
    context = ssl.create_default_context(cafile=str(certs / "ca/office.crt"))
    context.check_hostname = False
    with ExitStack() as stack:
        for directory, config, port in (
            (edge_dir, edge, edge_port),
            (certs / "origin", origin, origin_port),
            (vm_dir, vm, vm_port),
        ):
            stack.enter_context(
                running_proxy(
                    launcher,
                    directory,
                    local_config(directory, config, module, port),
                    port,
                )
            )
        assert (
            send_request(
                http.client.HTTPSConnection(
                    LOOPBACK,
                    vm_port,
                    context=context,
                    timeout=5,
                    source_address=(CLIENT_IP, 0),
                )
            )
            == f"{CLIENT_IP}||"
        )
        assert_hop_boundary(certs, edge_port, hop_port)


def assert_hop_boundary(certs, edge_port, hop_port):
    hop = ssl.create_default_context(cafile=str(certs / "hop/ca.pem"))
    hop.check_hostname = False
    for certificate in (None, "vm/client"):
        if certificate:
            hop.load_cert_chain(
                certs / f"{certificate}.crt", certs / f"{certificate}.key"
            )
        send_request(
            http.client.HTTPSConnection(
                LOOPBACK,
                hop_port,
                context=hop,
                timeout=5,
                source_address=(ORIGIN_POD_IP, 0),
            ),
            expected=400,
        )
    assert (
        send_request(
            http.client.HTTPConnection(
                LOOPBACK,
                edge_port,
                timeout=5,
                source_address=(ORIGIN_POD_IP, 0),
            )
        )
        == f"{ORIGIN_POD_IP}||"
    )
