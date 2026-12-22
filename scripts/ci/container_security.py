"""Check the inventory, chart scan and image matrix for the security gate."""

import os


def main() -> int:
    inventory = os.getenv("INVENTORY_RESULT", "")
    chart = os.getenv("CHART_RESULT", "")
    status = 0
    if inventory != "success" or chart != "success":
        print(
            f"::error::Inventory result is {inventory} and chart scan result "
            f"is {chart}. Inspect those jobs for details."
        )
        status = 1
    for label, result, images in (
        ("Image", "SCAN_RESULT", "SELECTED_IMAGES"),
        ("Release image", "RELEASE_RESULT", "RELEASE_IMAGES"),
    ):
        scan = os.getenv(result, "")
        nothing_selected = os.getenv(images, "") == "[]"
        if scan != "success" and not (scan == "skipped" and nothing_selected):
            print(
                f"::error::{label} matrix result is {scan}. "
                "Inspect the Trivy image jobs for details."
            )
            status = 1
    return status


if __name__ == "__main__":
    raise SystemExit(main())
