"""Enforce reviewed exceptions for Trivy's rendered Kubernetes findings."""

import argparse
import json
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

from scripts.ci.container_scan import has_exception

ALLOWLIST = Path("scripts/ci/chart-config-allowlist.json")
REGISTRY_RULE = "KSV-0125"


def exception_keys(group):
    for row in group["findings"]:
        image = row.get("image", "")
        rule = row["id"]
        if (rule == REGISTRY_RULE) != bool(image):
            raise ValueError(
                "Registry exceptions need an exact image reference"
            )
        for profile in row["profiles"]:
            yield profile, rule, row["message"], image


def exceptions(path):
    entries = {}
    for group in json.loads(path.read_text()):
        expiry = date.fromisoformat(group["expires"])
        if (
            expiry.isoformat() != group["expires"]
            or not group["reason"].strip()
        ):
            raise ValueError("A chart exception needs an ISO date and reason")
        for key in exception_keys(group):
            if not all(part.strip() for part in key[:3]):
                raise ValueError("Chart exceptions need an exact finding key")
            if key in entries:
                raise ValueError(f"Duplicate chart exception: {key}")
            entries[key] = expiry
    return entries


def reported_image(finding):
    # Trivy includes the affected container's image in the registry finding.
    lines = finding["CauseMetadata"].get("Code", {}).get("Lines") or []
    images = [
        line["Content"].strip().removeprefix("image: ").strip("\"'")
        for line in lines
        if line["IsCause"] and line["Content"].lstrip().startswith("image: ")
    ]
    return images[0] if len(images) == 1 else ""


def findings(report):
    if report["SchemaVersion"] != 2 or report["ArtifactType"] != "filesystem":
        raise ValueError("Unexpected Trivy chart report")
    for result in report.get("Results") or ():
        if result["Class"] != "config" or result["Type"] != "kubernetes":
            raise ValueError("Expected only Kubernetes configuration findings")
        profile = Path(result["Target"]).stem
        for finding in result.get("Misconfigurations") or ():
            rule = finding["ID"]
            image = reported_image(finding) if rule == REGISTRY_RULE else ""
            yield (profile, rule, finding["Message"], image), finding


def gate(report, allowlist, today):
    counts = Counter()
    blocked = []
    unmatched = set(allowlist)
    for key, finding in findings(report):
        counts[finding["Severity"]] += 1
        unmatched.discard(key)
        if not has_exception(key, allowlist, today):
            profile, rule, _, _ = key
            line = finding["CauseMetadata"].get("StartLine")
            blocked.append((profile, rule, line or 0))
    total = counts.total()
    print("### Trivy · rendered charts\n")
    print(f"- Findings: {total}")
    print(f"- Active exceptions: {total - len(blocked)}")
    print(f"- Blocking findings: {len(blocked)}")
    for severity, count in sorted(counts.items()):
        print(f"  - {severity} reports: {count}")
    for profile, rule, line in sorted(blocked):
        location = f"{profile}.yaml:{line}" if line else f"{profile}.yaml"
        print(f"  - `{rule}` · `{location}`")
    if unmatched:
        print(f"- Stale chart exception keys: {len(unmatched)}")
        by_rule = Counter((profile, rule) for profile, rule, _, _ in unmatched)
        for (profile, rule), count in sorted(by_rule.items()):
            print(f"  - Remove {count} unused `{rule}` keys for `{profile}`.")
    return int(bool(blocked or unmatched))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--date", type=date.fromisoformat)
    options = parser.parse_args()
    return gate(
        json.loads(options.report.read_text()),
        exceptions(ALLOWLIST),
        options.date or datetime.now(UTC).date(),
    )


if __name__ == "__main__":
    raise SystemExit(main())
