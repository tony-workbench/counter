"""Export, import, check or delete what is in the user's book.

python3 skills/policybook/scripts/book_file.py export [--format json|csv|jsonld] [--store "STORE NAME"] [--out FILE]
python3 skills/policybook/scripts/book_file.py import FILE
python3 skills/policybook/scripts/book_file.py validate FILE
python3 skills/policybook/scripts/book_file.py delete ["STORE NAME"] [--version-id ID]     ask the user before running this one
"""
from __future__ import annotations

import sys

from _client import ROOT  # noqa: F401 - puts the repository on the path


def main() -> int:
    from counter.policybook.cli import main as cli
    if len(sys.argv) < 2 or sys.argv[1] not in ("export", "import", "validate", "delete"):
        print(__doc__)
        return 0 if sys.argv[1:] in (["-h"], ["--help"]) else 2
    return cli(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
