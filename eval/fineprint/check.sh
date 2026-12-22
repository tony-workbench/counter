#!/bin/sh
# Run the Fine Print evaluation and fail (exit 1) if a gating target is not met. Held-out and real-document recall and
# value targets are reported in docs/fineprint/test-report.md, never gated (REPORTED_NOT_GATED in run.py).
set -e
cd "$(dirname "$0")/../.."
"${PYTHON:-python3}" eval/fineprint/run.py --check > /dev/null
echo "Fine Print evaluation: every gating target met; held-out and real-document results, misses included, are in docs/fineprint/test-report.md"
