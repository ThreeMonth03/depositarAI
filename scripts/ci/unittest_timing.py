"""Report whether the host unittest supports per-test durations."""

import sys


def main():
    supported = sys.version_info >= (3, 12)
    version = ".".join(map(str, sys.version_info[:3]))
    durations = "25" if supported else "unavailable"
    print(
        f"CI_TIMING interpreter=host python={version} durations={durations} "
        "shared_fixtures=unknown residual=unknown"
    )
    return 0 if supported else 1


if __name__ == "__main__":
    raise SystemExit(main())
