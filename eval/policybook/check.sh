#!/bin/sh
# Store Policy Book: regenerate the synthetic pages, run the evaluation, check that it reproduces, run the tool's tests.
set -e
cd "$(dirname "$0")/../.."
"${PYTHON:-python3}" eval/policybook/gen.py
"${PYTHON:-python3}" eval/policybook/run.py
"${PYTHON:-python3}" eval/policybook/run.py --verify
"${PYTHON:-python3}" -m unittest discover -s tests -p 'test_policybook_*.py'
