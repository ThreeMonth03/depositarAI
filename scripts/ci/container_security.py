"""Check the inventory, chart scan and image matrix for the security gate."""

import os


def main() -> int:
    scan = os.getenv("SCAN_RESULT", "")
    images = os.getenv("SELECTED_IMAGES", "")
    scan_passed = scan == "success" or (scan == "skipped" and images == "[]")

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
