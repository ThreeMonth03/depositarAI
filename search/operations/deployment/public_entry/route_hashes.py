"""Hash selected public-entry assets using the target checkout's renderer."""

import hashlib
import json
import sys
from pathlib import Path


def main():
    # Rollback can render a checkout different from the running deploy CLI.
    sys.path.insert(0, str(Path.cwd()))
    from search.operations.deployment.public_entry.profile import (
        load_public_entry_config,
        render_public_entry,
    )

    config = load_public_entry_config(Path(sys.argv[1]))
    assets = render_public_entry(config)["assets"]
    print(
        json.dumps(
            {
                name: hashlib.sha256(assets[name].encode("utf-8")).hexdigest()
                for name in sys.argv[2:]
                if name in assets
            }
        )
    )


if __name__ == "__main__":
    main()
