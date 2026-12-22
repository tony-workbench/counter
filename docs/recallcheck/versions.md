# Recall Check: versions

| item | version | where |
|---|---|---|
| Rules | `recallcheck-rules-2026.12.2` | `counter/recallcheck/engine.py` `RULE_VERSION` |
| Saved file | `recallcheck-data/1` | `counter/recallcheck/notices.py` `DATA_FORMAT` |
| Evaluation set (synthetic) | `recallcheck-eval-2026.12.1`, seed 2612 | `eval/recallcheck/gen.py` |
| Evaluation notices (synthetic) | `fixture-2026-12-12.2` | `eval/recallcheck/fixture_specs.py` |

Each result records the rule version, and each checked source records a digest of the notices compared
(`result_sources`). A correction re-runs the current rules and marks the earlier result out of date.

## Changes

| version | change |
|---|---|
| rules 2026.12.2 | The notices compared are the ones entered in the workspace; gaps in an entry give "possibly related" (regression R15 to R21); "no notices to compare with yet" (R13) |
| rules 2026.12.1 | First version: CPSC, NHTSA, openFDA as background, saved labels, alerts, the `false_safety_claim` stop |

To change rules: bump `RULE_VERSION`, add a regression case, run `sh eval/recallcheck/check.sh`, and note it here.
To change the evaluation notices: edit `eval/recallcheck/fixture_specs.py`, bump `FIXTURE_VERSION`, run
`python3 eval/recallcheck/build_fixtures.py`, then the tests and the evaluation.
