"""Run the heartbeat script against a loopback website and ping service."""

import configparser
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from depositarai.operations.deployment import front_certificates, storage
from depositarai.operations.deployment.refresh import status as refresh_status
from scripts.operations import heartbeat

ROOT = Path(__file__).resolve().parents[2]
PING_ID = "c560a26a-c71e-45fa-8f84-c455668663b1"
PING_URL = f"https://hc-ping.com/{PING_ID}"
HOME = (
    b'<div id="root"></div><script src="/assets/app.js"></script>'
    b'<link href="/assets/app.css">'
)
PAGES = {
    "/healthz": (200, "application/json", b'{"status": "ok"}'),
    "/": (200, "text/html", HOME),
    "/assets/app.js": (200, "application/javascript", b"void 0"),
    "/assets/app.css": (200, "text/css", b"body {}"),
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.answer(*self.server.pages[self.path])

    def do_POST(self):
        size = int(self.headers["Content-Length"])
        report = json.loads(self.rfile.read(size))
        self.server.pings.append((self.path, report["code"]))
        self.server.help = report.get("help")
        self.answer(self.server.ping_status, "text/plain", self.server.reply)

    def answer(self, status, media_type, body):
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        length = self.server.lengths.get(self.path, len(body))
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Location", "/")
        self.end_headers()
        if self.path == self.server.slow_page:
            for _ in range(50):
                self.wfile.write(b" ")
                time.sleep(0.1)
        self.wfile.write(body)

    def log_message(self, *_):
        """Keep the test output clean."""


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    folder = tmp_path_factory.mktemp("tls")
    cert, key = folder / "tls.crt", folder / "tls.key"
    subject = ("-subj", "/CN=127.0.0.1")
    names = ("-addext", "subjectAltName=IP:127.0.0.1,DNS:hc-ping.com")
    subprocess.run(
        ("openssl", "req", "-x509", "-newkey", "rsa", "-nodes")
        + (*subject, *names, "-days", "1", "-keyout", key, "-out", cert),
        check=True,
        capture_output=True,
        timeout=30,
    )
    return cert, key


@pytest.fixture(autouse=True)
def url_file(monkeypatch, tmp_path):
    path = tmp_path / "heartbeat.url"
    path.write_text(PING_URL + "\n", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setenv("HEARTBEAT_URL_FILE", str(path))
    return path


@pytest.fixture
def server(certificate, monkeypatch):
    """Serve both the website and the ping service, and set the environment."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(*certificate)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.pages, server.pings = dict(PAGES), []
    server.ping_status, server.reply = 200, b"OK"
    server.lengths, server.slow_page = {}, None
    server.handle_error = lambda *_: None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"https://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("HEARTBEAT_SITE", origin)
    monkeypatch.setenv("EDGE_TLS_VM_DIR", str(certificate[0].parent))
    monkeypatch.setattr(front_certificates, "website_check", lambda _: "ok")
    monkeypatch.setenv("HEARTBEAT_CA", str(certificate[0]))
    # The ping service is trusted through the system certificates.
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate[0]))
    connect = socket.create_connection

    def connect_here(address, *options):
        if address == ("hc-ping.com", 443):
            address = server.server_address
        return connect(address, *options)

    monkeypatch.setattr(socket, "create_connection", connect_here)
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def run(monkeypatch, capsys):
    handler = signal.getsignal(signal.SIGALRM)

    def run(name):
        monkeypatch.setattr(sys, "argv", ["heartbeat.py", name])
        status = heartbeat.main()
        output = capsys.readouterr()
        assert PING_ID not in output.out + output.err
        report = json.loads(output.out)
        assert report["check"] == name
        return SimpleNamespace(
            status=status, code=report["code"], delivery=report["delivery"]
        )

    yield run
    signal.signal(signal.SIGALRM, handler)


def test_website_heartbeat_needs_only_the_site_setting(tmp_path):
    script = tmp_path / "heartbeat.py"
    script.write_bytes((ROOT / "scripts/operations/heartbeat.py").read_bytes())
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            Path(__file__).parent / "fixtures/website_heartbeat.py",
            json.dumps(PAGES, default=bytes.decode),
        ],
        cwd=tmp_path,
        env={"HEARTBEAT_SITE": "site"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert json.loads(result.stdout)["code"] == "ok"
    assert result.returncode == 0
    assert result.stderr == 'ping {"code": "ok", "tls": "not watched"}\n'


def test_a_working_website_passes(server, run):
    result = run("website")
    assert (result.status, result.code) == (0, "ok")
    assert server.pings == [(f"/{PING_ID}", "ok")]
    assert server.help is None


@pytest.mark.parametrize(
    ("path", "answer", "code"),
    [
        ("/healthz", (503, "application/json", b"{}"), "health_failed"),
        (
            "/healthz",
            (200, "application/json", b'{"status": "bad"}'),
            "health_failed",
        ),
        ("/healthz", (200, "text/html", HOME), "JSONDecodeError"),
        (
            "/healthz",
            (200, "application/json", b"[" * 100_000),
            "RecursionError",
        ),
        ("/", (302, "text/html", HOME), "homepage_failed"),
        ("/", (200, "text/html", b"maintenance"), "homepage_failed"),
        (
            "/",
            (200, "text/html", b'<div id="root"></div>'),
            "homepage_failed",
        ),
        ("/assets/app.js", (404, "text/plain", b"no"), "asset_failed"),
        ("/assets/app.js", (200, "text/html", HOME), "asset_failed"),
        ("/assets/app.css", (200, "text/css", b""), "asset_failed"),
    ],
)
def test_a_broken_website_is_reported_as_a_failure(
    server, run, path, answer, code
):
    server.pages[path] = answer
    result = run("website")
    assert (result.status, result.code) == (1, code)
    assert result.delivery == "delivered"
    assert server.pings == [(f"/{PING_ID}/fail", code)]
    assert server.help == heartbeat.HELP


def test_a_certificate_for_another_name_is_reported(server, run, monkeypatch):
    site = f"https://localhost:{server.server_port}"
    monkeypatch.setenv("HEARTBEAT_SITE", site)
    assert run("website").code == "SSLCertVerificationError"
    assert server.pings == [(f"/{PING_ID}/fail", "SSLCertVerificationError")]


@pytest.mark.parametrize(
    ("body", "length"),
    [(b"void 0", 100), (b"x" * 2000, 2000), (b"x" * 2000, None)],
    ids=["cut off", "too long", "too long without a length"],
)
def test_a_body_that_is_cut_off_or_too_long_is_reported(
    server, run, monkeypatch, body, length
):
    monkeypatch.setattr(heartbeat, "MAX_BYTES", 1000)
    server.pages["/assets/app.js"] = (200, "application/javascript", body)
    server.lengths["/assets/app.js"] = length
    assert run("website").code == "IncompleteRead"
    assert server.pings == [(f"/{PING_ID}/fail", "IncompleteRead")]


def test_a_stalled_check_is_still_reported(server, run, monkeypatch):
    """Each read is fast enough, but the whole page takes too long."""
    monkeypatch.setattr(heartbeat, "CHECK_SECONDS", 1)
    server.slow_page = "/"
    server.lengths["/"] = None
    result = run("website")
    assert (result.status, result.delivery) == (1, "delivered")
    assert server.pings == [(f"/{PING_ID}/fail", "StalledError")]


@pytest.mark.parametrize(
    ("site", "code"),
    [(None, "KeyError"), ("example.org", "AttributeError")],
)
def test_a_wrong_setting_is_reported(server, run, monkeypatch, site, code):
    monkeypatch.delenv("HEARTBEAT_SITE")
    if site:
        monkeypatch.setenv("HEARTBEAT_SITE", site)
    assert run("website").code == code
    assert server.pings == [(f"/{PING_ID}/fail", code)]


@pytest.fixture
def pings(monkeypatch):
    sent = []

    def fetch(url, method="GET", body=None, ca=None):
        if method == "GET":
            return PAGES[url.removeprefix("site") or "/"]
        assert method == "POST"
        sent.append((url, json.loads(body)))
        return 200, "text/plain", b"OK"

    monkeypatch.setattr(heartbeat, "ping_url", lambda: PING_URL)
    monkeypatch.setattr(heartbeat, "fetch", fetch)
    return sent


def test_warning_keeps_the_website_up_until_the_urgent_window(
    run, monkeypatch, tmp_path, pings
):
    monkeypatch.setenv("HEARTBEAT_SITE", "site")
    monkeypatch.setenv("EDGE_TLS_VM_DIR", str(tmp_path))
    end = front_certificates.datetime.now(
        front_certificates.timezone.utc
    ) + front_certificates.timedelta(days=20)
    monkeypatch.setattr(front_certificates.openssl, "expiry", lambda _: end)
    for name in ("client", "server", "origin-ca", "office-ca"):
        (tmp_path / f"{name}.crt").write_bytes(
            b"-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----"
        )
    result = run("website")
    assert result.status == 0
    assert pings == [
        (PING_URL, {"code": "warning:tls_certificate_expiring:vm_server"})
    ]
    (tmp_path / "client.crt").unlink()
    assert run("website").status == 1
    assert pings[-1] == (
        PING_URL + "/fail",
        {"code": "tls_certificate_missing:vm_client", "help": heartbeat.HELP},
    )
    monkeypatch.setitem(PAGES, "/healthz", (502, "", b""))
    assert run("website").code == "health_failed"


def test_an_expiring_copy_reaches_healthchecks(
    run, monkeypatch, tmp_path, pings
):
    monkeypatch.setattr(refresh_status, "STATUS_FILE", tmp_path / "result")
    code = "refresh_certificate_expiring"
    refresh_status.record(
        {"status": "unchanged", "kubeconfig": {"code": code, "days_left": 30}}
    )
    assert run("refresh").code == "ok"
    pings.clear()
    result = run("refresh-certificate")
    assert (result.status, result.code, result.delivery) == (
        1,
        code,
        "delivered",
    )
    assert pings == [
        (PING_URL + "/fail", {"code": code, "help": heartbeat.HELP})
    ]


def test_a_shared_token_file_warns_without_an_alarm(run, monkeypatch, pings):
    monkeypatch.setattr(
        refresh_status,
        "check_certificate",
        lambda: "refresh_token_unsafe_mode",
    )
    assert run("refresh-certificate").status == 0
    assert pings == [(PING_URL, {"code": "warning:refresh_token_unsafe_mode"})]


@pytest.fixture
def disk(monkeypatch, tmp_path):
    root = tmp_path / "private folder"
    root.mkdir()
    monkeypatch.setenv("HEARTBEAT_STORAGE", str(root))
    monkeypatch.setenv("HEARTBEAT_URL_FILE", str(tmp_path / "disk.url"))
    monkeypatch.delenv("K3S_IMAGE_STORE", raising=False)
    monkeypatch.setattr(storage, "K3S", root / "k3s")
    monkeypatch.setattr(storage, "REFRESH_STATUS", root / "status")
    mounts = tmp_path / "mountinfo"
    monkeypatch.setattr(storage, "MOUNTS", mounts)
    return root, mounts


def mount(number, path, device, kind="ext4"):
    point = str(path).replace(" ", r"\040")
    return f"{number} 1 {device} / {point} rw - {kind} fixture rw\n"


def test_the_first_fault_after_a_warning_gets_a_new_alarm(
    tmp_path, monkeypatch, run, pings
):
    monkeypatch.setenv("HEARTBEAT_URL_FILE", str(tmp_path / "disk.url"))
    warning = "disk_images_blocks_warning"
    fault = warning + ",disk_index_blocks"
    for code in (warning, fault, fault, warning, "ok"):
        monkeypatch.setitem(heartbeat.CHECKS, "disk", lambda: code)
        assert run("disk").delivery == "delivered"
    expected = [warning, "ok", fault, fault, warning, "ok"]
    assert [body["code"] for _, body in pings] == expected


@pytest.mark.parametrize("answer", ["rejected", TimeoutError])
def test_the_next_check_repeats_a_reset_that_did_not_arrive(
    tmp_path, monkeypatch, run, answer
):
    monkeypatch.setenv("HEARTBEAT_URL_FILE", str(tmp_path / "disk.url"))
    warning = "disk_images_blocks_warning"
    fault = "disk_images_blocks"
    send = Mock(side_effect=["delivered", answer, *["delivered"] * 4])
    monkeypatch.setattr(heartbeat, "report", send)
    for code in (warning, fault, fault, fault):
        monkeypatch.setitem(heartbeat.CHECKS, "disk", lambda: code)
        assert run("disk").delivery == "delivered"
    sent = [call.args[0] for call in send.call_args_list]
    assert sent == [warning, "ok", fault, "ok", fault, fault]


def test_second_disk_and_bind_mounts_reach_healthchecks_once(
    disk, monkeypatch, run, pings
):
    root, mounts = disk
    mounts.write_text(
        mount(1, "/", "8:1")
        + mount(2, root / "index", "8:2")
        + mount(3, root / "sessions", "8:2")
        + mount(4, root / "quota", "8:3")
        + mount(5, root / "cache", "8:4", "nfs4")
    )
    readings = {
        root / "index": (0, 21),
        root / "quota": (21, 20),
    }
    calls = []

    def read(point):
        calls.append(point.path)
        blocks, files = readings.get(point.path, (21, 21))
        return (100, blocks, 100, files, False)

    monkeypatch.setattr(
        storage, "bounded_io", lambda action, timeout: action()
    )
    monkeypatch.setattr(storage, "read_capacity", read)
    result = run("disk")
    code = (
        "disk_images_blocks_warning,disk_images_inodes_warning,"
        "disk_index_blocks,disk_quota_inodes"
    )
    assert (result.status, result.code, result.delivery) == (
        1,
        code,
        "delivered",
    )
    assert pings == [
        (PING_URL + "/fail", {"code": code, "help": heartbeat.HELP})
    ]
    assert root / "cache" not in calls
    assert root / "sessions" in calls


def test_hanging_disk_does_not_hide_the_next_one(disk, monkeypatch):
    root, mounts = disk
    mounts.write_text(
        mount(1, "/", "8:1")
        + mount(2, root / "cache", "8:2")
        + mount(3, root / "index", "8:3")
    )
    monkeypatch.setattr(storage, "TIMEOUT", 0.2)

    def read(point):
        if point.path == root / "cache":
            signal.pause()
        return (100, 0 if point.path == root / "index" else 90, 0, 0, False)

    monkeypatch.setattr(storage, "read_capacity", read)
    assert heartbeat.CHECKS["disk"]() == "disk_cache_timeout,disk_index_blocks"


def test_network_parent_is_never_probed(disk, monkeypatch):
    root, mounts = disk
    mounts.write_text(
        mount(1, "/", "8:1")
        + mount(2, root / "cache", "8:2", "autofs")
        + mount(3, root / "k3s/server", "8:3", "cifs")
        + mount(4, root / "k3s/server/db", "8:4")
    )

    measure = Mock(return_value=[])
    monkeypatch.setattr(storage, "measure", measure)
    assert heartbeat.CHECKS["disk"]() == "ok"
    paths = {call.args[0].path for call in measure.call_args_list}
    assert root in paths
    assert paths.isdisjoint({root / "cache", root / "k3s/server/db"})


def test_only_the_folders_of_k3s_may_be_closed_to_the_timer(disk, monkeypatch):
    root, mounts = disk
    for path in storage._paths(root, {}).values():
        path.mkdir(parents=True, exist_ok=True)
    closed = {"db", "containerd"}
    opened = os.open

    def deny(name, *args, **kwargs):
        # Also when the tests run as root.
        if name in closed:
            raise PermissionError
        return opened(name, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny)
    capacity = SimpleNamespace(
        f_blocks=100, f_bavail=90, f_files=100, f_favail=90, f_flag=0
    )
    monkeypatch.setattr(os, "fstatvfs", lambda fd: capacity)
    own = mount(mount_id(root), "/", "8:1")
    mounts.write_text(own)
    assert storage.check(str(root)) == "ok"
    # The database can be on a disk that this account can't measure.
    mounts.write_text(own + mount(9, root / "k3s/server/db", "8:2"))
    assert storage.check(str(root)) == "disk_k3s_unavailable"
    mounts.write_text(own)
    for folder in ("index", root.name):
        closed.add(folder)
        name = "site" if folder == root.name else folder
        assert storage.check(str(root)) == f"disk_{name}_unavailable"


def test_missing_or_linked_site_is_not_healthy(disk, monkeypatch):
    root, mounts = disk
    mounts.write_text(mount(mount_id(root), "/", "8:1"))
    monkeypatch.setattr(
        os,
        "fstatvfs",
        lambda fd: SimpleNamespace(
            f_blocks=100,
            f_bavail=90,
            f_files=100,
            f_favail=90,
            f_flag=0,
        ),
    )
    assert storage.check(str(root / "missing")) == "disk_config"
    alias = root.with_name("alias")
    alias.symlink_to(root)
    assert storage.check(str(alias)) == "disk_config"


def test_disk_reads_the_cache_of_a_separate_refresh(disk, monkeypatch):
    root, mounts = disk
    refresh = root.parent / "nightly"
    monkeypatch.setenv("REFRESH_ROOT", str(refresh))
    mounts.write_text(mount(mount_id(root), "/", "8:1"))
    for name, path in storage._paths(root, {}).items():
        if name != "cache":
            path.mkdir(parents=True, exist_ok=True)
    (refresh / "cache").mkdir(parents=True)
    monkeypatch.setattr(
        os,
        "fstatvfs",
        lambda fd: SimpleNamespace(
            f_blocks=100, f_bavail=90, f_files=0, f_favail=0, f_flag=0
        ),
    )
    assert heartbeat.check_disk() == "ok"
    (refresh / "cache").rmdir()
    assert heartbeat.check_disk() == "disk_cache_unavailable"


def test_a_missing_volume_is_checked_even_on_the_same_disk(disk, monkeypatch):
    root, mounts = disk
    mounts.write_text(mount(mount_id(root), "/", "8:1"))
    for path in storage._paths(root, {}).values():
        if path != root / "index":
            path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        os,
        "fstatvfs",
        lambda fd: SimpleNamespace(
            f_blocks=100, f_bavail=90, f_files=0, f_favail=0, f_flag=0
        ),
    )
    assert storage.check(str(root)) == "disk_index_unavailable"
    (root / "index").mkdir()
    assert storage.check(str(root)) == "ok"


def test_read_only_bind_and_stacked_mounts_are_not_hidden(disk, monkeypatch):
    root, mounts = disk
    monkeypatch.setattr(
        storage, "read_capacity", lambda point: (100, 90, 0, 0, False)
    )
    monkeypatch.setattr(
        storage, "bounded_io", lambda action, timeout: action()
    )
    readonly = mount(2, root / "index", "8:1").replace(" rw -", " ro -")
    mounts.write_text(
        mount(1, "/", "8:1")
        + readonly
        + mount(3, root / "cache", "8:2")
        + mount(4, root / "cache", "8:3")
    )
    assert storage.check(str(root)) == (
        "disk_cache_unavailable,disk_index_readonly"
    )


@pytest.mark.parametrize(
    ("free", "slots", "expected"),
    [
        (26, 26, "ok"),
        (25, 26, "disk_images_blocks_warning"),
        (26, 25, "disk_images_inodes_warning"),
        (21, 20, "disk_images_blocks_warning,disk_images_inodes"),
        (20, 20, "disk_images_blocks,disk_images_inodes"),
    ],
)
def test_image_disk_thresholds(disk, monkeypatch, free, slots, expected):
    root, mounts = disk
    images = root / "k3s/agent/containerd"
    mounts.write_text(mount(1, "/", "8:1") + mount(2, images, "8:2"))
    monkeypatch.setattr(
        storage, "bounded_io", lambda action, timeout: action()
    )
    monkeypatch.setattr(
        storage,
        "read_capacity",
        lambda point: (
            (100, free, 100, slots, False)
            if point.path == images
            else (100, 90, 100, 90, False)
        ),
    )
    assert heartbeat.check_disk() == expected


def test_shared_image_disk_warns_once_and_keeps_the_first_critical_code(
    disk, monkeypatch
):
    _, mounts = disk
    mounts.write_text(mount(1, "/", "8:1"))
    monkeypatch.setattr(
        storage, "bounded_io", lambda action, timeout: action()
    )
    monkeypatch.setattr(
        storage, "read_capacity", lambda point: (100, 25, 100, 20, False)
    )
    assert heartbeat.check_disk() == (
        "disk_site_inodes,disk_images_blocks_warning"
    )


def test_unmeasurable_image_store_is_not_healthy(disk, monkeypatch):
    root, mounts = disk
    images = root / "other"
    monkeypatch.setenv("K3S_IMAGE_STORE", str(images))
    monkeypatch.setattr(storage, "measure", lambda point: [])
    mounts.write_text(mount(1, "/", "8:1") + mount(2, images, "8:2", "nfs"))
    assert heartbeat.check_disk() == "disk_images_unavailable"


def test_image_store_and_status_have_their_own_disks(disk, monkeypatch):
    root, mounts = disk
    images = root / "other"
    monkeypatch.setenv("K3S_IMAGE_STORE", str(images))
    mounts.write_text(
        mount(1, "/", "8:1")
        + mount(2, images, "8:2")
        + mount(3, root / "status", "8:3")
    )
    monkeypatch.setattr(
        storage,
        "measure",
        lambda point: ["blocks"] if point.device != "8:1" else [],
    )
    assert storage.check(str(root)) == "disk_images_blocks,disk_status_blocks"


@pytest.mark.parametrize(
    "values", [[0, 0, 0, 0], [1, 2, 0, 0], [1, -1, 0, 0], [1, 1, 1, 2]]
)
def test_impossible_capacity_is_unavailable(monkeypatch, values):
    monkeypatch.setattr(
        storage, "read_capacity", lambda point: (*values, False)
    )
    monkeypatch.setattr(
        storage, "bounded_io", lambda action, timeout: action()
    )
    with pytest.raises(ValueError):
        storage.measure(storage.Mount(Path("/"), "1", "8:1", "ext4"))


def mount_id(root):
    fd = os.open(root, os.O_PATH)
    try:
        info = Path(f"/proc/self/fdinfo/{fd}").read_text()
    finally:
        os.close(fd)
    return re.search(r"mnt_id:\s*(\d+)", info)[1]


def test_capacity_uses_a_pinned_directory(disk, monkeypatch):
    root, _ = disk
    number = mount_id(root)
    point = storage.Mount(root, number, "8:1", "ext4")
    monkeypatch.setattr(
        os,
        "fstatvfs",
        lambda fd: SimpleNamespace(
            f_blocks=100, f_bavail=20, f_files=100, f_favail=0, f_flag=0
        ),
    )
    assert storage.measure(point) == ["blocks", "inodes"]
    with pytest.raises(OSError):
        storage.measure(storage.Mount(root, number + "0", "8:1", "ext4"))
    monkeypatch.setattr(
        os,
        "fstatvfs",
        lambda fd: SimpleNamespace(
            f_blocks=100,
            f_bavail=90,
            f_files=100,
            f_favail=90,
            f_flag=os.ST_RDONLY,
        ),
    )
    assert storage.measure(point) == ["readonly"]
    alias = root.with_name("alias")
    alias.symlink_to(root)
    with pytest.raises(OSError):
        storage.measure(storage.Mount(alias, number, "8:1", "ext4"))


def test_the_refresh_result_is_reported(server, run, monkeypatch, tmp_path):
    status_file = tmp_path / "last-run.json"
    monkeypatch.setattr(refresh_status, "STATUS_FILE", status_file)

    missing = run("refresh")
    assert (missing.status, missing.code) == (1, "refresh_unavailable")

    refresh_status.record({"status": "refreshed"})
    assert run("refresh").status == 0

    refresh_status.record({"status": "failed"})
    failed = run("refresh")
    assert (failed.status, failed.code) == (1, "refresh_failed")

    assert server.pings == [
        (f"/{PING_ID}/fail", "refresh_unavailable"),
        (f"/{PING_ID}", "ok"),
        (f"/{PING_ID}/fail", "refresh_failed"),
    ]


@pytest.mark.parametrize(
    ("status", "reply"),
    [(200, b"OK (not found)"), (404, b"not found"), (302, b"OK")],
)
def test_a_report_that_healthchecks_did_not_accept_fails_the_run(
    server, run, status, reply
):
    server.ping_status, server.reply = status, reply
    result = run("website")
    assert (result.status, result.code) == (1, "ok")
    assert result.delivery == "rejected"
    assert len(server.pings) == 1


@pytest.mark.parametrize("name", ["gaierror", "ConnectionRefusedError"])
@pytest.mark.usefixtures("server")
def test_a_delivery_error_does_not_show_the_url(run, monkeypatch, name):
    connect = socket.create_connection

    def refuse(address, *options):
        if address[0] == "hc-ping.com":
            error = getattr(socket, name, ConnectionRefusedError)
            raise error(f"no route to {PING_URL}")
        return connect(address, *options)

    monkeypatch.setattr(socket, "create_connection", refuse)
    result = run("website")
    assert (result.status, result.delivery) == (1, name)


def test_a_url_with_a_ping_key_and_a_name_works(server, run, url_file):
    path = "/fqOOd6-F4MMNuCEnzTU01w/office-vm"
    url_file.write_text("https://hc-ping.com" + path, encoding="utf-8")
    server.pages["/"] = (503, "text/html", b"")
    assert run("website").delivery == "delivered"
    assert server.pings == [(path + "/fail", "homepage_failed")]


@pytest.mark.parametrize(
    "text",
    [
        "",
        f"HEARTBEAT_URL={PING_URL}",
        PING_URL.replace("https", "http"),
        PING_URL.replace("hc-ping.com", "example.org"),
        PING_URL.replace("hc-ping.com", "hc-ping.com.example.org"),
        f"{PING_URL}?rid=1",
        f"{PING_URL}#1",
        f"{PING_URL}/",
        f"{PING_URL}/fail",
        f"{PING_URL}\n{PING_URL}",
    ],
)
def test_another_form_of_url_is_never_used(server, run, url_file, text):
    """With a query, for example, `/fail` would get lost."""
    url_file.write_text(text, encoding="utf-8")
    result = run("website")
    assert (result.status, result.delivery) == (1, "ValueError")
    assert server.pings == []


def test_the_url_file_must_be_private(server, run, url_file):
    url_file.chmod(0o640)
    assert run("website").delivery == "PermissionError"
    url_file.unlink()
    assert run("website").delivery == "FileNotFoundError"
    assert server.pings == []


@pytest.mark.parametrize("name", heartbeat.CHECKS)
def test_the_installed_unit_runs_each_check(url_file, name, monkeypatch):
    """Use the unit's own interpreter options, without site packages."""
    unit = configparser.ConfigParser(interpolation=None)
    unit.optionxform = str
    unit.read(ROOT / "deploy/systemd/depositarai-heartbeat@.service")
    service = unit["Service"]
    python, *options, script, argument = service["ExecStart"].split()
    assert (python, script, argument) == (
        "/usr/bin/python3",
        "${HEARTBEAT_SCRIPT}",
        "%i",
    )
    assert service["Environment"].startswith("HEARTBEAT_URL_FILE=%h/")
    assert service["TimeoutStartSec"] == "2min"
    assert heartbeat.CHECK_SECONDS + heartbeat.REPORT_SECONDS < 120
    # Another process can't reach the test's ping service, so stop it earlier.
    monkeypatch.delenv("HEARTBEAT_STORAGE", raising=False)
    monkeypatch.delenv("HEARTBEAT_SITE", raising=False)
    url_file.write_text(PING_URL + "?", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            *options,
            ROOT / "scripts/operations/heartbeat.py",
            name,
        ],
        capture_output=True,
        text=True,
        env=dict(os.environ),
        timeout=30,
    )
    assert result.stderr == ""
    report = json.loads(result.stdout)
    assert report["delivery"] == "ValueError"
    if name == "website":
        assert report["code"] == "KeyError"
    else:
        assert re.fullmatch("ok|refresh_[a-z_]+|disk_config", report["code"])
    assert PING_ID not in result.stdout
