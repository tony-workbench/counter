"""Return By for an assistant: the same commands as `python3 -m counter.returnby`, from any folder, as JSON.

  python3 skills/returnby/scripts/returnby.py store add "STORE" --policy policy.txt
  python3 skills/returnby/scripts/returnby.py order order.eml
Run it with --help for every command. Data stays in COUNTER_HOME or ./.counter-data on this computer.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from counter.returnby.cli import main  # noqa: E402

if __name__ == "__main__":
    args = sys.argv[1:]
    sys.exit(main(args if not args or {"-h", "--help", "--json"} & set(args) else args + ["--json"]))
