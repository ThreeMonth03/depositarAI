"""Exercise the rendered k3s office hops with native nginx and njs."""

import gzip
import http.client
import json
import os
import socket
import ssl
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
from pathlib import Path
from shutil import copyfile

import pytest

from depositarai.operations.deployment import (
    entry_settings,
    front_proxy_config,
    proxy_tls_config,
    tls,
)
from depositarai.operations.deployment.public_entry.policy import (
    MODE_OPEN_FILE,
)
from depositarai.operations.image_recipes import NGINX_BASE
from tests.integration.network_fixture import BIND_CONFLICT
from tests.integration.public_entry.entry_fixture import reserve_port
from tests.support.public_entry_images import front_proxy_service

pytestmark = pytest.mark.docker(job="entry-policy-runtime")

ROOT = Path(__file__).resolve().parents[3]
OFFICE_HOST = "office.example.test"
ORIGIN_HOST = "origin.example.test"
PUBLIC_ORIGIN = f"https://{OFFICE_HOST}"
BROWSERS = 10
PAGE = ["/", *(f"/assets/{number}.js" for number in range(9))]
CLIENT_IP = "127.0.0.3"
OTHER_CLIENT = "127.0.0.4"
ORIGIN_POD_IP = "127.0.0.2"
LOOPBACK = "127.0.0.1"
REQUEST_BUDGET = 16
ECHO = """
import fs from "fs";

function headers(request) {
    const fields = {};
    const raw = request.rawHeadersIn;
    for (let i = 0; i < raw.length; i++) {
        const key = raw[i][0].toLowerCase();
        if (["x-real-ip", "x-forwarded-for", "forwarded"].includes(key)) {
            fields[key] = raw[i][1];
        }
    }
    request.return(200, JSON.stringify(fields));
}

function asset(request) {
    const marker = request.variables.cookie_visitor;
    if (request.args.set) {
        request.headersOut["Cache-Control"] =
            "public, max-age=31536000, immutable";
        request.headersOut["Set-Cookie"] = "visitor=" + marker;
    } else {
        request.headersOut["Cache-Control"] = "private, no-store";
    }
    request.return(200, marker);
}

async function hold(request) {
    const directory = request.variables.echo_dir;
    fs.appendFileSync(directory + "arrivals", ".");
    while (!fs.readFileSync(directory + "release", "utf8")) {
        await new Promise(resolve => setTimeout(resolve, 10));
    }
    request.return(200, "released");
}

export default { headers, asset, hold };
"""


def local_config(directory, config, port):
    return (
        config.replace("/tmp/", f"{directory}/")
        .replace("/dev/stdout", f"{directory}/access.log")
        .replace("listen 8443 ", f"listen {LOOPBACK}:{port} ")
        .replace("/run/edge-tls/", f"{directory}/")
        .replace("/run/secrets/local-tls/", f"{directory}/")
        .replace("/etc/nginx/", f"{directory}/")
    )


@contextmanager
def running_proxy(launcher, directory, config, port, listeners):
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
    for listener in listeners:
        listener.close()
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
    assets = entry_settings.render(
        entry_settings.K3sEntryPolicy(PUBLIC_ORIGIN, edge_dir),
        dns_service_ip=LOOPBACK,
        internal_cidrs=[f"{ORIGIN_POD_IP}/32"],
        front_machine_peer=LOOPBACK,
        client_fingerprints=[
            sha256(ssl.PEM_cert_to_DER_cert(vm_cert)).hexdigest()
        ],
    )
    entry = assets["entrySettings"]
    for name in ("antibot-errors.conf", "antibot-request.js", "abuse.js"):
        (edge_dir / name).write_text(entry[name])
    (edge_dir / "open").touch()
    (edge_dir / "echo.js").write_text(ECHO)
    # Terminate the real edge's authenticated gateway hop at a test echo.
    material = Path("..") / certs.name
    echo = f"""
    js_import echo from /etc/nginx/echo.js;
    server {{
        listen {LOOPBACK}:{gateway_port} ssl;
        set $echo_dir /etc/nginx/;
        ssl_certificate {material}/origin/server.crt;
        ssl_certificate_key {material}/origin/server.key;
        ssl_client_certificate {material}/ca/vm.crt;
        ssl_verify_client on;
        location / {{ js_content echo.headers; }}
        location = /_hold {{ js_content echo.hold; }}
        location = /assets/visitor.js {{ js_content echo.asset; }}
        location /assets/ {{
            gzip on;
            gzip_min_length 1;
            gzip_proxied any;
            gzip_types *;
            gzip_vary on;
            add_header Cache-Control "public, max-age=31536000, immutable";
            return 200 "$request_uri";
        }}
    }}
}}
"""
    config = (
        entry["antibot-nginx.conf"]
        # Let the VM alone decide admission for the held requests.
        .replace(
            "location = /healthz",
            "location = /_hold { limit_conn connections_ip 32; "
            "proxy_pass $gateway; }\n        location = /healthz",
        )
        .replace("listen 8080;", f"listen {LOOPBACK}:{edge_port};")
        .replace(
            f"listen {entry_settings.ENTRY_HOP_PORT} ssl;",
            f"listen {LOOPBACK}:{hop_port} ssl;",
        )
        .replace("127.0.0.1:9443", f"{LOOPBACK}:{gateway_port}")
        # The chart mounts this file. Without it, the entry is closed.
        # `local_config` changes the folder afterwards.
        .replace(MODE_OPEN_FILE, "/etc/nginx/open")
        .replace(
            "proxy_ssl_name public-entry;", f"proxy_ssl_name {ORIGIN_HOST};"
        )
    )
    origin = assets["officeOriginSettings"]
    (certs / "origin/client-fingerprint.js").write_text(
        origin["client-fingerprint.js"]
    )
    return config.rstrip().removesuffix("}") + echo, origin["nginx.conf"]


def render_front_proxy(directory: Path, origin_port: int) -> str:
    config = front_proxy_config.render_front_proxy(
        PUBLIC_ORIGIN,
        ORIGIN_HOST,
        LOOPBACK,
        origin_port,
        client_cidrs=(f"{CLIENT_IP}/32", f"{OTHER_CLIENT}/32"),
    )
    # The container mounts only the fixture tree. Use the same files that the
    # office VM mounts, with their contents available inside the fixture.
    for name in ("vm-maintenance.js", proxy_tls_config.ABUSE_SCRIPT):
        copyfile(proxy_tls_config.ASSETS / name, directory / name)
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
        assert response.status == expected, (expected, response.status, body)
        return json.loads(body) if expected == 200 else None


def http2_statuses(certs, port, browsers, paths):
    """Return the status of each request, for each browser."""
    client = subprocess.run(
        [
            "node",
            str(Path(__file__).with_name("http2_client.mjs")),
            PUBLIC_ORIGIN,
            str(port),
            CLIENT_IP,
            str(certs / "ca/office.crt"),
            str(browsers),
            *paths,
        ],
        check=True,
        stdout=subprocess.PIPE,
        timeout=30,
    )
    return json.loads(client.stdout)


def access_log(directory):
    lines = (directory / "access.log").read_text().splitlines()
    return [row for row in map(json.loads, lines) if "request_id" in row]


def assert_many_browsers_open_the_page(certs, port):
    statuses = http2_statuses(certs, port, BROWSERS, PAGE)
    assert statuses == [[200] * len(PAGE)] * BROWSERS
    rows = access_log(certs / "vm")
    assert len({row["request_id"] for row in rows}) == BROWSERS * len(PAGE)
    # The entry keeps the files, so the origin gets each of them only once.
    pages = [r for r in access_log(certs / "origin") if r["route"] == "static"]
    assert len(pages) == BROWSERS + len(PAGE) - 1


def assert_cached_file_fits_each_client(connect):
    # The entry keeps one compressed copy, and the first request stores it.
    path = "/assets/encoded.js"
    for encoding in ("gzip", "identity", "gzip"):
        with closing(connect()) as connection:
            headers = {"Host": OFFICE_HOST, "Accept-Encoding": encoding}
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            body = response.read()
        compressed = encoding == "gzip"
        assert response.getheader("Vary") == "Accept-Encoding"
        assert response.getheader("Content-Encoding") == (
            "gzip" if compressed else None
        )
        assert (gzip.decompress(body) if compressed else body) == path.encode()


def assert_private_assets_stay_separate(connect, origin):
    for query in ("", "?view=private", "?set=1"):
        path = "/assets/visitor.js" + query
        before = len(access_log(origin))
        for marker in ("alice", "bob"):
            with closing(connect()) as connection:
                cookie = f"visitor={marker}"
                headers = {"Host": OFFICE_HOST, "Cookie": cookie}
                connection.request("GET", path, headers=headers)
                response = connection.getresponse()
                body = response.read()
            assert response.status == 200, (path, marker, response.status)
            assert body == marker.encode(), (path, marker, body)
            assert response.getheader("Cache-Control") == "no-store", (
                path,
                marker,
            )
            assert response.getheader("Set-Cookie") == (
                cookie if query == "?set=1" else None
            ), (path, marker)
        visits = len(access_log(origin)) - before
        assert visits == 2, f"{path} reached the origin {visits} times"


def assert_request_budgets_are_separate(certs, port, edge_dir, connect):
    arrivals = edge_dir / "arrivals"
    release = edge_dir / "release"
    arrivals.touch()
    release.touch()
    paths = ["/_hold"] * REQUEST_BUDGET
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(http2_statuses, certs, port, 1, paths)
        try:
            deadline = time.monotonic() + 10
            while arrivals.stat().st_size < len(paths):
                if pending.done() or time.monotonic() >= deadline:
                    raise AssertionError(
                        f"Only {arrivals.stat().st_size} of {len(paths)} "
                        "requests reached the echo"
                    )
                time.sleep(0.02)
            send_request(connect(), expected=429)
            other = send_request(connect(OTHER_CLIENT))
            assert other == {"x-real-ip": OTHER_CLIENT}, other
        finally:
            release.write_text("release")
        assert pending.result() == [[200] * len(paths)]


def assert_requests_at_a_time_are_limited(certs, port):
    # Count requests even when they share a connection.
    first, second = http2_statuses(certs, port, 2, ["/healthz"] * 32)
    assert {*first, *second} == {200, 429}


def nginx_launcher(tmp_path, image):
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
        image,
    ]


def issue_certificates(certs):
    subprocess.run(
        [
            "bash",
            str(ROOT / "tests/support/generate-edge-tls-test-certs.sh"),
            str(certs),
            OFFICE_HOST,
            ORIGIN_HOST,
        ],
        check=True,
        timeout=15,
    )
    ca = certs / "hop-ca"
    tls.create_ca(ca)
    tls.issue_generation(ca, certs / "hop", tls.ENTRY_HOP_PEERS)
    for name in ("office-origin-hop.pem", "office-origin-hop.key"):
        (certs / "origin" / name).symlink_to(certs / "hop" / name)
    (certs / "origin/office-hop-ca.pem").symlink_to(certs / "hop/ca.pem")


def start_proxies(stack, tmp_path, certs, edge_dir):
    reservations = [stack.enter_context(reserve_port()) for _ in range(5)]
    vm_port, origin_port, edge_port, hop_port, gateway_port = (
        listener.getsockname()[1] for listener in reservations
    )

    edge, origin = render_edge(
        certs, edge_dir, edge_port, hop_port, gateway_port
    )
    vm_dir = certs / "vm"
    vm = render_front_proxy(vm_dir, origin_port)
    # Use loopback only for transport in the fixture, with a distinct source
    # address for the origin Pod and the origin's Service hop.
    service = (
        "public-edge.depositarai.svc.cluster.local:"
        f"{entry_settings.ENTRY_HOP_PORT}"
    )
    assert f"set $office_edge {service};" in origin
    origin = origin.replace(
        f"set $office_edge {service};",
        f"proxy_bind {ORIGIN_POD_IP}; set $office_edge {LOOPBACK}:{hop_port};",
    )
    for image, directory, config, port, listeners in (
        (NGINX_BASE, edge_dir, edge, edge_port, reservations[2:]),
        (NGINX_BASE, certs / "origin", origin, origin_port, reservations[1:2]),
        (
            front_proxy_service()["image"],
            vm_dir,
            vm,
            vm_port,
            reservations[:1],
        ),
    ):
        stack.enter_context(
            running_proxy(
                nginx_launcher(tmp_path, image),
                directory,
                local_config(directory, config, port),
                port,
                listeners,
            )
        )
    return vm_port, edge_port, hop_port


def test_k3s_office_preserves_client_address(tmp_path):
    certs = tmp_path / "tls"
    issue_certificates(certs)
    vm_dir = certs / "vm"
    context = ssl.create_default_context(cafile=str(certs / "ca/office.crt"))
    context.check_hostname = False

    def connect(client=CLIENT_IP):
        return http.client.HTTPSConnection(
            LOOPBACK,
            vm_port,
            context=context,
            timeout=5,
            source_address=(client, 0),
        )

    with ExitStack() as stack:
        for attempt in range(4):
            try:
                edge_dir = tmp_path / f"edge-{attempt}"
                vm_port, edge_port, hop_port = start_proxies(
                    stack, tmp_path, certs, edge_dir
                )
                break
            except AssertionError as error:
                if attempt == 3 or not BIND_CONFLICT.search(str(error)):
                    raise
                stack.close()
        assert send_request(connect()) == {"x-real-ip": CLIENT_IP}
        (vm_dir / "access.log").write_text("")
        assert_many_browsers_open_the_page(certs, vm_port)
        assert_cached_file_fits_each_client(connect)
        assert_private_assets_stay_separate(connect, certs / "origin")
        assert_request_budgets_are_separate(certs, vm_port, edge_dir, connect)
        assert_requests_at_a_time_are_limited(certs, vm_port)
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
    assert send_request(
        http.client.HTTPConnection(
            LOOPBACK,
            edge_port,
            timeout=5,
            source_address=(ORIGIN_POD_IP, 0),
        )
    ) == {"x-real-ip": ORIGIN_POD_IP}
