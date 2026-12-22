"""Fine Print for an assistant: the same commands as `python3 -m counter.fineprint`, from any folder, as JSON.

  python3 skills/fineprint/scripts/fineprint.py review contract.txt --title "Gym membership"
  python3 skills/fineprint/scripts/fineprint.py list
Run it with --help for every command. Data stays in COUNTER_HOME or ./.counter-data on this computer.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from counter.fineprint.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
