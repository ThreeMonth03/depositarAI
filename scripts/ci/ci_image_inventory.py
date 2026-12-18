"""Record the package inventories of a staged CI lock environment."""

import json
from pathlib import Path


def main() -> None:
    entries = {
        str(path.parent): json.loads(path.read_text())
        for path in sorted(Path.cwd().glob("**/packages.json"))
        if "node_modules" not in path.parts
    }
    Path("inventory.json").write_text(json.dumps(entries, indent=2) + "\n")


if __name__ == "__main__":
    main()
