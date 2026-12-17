"""Write the changed-line result from diff-cover's JSON report."""

import json
import sys
from pathlib import Path


def main() -> None:
    report = json.loads(Path(sys.argv[1]).read_bytes())
    changed = report["total_num_lines"]
    if changed == 0:
        print("Changed-line coverage: **N/A** (no executable changed lines)")
    else:
        covered = changed - report["total_num_violations"]
        print(
            f"Changed-line coverage: **{covered / changed:.2%}** "
            f"({covered}/{changed} executable changed lines)"
        )


if __name__ == "__main__":
    main()
