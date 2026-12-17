"""Check the scan results for the security gate or SARIF publication."""

import argparse
import os


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("aggregate", "publish"))
    mode = parser.parse_args().mode

    scan = os.getenv("SCAN_RESULT", "")
    images = os.getenv("SELECTED_IMAGES", "")
    scan_passed = scan == "success" or (scan == "skipped" and images == "[]")
    if mode == "publish":
        if scan_passed:
            return 0
        print(
            "::error::Image matrix did not pass. "
            "Inspect the Trivy image jobs for details."
        )
        return 1

    inventory = os.getenv("INVENTORY_RESULT", "")
    chart = os.getenv("CHART_RESULT", "")
    status = 0
    if inventory != "success" or chart != "success":
        print(
            f"::error::Inventory result is {inventory} and chart scan result "
            f"is {chart}. Inspect those jobs for details."
        )
        status = 1
    if not scan_passed:
        print(
            f"::error::Image matrix result is {scan}. "
            "Inspect the Trivy image jobs for details."
        )
        status = 1
    return status


if __name__ == "__main__":
    raise SystemExit(main())
