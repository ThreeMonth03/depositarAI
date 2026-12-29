"""The files of a site, and what Helm, kubectl and systemctl say about it."""

import json
import subprocess
from pathlib import Path

import yaml

from depositarai.operations import cli
from depositarai.operations.deployment.refresh import (
    record,
    status,
)
from depositarai.operations.deployment.release import settings, units
from tests.support.private_files import private_text

COMMIT = "a" * 40
SLOT = "b" * 16
SECRET = "private-value"


class Site:
    def __init__(self, folder: Path):
        self.root = folder / "catalog"
        self.root.mkdir(mode=0o700)
        self.config = self.root / record.SETTINGS
        self.seed = {
            "slot": "seed",
            "catalog_day": "2026-01-02",
            "manifest": "c" * 64,
        }
        self.slot = "seed"
        self.annotations = {}
        self.install = True
        self.enabled = True
        self.hourly: bool | None = True
        self.denied = False
        self.deny_pods = False
        self.deny_switch = False
        self.switch_reads = 0
        self.switch = {"previous": "normal", "extra": SECRET}
        self.health = {"answer-model": True, "scope-model": True}
        self.model_env = {}
        self.literal = False
        self.extra = False
        self.kubeconfig = "/example/config"
        self.chart = yaml.safe_load(
            (settings.CHART / "Chart.yaml").read_bytes()
        )["name"]
        self.unit = folder / "user" / units.SERVICE
        self.unit.parent.mkdir()
        self.write(
            self.config,
            {
                "root": str(self.root),
                "seed": self.seed,
                "environment": {
                    "SITE_NAMESPACE": "library",
                    "DEPOSITAR_SITE": SECRET,
                },
                "api_key": SECRET,
                "embedding": {},
            },
        )
        self.write(
            status.STATUS_FILE,
            {
                "status": "failed",
                "ended_at": "2026-01-03T20:00:00Z",
                "reason": SECRET,
            },
        )

    def write(self, path: Path, data: dict):
        private_text(path, json.dumps(data))

    def run(self, args: list[str], **kwargs: object):
        tool, *words = args
        assert kwargs["env"]["KUBECONFIG"] == self.kubeconfig
        if tool == "systemctl":
            assert "show" in words
            enabled = self.enabled
            if "depositarai-k3s-visibility.timer" in words:
                enabled = self.hourly
                if enabled is None:
                    raise subprocess.CalledProcessError(1, args)
            fields = {
                "ActiveState": "active" if enabled else "inactive",
                "NextElapseUSecRealtime": "Sun 2026-01-04 19:30:00 UTC",
            }
            names = next(w for w in words if w.startswith("--property="))
            output = "".join(
                f"{key}={fields[key]}\n"
                for key in names.split("=")[1].split(",")
            )
            return subprocess.CompletedProcess(args, 0, output.encode())
        if self.denied or (self.deny_pods and "pods" in words):
            raise subprocess.CalledProcessError(
                1, args, stderr=SECRET.encode()
            )
        if tool == "helm":
            reply = self.helm(words)
        else:
            assert tool == "kubectl" and "get" in words
            reply = self.kube(words)
        return subprocess.CompletedProcess(args, 0, json.dumps(reply).encode())

    def helm(self, words: list[str]):
        if "list" in words:
            assert "--deployed" in words and "--failed" in words
            row = {
                "namespace": "library",
                "name": "books",
                "chart": self.chart + "-1.2.3",
                "status": "deployed",
            }
            rows = [row, {**row, "chart": "other-1.0.0", "name": "other"}]
            if self.extra:
                rows.append({**row, "namespace": "archive", "name": "papers"})
            return rows
        assert "books" in words and "library" in words
        if "status" in words:
            return {
                "info": {
                    "status": "deployed",
                    "last_deployed": "2026-01-01T02:00:00Z",
                }
            }
        assert "get" in words and "values" in words
        return {
            "sourceRevision": COMMIT,
            "storage": {"folder": str(self.root) if self.install else ""},
            "models": {
                "answer": {"api": "ollama"},
                "reranker": {"enabled": not self.install},
            },
            "publicEntry": {"enabled": not self.install},
            "inputs": {"entryMode": "switch"},
            "operator": {"email": SECRET},
        }

    def kube(self, words: list[str]):
        if "namespaces" in words:
            return {
                "items": [
                    {
                        "metadata": {
                            "name": "library",
                            "labels": {"depositarai-folder": "d" * 16},
                        }
                    }
                ]
                if self.install
                else []
            }
        if "service" in words:
            return {
                "metadata": {"uid": "route", "annotations": self.annotations},
                "spec": {
                    "selector": {
                        record.SLOT: self.slot,
                        "app.kubernetes.io/name": "site",
                        "app.kubernetes.io/component": record.API,
                    }
                },
            }
        if "pvc" in words:
            return {"spec": {"volumeName": words[words.index("pvc") + 1]}}
        if "pv" in words:
            claim = words[words.index("pv") + 1]
            return {
                "spec": {
                    "claimRef": {"namespace": "library", "name": claim},
                    "local": {"path": str(self.root / claim)},
                }
            }
        if "configmap" in words:
            self.switch_reads += 1
            if self.deny_switch:
                raise subprocess.CalledProcessError(1, words)
            return {"data": self.switch}
        assert "pods" in words and "app.kubernetes.io/name=site" in words
        env = {
            "SOURCE_REVISION": COMMIT,
            "SEARCH_API_MANIFEST_SHA256": "c" * 64
            if self.slot in ("first", "seed")
            else "e" * 64,
            "OTHER": SECRET,
            **self.model_env,
            "SEARCH_API_RERANK_ENABLED": str(int(not self.install)),
        }
        if self.literal:
            env["SEARCH_API_LITERAL_SEARCH"] = "1"
            env["SEARCH_API_RERANK_ENABLED"] = "0"
        pod = {
            "metadata": {
                "name": f"{record.API}-0",
                "labels": {
                    "app.kubernetes.io/name": "site",
                    "app.kubernetes.io/component": record.API,
                    record.SLOT: self.slot,
                },
            },
            "status": {
                "phase": "Running",
                "conditions": [{"type": "Ready", "status": "True"}],
            },
            "spec": {
                "containers": [
                    {
                        "name": record.API,
                        "env": [
                            {"name": k, "value": v} for k, v in env.items()
                        ],
                    }
                ]
            },
        }
        pods = [pod]
        for name, ready in self.health.items():
            labels = {
                "app.kubernetes.io/name": "site",
                "app.kubernetes.io/component": name,
            }
            condition = {"type": "Ready", "status": str(ready)}
            pods.append(
                {
                    "metadata": {"name": f"{name}-0", "labels": labels},
                    "status": {"conditions": [condition]},
                }
            )
        return {"items": pods}


def report(capsys, *args: str, code: int = 0):
    result = cli.main(["site", *args, "--json"])
    assert result == code
    out, err = capsys.readouterr()
    assert SECRET not in out and not err
    return json.loads(out)
