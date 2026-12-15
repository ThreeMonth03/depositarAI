"""Start k3s catalog refresh from the pinned operator checkout."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from search.operations.deployment.k3s_refresh import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
