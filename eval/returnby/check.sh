#!/bin/sh
# Return By release check: regenerate the frozen dataset (must be byte-identical), run the unit tests, the 200-email
# evaluation and the sensitivity check. Exits non-zero if anything fails or a measurable target is unmet.
# Scratch files go to a private temporary directory (mktemp -d), never a fixed /tmp path, so two runs cannot collide.
set -e
cd "$(dirname "$0")/../.."
SCRATCH=$(mktemp -d "${TMPDIR:-/tmp}/returnby-check.XXXXXX")
trap 'rm -rf "$SCRATCH"' EXIT INT TERM
export PYTHONDONTWRITEBYTECODE=1
if [ -z "$COUNTER_HOME" ]; then COUNTER_HOME="$SCRATCH/dk-home"; export COUNTER_HOME; fi
cp eval/returnby/data/emails.json "$SCRATCH/emails.before.json" 2>/dev/null || true
"${PYTHON:-python3}" eval/returnby/gen.py
if [ -f "$SCRATCH/emails.before.json" ] && ! cmp -s "$SCRATCH/emails.before.json" eval/returnby/data/emails.json; then
  echo "dataset changed on regeneration: the generator is not deterministic or was edited (bump DATASET_VERSION)" >&2
  exit 1
fi
"${PYTHON:-python3}" eval/returnby/run_tests.py > /dev/null
# the harness must catch a product broken on purpose
if "${PYTHON:-python3}" eval/returnby/run.py --batch mutation-check --mutate start-day > /dev/null 2>&1; then
  echo "sensitivity check failed: a broken start-day rule was not detected" >&2
  exit 1
fi
"${PYTHON:-python3}" eval/returnby/run.py --batch eval-200
echo "Return By checks passed."
