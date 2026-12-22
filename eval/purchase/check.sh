#!/bin/sh
# Play every stored whole-purchase set again with no key, rewrite the evidence and the report, and check the targets.
# Then play the recorded purchase of the home page and compare it with the stored recording.
set -e
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1
"${PYTHON:-python3}" eval/purchase/run.py > /dev/null
"${PYTHON:-python3}" eval/purchase/check.py
"${PYTHON:-python3}" scripts/record_purchase.py --check
