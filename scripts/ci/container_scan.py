"""Evaluate Trivy's package findings and anchor SARIF to deployment sources."""

import argparse
from collections import Counter
from datetime import UTC, date, datetime
import hashlib
import json
from pathlib import Path


ALLOWLIST = Path("scripts/ci/container-allowlist.json")
GATE_SEVERITIES = {"HIGH", "CRITICAL"}
# The reranker has many more results than the other runtime images.
SARIF_SHARDS = {"reranker": 4, "reranker-base": 4}


def exception_keys(group):
    for row in group["packages"]:
        for advisory in row["advisories"]:
            for image in group["images"]:
                yield image, row["type"], row["name"], row["version"], advisory


def exceptions(path):
    """Read the reviewed image, package version and advisory exceptions."""
    entries = {}
    for group in json.loads(path.read_text()):
        expiry = date.fromisoformat(group["expires"])
        if (
            expiry.isoformat() != group["expires"]
            or not group["reason"].strip()
        ):
            raise ValueError("An allowlist group needs an ISO date and reason")
        for key in exception_keys(group):
            if not all(isinstance(part, str) and part.strip() for part in key):
                raise ValueError("Allowlist entries need an exact finding key")
            if key in entries:
                raise ValueError(f"Duplicate allowlist entry: {key}")
            entries[key] = expiry
    return entries


def evaluate(image, report, allowlist, today):
    """Count reports and return unique fixable findings with no exception."""
    if (
        report["SchemaVersion"] != 2
        or report["ArtifactType"] != "container_image"
    ):
        raise ValueError("Unexpected Trivy image report")
    reported = Counter()
    fixable = set()
    for result in report.get("Results") or ():
        for finding in result.get("Vulnerabilities") or ():
            severity = finding["Severity"]
            reported[severity] += 1
            if (
                severity in GATE_SEVERITIES
                and (finding.get("FixedVersion") or "").strip()
            ):
                fixable.add(
                    (
                        image,
                        result["Type"],
                        finding["PkgName"],
                        finding["InstalledVersion"],
                        finding["VulnerabilityID"],
                    )
                )
    blocked = {key for key in fixable if allowlist.get(key, date.min) < today}
    return reported, fixable, blocked


def gate(image, path):
    report = json.loads(path.read_text())
    today = datetime.now(UTC).date()
    reported, fixable, blocked = evaluate(
        image, report, exceptions(ALLOWLIST), today
    )
    print(f"### Trivy · {image}\n")
    print(f"Image: `{report['ArtifactName']}`\n")
    for severity in ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"):
        print(f"- {severity} reports: {reported[severity]}")
    print(f"- Unique fixable HIGH/CRITICAL: {len(fixable)}")
    print(f"- Active exceptions: {len(fixable - blocked)}")
    print(f"- Blocking findings: {len(blocked)}")
    for _, kind, package, version, advisory in sorted(blocked):
        print(f"  - `{advisory}` · `{package} {version}` ({kind})")
    return int(bool(blocked))


def anchor_result(result, image, source, line):
    identity = result["message"]["text"].splitlines()[:2]
    fingerprint = json.dumps([image, result["ruleId"], identity])
    digest = hashlib.sha256(fingerprint.encode()).hexdigest()
    result["partialFingerprints"] = {"primaryLocationLineHash": f"{digest}:1"}
    for location in result["locations"]:
        location["physicalLocation"] = {
            "artifactLocation": {"uri": source},
            "region": {"startLine": line},
        }
    return digest


def compact_sarif_rules(shard):
    driver = shard["tool"]["driver"]
    rules = driver.get("rules", [])
    indexes = sorted({result["ruleIndex"] for result in shard["results"]})
    indexed = {previous: current for current, previous in enumerate(indexes)}
    # The raw JSON artifact retains the full advisory text. SARIF keeps the
    # title, severity, link and package details for GitHub's upload limit.
    compact = [
        {
            key: value
            for key, value in rules[index].items()
            if key not in {"fullDescription", "help"}
        }
        for index in indexes
    ]
    shard["tool"] = {**shard["tool"], "driver": {**driver, "rules": compact}}
    for result in shard["results"]:
        result["ruleIndex"] = indexed[result["ruleIndex"]]


def anchor_sarif(image, source, line, path):
    """Anchor Trivy alerts to deployment files and respect GitHub's cap."""
    report = json.loads(path.read_text())
    (run,) = report["runs"]
    count = SARIF_SHARDS.get(image, 1)
    shards = [
        {
            **run,
            "automationDetails": {"id": f"trivy/{image}-{number}/"},
            "results": [],
        }
        for number in range(count)
    ]
    for result in run.get("results") or ():
        digest = anchor_result(result, image, source, line)
        shards[int(digest[:8], 16) % count]["results"].append(result)
    if any(len(shard["results"]) > 5_000 for shard in shards):
        raise ValueError("Split this image into more code scanning categories")
    for shard in shards:
        compact_sarif_rules(shard)
    report["runs"] = shards
    path.write_text(json.dumps(report, separators=(",", ":")) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("gate")
    check.add_argument("image")
    check.add_argument("report", type=Path)
    sarif = commands.add_parser("sarif")
    sarif.add_argument("image")
    sarif.add_argument("source")
    sarif.add_argument("line", type=int)
    sarif.add_argument("report", type=Path)
    options = parser.parse_args()
    if options.command == "gate":
        return gate(options.image, options.report)
    anchor_sarif(options.image, options.source, options.line, options.report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
