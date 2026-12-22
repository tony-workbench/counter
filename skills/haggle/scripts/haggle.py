"""Haggle for an assistant: the same commands as `python3 -m counter.haggle`, from any folder, as JSON.

  python3 skills/haggle/scripts/haggle.py check --item "ITEM" --budget 300 --quote quote.txt --seller "SELLER"
  python3 skills/haggle/scripts/haggle.py list
Run it with --help for every command. Data stays in COUNTER_HOME or ./.counter-data on this computer.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from counter.haggle.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
