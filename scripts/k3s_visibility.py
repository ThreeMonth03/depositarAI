"""Run k3s withdrawal operations from the pinned operator checkout."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from search.operations.deployment.k3s_visibility import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
