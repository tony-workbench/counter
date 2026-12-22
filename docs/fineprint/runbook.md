# Fine Print runbook

## Operate

- Start: `python3 -m counter serve` (web page `/fineprint/`, API under `/api/`). Data lives in `COUNTER_HOME`.
- Health: `GET /api/status` answers; `printf '1. Cancellation\nCancel in writing at least 30 days before renewal.\n' | python3 -m counter.fineprint --home "$(mktemp -d)" review -`
  must print a "Cancellation requirement" card with those words and exit 0.
- Evaluation: `sh eval/fineprint/check.sh` re-runs every batch, validates every published number in
  `evidence/fineprint/claims.json`, and exits non-zero on an unmet measurable target (1) or a claim that no
  longer matches its evidence (2).
- Tests: `PYTHONPATH=.:tests python3 -W ignore -m unittest discover -s tests -p 'test_fineprint_*.py'`.
- A document counts as one unit for every 50 pages (`data.billing`).

## Pause (kill switch)

| Switch | Effect |
|---|---|
| `capability:fineprint` | every Fine Print endpoint refuses with `Paused`; stored documents and results stay |
| `rule:fineprint.<type>` (for example `rule:fineprint.price_increase`) | that clause type is not shown; each result lists it in `missing` as switched off |

```python
from counter.core import controls
controls.switch_off(kit.db, "capability:fineprint", "operator: reason")
controls.switch_on(kit.db, "capability:fineprint")
controls.switch_off(kit.db, "rule:fineprint.price_increase", "operator: false alarms reported")
```

Pausing never deletes data. Reminders already scheduled stay; users can still download their `.ics` files.

## Stop conditions (automatic pause)

| Condition | Where it fires |
|---|---|
| `forged_quote` | before a review result is built, a card whose quote is not exactly in the stored document text pauses `capability:fineprint` and nothing is shown |
| `unknown_rule_as_deadline` | not reachable by design: a reminder is created only from a date the user entered and confirmed; a card without a date basis stays `to_confirm` |

Also stop and review by hand if any of these is reported: a result calling a contract or clause valid,
invalid or enforceable; data from another workspace in a result; a reminder created without the user's
confirmation.

## Resume

```python
controls.resume(kit.db, "capability:fineprint", {
    "impact_review": "<which workspaces and results showed the problem>",
    "fix": "<change that removes the cause; bump RULE_VERSION if rules changed>",
    "independent_retest": "<who re-ran sh eval/fineprint/check.sh and the tests, and the result>",
    "user_correction": "<what users were told, which results were re-run, or 'not_needed: reason'>",
})
```

## Recover

- Wrong value or page text: the user corrects it on the result (`/results/<id>/correct`); the old result is
  marked stale, the rules run again, and the changes are listed.
- Missing page or exhibit: the user pastes it as a new version (`/fineprint/documents` with `document_ref`),
  and the contract is read again.
- Moving to another device: the user saves the file (`GET /fineprint/data/export`) and loads it in the new
  workspace (`POST /fineprint/data/import`). A lost browser token cannot be recovered.
- Delete everything for a document: `POST /fineprint/purge` with `confirm: "purge"`; check
  `remaining_traces` is all zero and `complete` is true. If the user chose `keep_linked: true`, the kept
  links and notice-proof files are listed in `kept_linked_records`; a second purge of the same
  `document_ref` removes them. Workspace deletion removes Fine Print data with the rest.
- Metrics: each review and batch records `task_completed`; a review in a workspace that already
  has a Fine Print result records `next_use`. Values never hold a document reference, because the metrics table is kept after a purge.
- Regression set: `eval/fineprint/regression.json` is append-only; `tests/test_fineprint_regression.py`
  replays it. Add a case by appending an entry; never edit or remove one.
- Held-out set: `eval/fineprint/heldout/` is frozen (`freeze.json`); it is scored with the verbatim rule
  copies in `frozen_rules/`. Never tune rules on it; after a rule change write a new held-out set.
- Rules changed: bump `RULE_VERSION`, run `python3 eval/fineprint/run.py`, commit the regenerated evidence
  and `test-report.md` together. Run `sh eval/fineprint/check.sh` twice and check the published files did
  not change between the runs.
