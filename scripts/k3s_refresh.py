"""Start k3s catalog refresh from the pinned operator checkout."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if __name__ == "__main__":
    if sys.argv[2:] == ["--record-interruption"]:
        from search.operations.deployment import k3s_refresh_status

        raise SystemExit(k3s_refresh_status.record_interruption())
    from search.operations.deployment.k3s_refresh import main

    raise SystemExit(main())
