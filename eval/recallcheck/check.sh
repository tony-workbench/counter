#!/bin/sh
# Run the Recall Check evaluation and validate every published number.
# Exits non-zero when a measurable target is not met or a claim does not match its evidence file.
set -e
cd "$(dirname "$0")/../.."
"${PYTHON:-python3}" eval/recallcheck/run.py > /dev/null
"${PYTHON:-python3}" eval/recallcheck/run.py --check
