# Return By runbook

## Operate

- Start: `python3 -m counter serve` (page `/returnby/`, API under `/api/`). Data lives in `COUNTER_HOME`.
- Health: `GET /api/health` answers `{"ok": true}`; `python3 -m counter ops status` lists the switches.
- Release check: `sh eval/returnby/check.sh` (dataset must regenerate identically, unit tests, the 200-order
  evaluation with its targets, and a sensitivity check that a broken rule is caught). Non-zero exit = do not release.
  Scratch files go to a private `mktemp -d` folder; the published files (`evidence/returnby/*`,
  `docs/returnby/test-report.md`) hold no timestamps or timings, so a second run leaves them byte-identical.
- Tests only: `python3 -m unittest discover -s tests -p 'test_returnby_*.py'`.
- Reminders are delivered by the shared reminder job (`core.reminders.deliver_due`). If a notification fails
  (`COUNTER_NOTIFY_FAIL=1` makes it fail), the reminder stays in the app as a to-do.

## Pause (kill switch)

```python
from counter.core import controls
controls.switch_off(kit.db, "capability:returnby", "operator: reason")   # every Return By endpoint refuses
controls.switch_on(kit.db, "capability:returnby")                        # after a manual pause
controls.switch_off(kit.db, "source:store_rules", "rules unreliable")  # keep Return By up, give no dates
```

Pausing never deletes data. With `source:store_rules` off (or the rules unreadable), Return By still saves
orders and accepts evidence; results are `incomplete`, items `to_confirm`, and no reminders are created.

## Stop conditions (automatic pause)

| condition | where it fires |
|---|---|
| `unknown_rule_as_deadline` | the final display guard (`service.display_guard`) finds an item about to be shown as a confirmed deadline (or a confirmed exclusion) without a single agreed reading, a final action and a verified policy or order-terms quote. The item is downgraded in that result and `capability:returnby` is paused. |

A share or result read across workspaces is refused with `PermissionError` (Return By checks the workspace on
every `result_id` it accepts); it is refused, not a pause.

## Resume

```python
controls.resume(kit.db, "capability:returnby", {
    "impact_review": "<which workspaces and results showed the item; list them from the audit entry>",
    "fix": "<the rule or data fix and its RULE_VERSION>",
    "independent_retest": "<sh eval/returnby/check.sh output, and the new regression test>",
    "user_correction": "<how affected people were told, or not_needed: reason>",
})
```

## Recover after the rules could not be read

1. Restore the source: `controls.switch_on(kit.db, "source:store_rules")`. Switching an "off" source back on emits
   `source.restored` with payload `{"source": "store_rules"}` in the same transaction; Return By's handler
   `returnby.rematch_on_restore` re-checks incomplete saved orders when the outbox queue runs.
2. If the lookup recovered without the switch, emit the event with `controls.source_restored(kit.db, "store_rules")`,
   or call `counter.returnby.service.rematch(kit, workspace_id)`; people can also press **Re-check saved orders**
   on the page (`POST /returns/rematch`).
3. Saved `incomplete` orders are re-resolved; reminders are created once per item (dedup keys); repeated events
   do not create duplicates. Each rematched result shows what changed.

## When a store changes its rules

The person adds the new rules with the date they took effect. Orders placed on or after that date use the new rules,
earlier ones keep theirs, and each saved order that changes shows what changed and why (to-do `rbpolicy:`).

## Stop rules for operators

- Stop publishing numbers when `check.sh` fails or a published number is not in `evidence/returnby/claims.json`.
- Stop if any confirmed date is too late in the evaluation (target 0).
- Never present `conservative` or `to_confirm` as a confirmed deadline in any text, page or message.

## Sharing, batch import and refunds

| what | how | recorded as |
|---|---|---|
| Sharing | a redacted list (`POST /returns/share`) | |
| Batch import | `POST /returns/batch`: up to 20 orders, one saved result each, no duplicate reminders | `next_use`, with `prompted` or `unprompted` |
| Refund follow-up | refund stages per item, fees; an unexplained difference becomes a follow-up | `refund`, only when the person confirms the money arrived |
