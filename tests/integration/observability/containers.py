"""Start the programs of the monitoring chart without a cluster or network."""

import json
import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from secrets import token_hex

from tests.deployment.observability.mounts import (
    Files,
    mounted_files,
    provisioned,
)
from tests.deployment.observability.test_chart import disk, workload
from tests.deployment.observability.test_product_health_alerts import (
    make_certificate,
)

from .probe import listed

ISOLATED = [
    "run",
    "--pull=never",
    "--read-only",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
]
OFFLINE = [*ISOLATED, "--network=none"]
PROBE = Path(__file__).with_name("probe.py")
# Kubernetes adds a certificate and a token for the API server here.
CREDENTIALS = {
    "metrics": "/var/run/k3s-certificates",
    "alloy": "/var/run/secrets/kubernetes.io/serviceaccount",
    "product-health": "/var/run/product-health",
}


def docker(*args: str, stdin: str = "", **env: str) -> str:
    result = subprocess.run(
        ["docker", *args],
        env={**os.environ, **env},
        input=stdin,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode:
        raise AssertionError(result.stderr)
    if args[0] == "logs":
        return result.stdout + result.stderr
    return result.stdout.strip()


def python_image(items: list[dict]) -> str:
    return workload(items, "grafana")[0]["initContainers"][0]["image"]


def account(pod: dict) -> list[str]:
    security = pod["securityContext"]
    return [str(security["runAsUser"]), str(security["runAsGroup"])]


@contextmanager
def storage(items: list[dict], role: str) -> Iterator[str]:
    """Give a fresh volume the ownership that Kubernetes supplies."""
    volume = docker("volume", "create")
    try:
        docker(
            *OFFLINE,
            "--rm",
            "--user=0",
            "--cap-add=CHOWN",
            "--mount",
            f"type=volume,src={volume},dst=/data,volume-nocopy",
            python_image(items),
            "python",
            "-c",
            "import os,sys; os.chown('/data', *map(int, sys.argv[1:]))",
            *account(workload(items, role)[0]),
        )
        yield volume
    finally:
        docker("volume", "rm", volume)


def cluster_files(root: Path, pod: dict, role: str) -> Files:
    """Return the files that no ConfigMap of the chart holds."""
    if role == "grafana":
        ping = PurePosixPath("/etc/grafana/healthchecks/ping-key")
        return {ping: token_hex(32)}
    if folder := CREDENTIALS.get(role):
        cert, _ = make_certificate(root, "fixture")
        path = PurePosixPath(folder)
        return {path / "ca.crt": cert.decode(), path / "token": token_hex(32)}
    # The init container writes the retention period of Loki.
    days = int(pod["initContainers"][0]["args"][-1])
    disk.policy(root / "overrides.yaml", days * 24)
    text = (root / "overrides.yaml").read_text()
    return {PurePosixPath("/data/runtime/overrides.yaml"): text}


def bind(source: Path, target: PurePosixPath | str) -> list[str]:
    source.chmod(0o444)
    return ["--mount", f"type=bind,src={source},dst={target},ro"]


def options(root: Path, role: str, files: Files) -> list[str]:
    args = []
    for target, text in files.items():
        source = root / target.relative_to("/")
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(text)
        args += bind(source, target)
    if role == "alloy":
        # The host's Docker can't see the files of the CI image.
        database = Path(os.environ["OBSERVABILITY_FIXTURE_MMDB"])
        (root / "country.mmdb").write_bytes(database.read_bytes())
        args += bind(root / "country.mmdb", "/geoip/country.mmdb")
    if role in ("alloy", "product-health"):
        # Discovery asks for these at the start. No API server runs here.
        args += ["--env", "KUBERNETES_SERVICE_HOST=127.0.0.1"]
        args += ["--env", "KUBERNETES_SERVICE_PORT=443"]
    return args


def launch(
    pod: dict, container: dict, volume: str, extra: list[str]
) -> list[str]:
    """Translate the Pod to the arguments of docker run."""
    args = [*OFFLINE, "--detach", "--user", ":".join(account(pod))]
    for entry in container.get("env", []):
        # A value from a Secret comes from the environment of this program.
        value = f"={entry['value']}" if "value" in entry else ""
        args += ["--env", entry["name"] + value]
    for mount in container["volumeMounts"]:
        path = mount["mountPath"]
        if mount["name"] == "data":
            data = f"type=volume,src={volume},dst={path},volume-nocopy"
            args += ["--mount", data]
        if mount["name"] == "tmp":
            args += ["--tmpfs", f"{path}:size=64m"]
    command = container.get("command", [])
    if command:
        args += ["--entrypoint", command[0]]
    arguments = [*command[1:], *container.get("args", [])]
    return [*args, *extra, container["image"], *arguments]


def run(
    items: list[dict],
    role: str,
    root: Path,
    volume: str,
    *,
    files: Files | None = None,
    login: str = "",
    first_password: str = "",
) -> None:
    """Start a program as its Pod does, wait for its answer and stop it."""
    root.mkdir(exist_ok=True)
    pod, container = workload(items, role)
    files = files or mounted_files(items, pod, container)
    extra = options(root, role, {**files, **cluster_files(root, pod, role)})
    service = docker(
        *launch(pod, container, volume, extra),
        GF_SECURITY_ADMIN_PASSWORD=first_password,
    )
    question = [
        container["ports"][0]["containerPort"],
        container["readinessProbe"]["httpGet"]["path"],
        login,
        listed(provisioned(files)) if role == "grafana" else {},
    ]
    try:
        docker(
            *ISOLATED,
            "--rm",
            "--interactive",
            "--network",
            f"container:{service}",
            "--user=65532:65532",
            python_image(items),
            "python",
            "-I",
            "-B",
            "-c",
            PROBE.read_text(),
            stdin=json.dumps(question),
        )
    except AssertionError as error:
        logs = docker("logs", "--tail", "30", service)
        raise AssertionError(f"{error}\n{logs}") from error
    finally:
        try:
            docker("stop", "--time", "15", service)
        finally:
            docker("rm", "--force", "--volumes", service)
