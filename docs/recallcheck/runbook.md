# Recall Check: runbook

## Operate

| task | how |
|---|---|
| Run the service | `python3 -m counter serve` (page `/recallcheck/`, API under `/api/recalls/...`) |
| See source status | `python3 -m counter.recallcheck sources` or `GET /api/recalls/sources` |
| Live mode | `COUNTER_LIVE_RECALLS=1`: the official interfaces are queried for every check, entered notices are not used |
| Mark a live source reviewed | add `{license, coverage, updates, retractions: true, reviewed_by, reviewed_on, note}` to `sources.LIVE_REVIEWS[<source>]` only after reading the real terms; until then results say "unreviewed source" and no alerts are sent |
| Batch check | `python3 -m counter.recallcheck batch --file items.json --notices notices.json` or `POST /api/recalls/batch` |
| Treat a source as failed | `COUNTER_RECALL_FAIL=cpsc_recalls` (comma list) |
| Pin the clock | `COUNTER_NOW=YYYY-MM-DDTHH:MM:SSZ` (UTC) |
| Check the evaluation | `sh eval/recallcheck/check.sh` |

Sources are registered at start-up with coverage and permitted use. Entered notices do not age. In live mode a source has a
30-day freshness limit, and a stale one gives "Could not complete", never "No match".

## Pause with a kill switch

```python
from counter.core import controls
controls.switch_off(kit.db, "source:nhtsa_recalls", "maintenance")   # one source: its checks become "Could not complete"
controls.switch_off(kit.db, "capability:recallcheck", "incident")    # the whole product: calls answer 503 Paused
controls.switch_on(kit.db, "source:nhtsa_recalls")                   # back on (not for a paused stop condition)
```

## Stop conditions

| condition | trigger | effect |
|---|---|---|
| `false_safety_claim` | the program's own text (template, rules) about to be shown would say an item is safe, never recalled, not recalled, recall-free, not affected or that no recall exists | the output is blocked, nothing is stored, `capability:recallcheck` is paused; every Recall Check call answers Paused |

A slip in the summary of a wording model passed to `Toolkit` is not a stop condition: the summary is discarded, the template
summary is shown and the event `recallcheck.model_summary_discarded` is logged with the phrases found.

Resume only after all four steps, each with a reference:

```python
controls.resume(kit.db, "capability:recallcheck", {
    "impact_review": "what was about to be shown, to whom (audit log: stop_condition)",
    "fix": "the rule, wording or input filter changed, with its regression case",
    "independent_retest": "sh eval/recallcheck/check.sh run by someone else",
    "user_correction": "not_needed: the output was blocked before display"})
```

## Recover

| symptom | cause | action |
|---|---|---|
| Every check says "Could not complete" | a source switched off, or `COUNTER_RECALL_FAIL` set | switch the source on, unset the variable |
| Calls answer 503 Paused | kill switch or stop condition | read the audit log; switch on, or resume with every step |
| A notice was withdrawn | the official page says so | the user deletes the entry; everything that came from it goes with it |
| A user reports a wrong value | a typing slip | the user corrects it (`POST /api/results/<id>/correct`); the old result is marked out of date and its reminders are revoked |
| Evaluation fails | a target or claim is off | read `docs/recallcheck/failures.md` (five-stage trace), fix, add a regression case |
| An FDA food or drug match | enforcement records are background only | one to-do "Recall: confirm on FDA's page"; remedy tracking is refused |
| A user deletes an item | user request | `POST /recalls/items/delete` purges the label, its results, alerts and to-dos; a notice or a result has its own delete call |
