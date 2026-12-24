"""Enforce reviewed exceptions for Trivy's rendered Kubernetes findings."""

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.ci.source import exception_list

ALLOWLIST = Path("scripts/ci/images/chart-config-allowlist.json")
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


def gate(report, allowlist):
    counts = Counter()
    blocked = []
    unmatched = set(allowlist)
    for key, finding in findings(report):
        counts[finding["Severity"]] += 1
        unmatched.discard(key)
        if not allowlist.get(key):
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
    options = parser.parse_args()
    return gate(
        json.loads(options.report.read_text()),
        exception_list.read(ALLOWLIST, exception_keys),
    )


if __name__ == "__main__":
    raise SystemExit(main())
