#!/usr/bin/env bash
# One command, no account, no network: run every check on a fresh temp copy of this folder.
# Every step runs even if an earlier one fails; the summary lists each step, and any failure
# exits non-zero. Usage: ./verify.sh   (about two minutes)
set -uo pipefail
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
WORK="$(mktemp -d -t counter-verify.XXXXXX)"
trap '"$PY" -c "import shutil, sys; shutil.rmtree(sys.argv[1], ignore_errors=True)" "$WORK" || true' EXIT
# fresh copy: no git data, no local data, no compiled files
"$PY" - "$PWD" "$WORK/repo" <<'PYEOF'
import shutil, sys
shutil.copytree(sys.argv[1], sys.argv[2], ignore=shutil.ignore_patterns(".git", ".counter-data", "__pycache__", "*.pyc", ".cache", "*.local.json"))
PYEOF
cd "$WORK/repo"
export PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1
echo "== Python: $("$PY" --version 2>&1)"
SUMMARY=()
FAILED=0
step() {  # step "name" command...
  local name="$1"; shift
  echo "== $name"
  if COUNTER_HOME="$(mktemp -d "$WORK/home.XXXXXX")" "$@"; then SUMMARY+=("PASS  $name"); else SUMMARY+=("FAIL  $name"); FAILED=$((FAILED + 1)); fi
}
evals() {  # each tool's evaluation, then the evidence must match what is committed, byte for byte
  local p ok=0
  for p in $("$PY" -c "from counter import PRODUCTS; print(' '.join(PRODUCTS))") purchase; do
    sh "eval/$p/check.sh" > "$WORK/eval-$p.log" 2>&1 || { echo "eval $p failed, see log below"; tail -20 "$WORK/eval-$p.log"; ok=1; }
  done
  "$PY" - "$OLDPWD" "$PWD" <<'PYEOF' || ok=1
import filecmp, sys
from pathlib import Path
old, new = Path(sys.argv[1]), Path(sys.argv[2])
files = sorted({p.relative_to(r) for r in (old, new) for p in [*(r / "evidence").rglob("*.json"), *(r / "docs").glob("*/test-report.md")]})
bad = [str(f) for f in files if not (old / f).is_file() or not (new / f).is_file() or not filecmp.cmp(old / f, new / f, shallow=False)]
print(f"{len(files)} evidence files and generated test reports identical to the committed ones" if not bad else "differs: " + ", ".join(bad))
sys.exit(1 if bad else 0)
PYEOF
  return $ok
}
tests() {  # unit tests by pattern; a skipped test checks nothing, so a skip fails the step (scripts/run_tests.py)
  "$PY" scripts/run_tests.py -s tests -p "$1"
}
english() {  # every page, script, doc, workflow, picture and data file is English only (scripts/english_only.py)
  "$PY" scripts/english_only.py .
}
step "1/6 Unit and integration tests (a skipped test fails)" tests "test*.py"
step "2/6 Six evaluations rerun; evidence and test reports identical to the committed files" evals
step "3/6 Every claimed number checked against its evidence (README and docs too)" "$PY" -m counter validate
step "4/6 One purchase carried across the tools by accepted hand-offs, from an empty workspace" tests test_handoff_chain.py
step "5/6 No seller, store, policy, order or label data in the package, the site or the Skills" tests "test*no*data.py"
step "6/6 English only in code, pages, docs, workflows and data files" english
cd "$OLDPWD" 2>/dev/null || true
echo "== Summary"
printf '%s\n' "${SUMMARY[@]}"
if [ "$FAILED" -eq 0 ]; then echo "== All checks passed."; else echo "== $FAILED step(s) failed."; exit 1; fi
