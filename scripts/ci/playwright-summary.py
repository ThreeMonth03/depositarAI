"""Print the CI counters from the Playwright JSON reporter."""

import json
from pathlib import Path


def main() -> None:
    stats = json.loads(Path("web/test-results/results.json").read_text())[
        "stats"
    ]
    counts = " ".join(
        f"{key}={stats[key]:d}"
        for key in ("expected", "skipped", "unexpected", "flaky")
    )
    print(f"CI_PLAYWRIGHT {counts}")


if __name__ == "__main__":
    main()
