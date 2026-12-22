# Return By

Tells you the last day to return each item of an order. You enter the order and the store's return rules; it gives, per
item, the final action (request the return, ship it back, or have it arrive at the store), the last day, and how sure
that day is, in words:

- **Deadline from the policy text** (`confirmed`): every reading of the rules gives the same date and action.
- **Conservative reminder, not a confirmed deadline** (`conservative`): the rules allow several readings; the
  earliest is used and every reading is listed.
- **To confirm** (`to_confirm`): something is missing; there is no deadline, only what to add.

It uses the rules in force on the purchase date, checks exclusions (final sale, opened, custom, excluded kinds) first,
applies category, membership and holiday rules only as written, shows a marketplace seller's order-specific terms side
by side with the general policy, and quotes the exact words it relied on. **It never submits anything for you.**

## What you enter

| | Paste | Or type |
|---|---|---|
| The order | the order email or receipt text, or an `.eml` file | store, order date, and for each item its name, delivery date and kind |
| The store's rules | the policy text from the store's return page | days, what they are counted from, exceptions per kind, kinds that cannot be returned, final sale, holiday orders, member days, and the date the rules took effect |

You can paste and type together: a typed value wins, and a difference is noted. A store can have several sets of rules
with different start dates. Everything stays in your workspace, can be changed or deleted, and can be saved to and loaded
from one JSON file.

## Worked run

Put in your own store, dates and items. `policy.txt` holds the store's policy text:

```text
You can return most items within 30 days of delivery. Electronics must be returned within 15 days of delivery.
Final sale items cannot be returned.
```

```console
$ python3 -m counter.returnby store add "My store" --policy policy.txt
$ python3 -m counter.returnby order --store "My store" --ordered 2026-12-01 \
    --item "Headphones; delivered 2026-12-04; electronics" --item "Shoes; delivered 2026-12-04" --today 2026-12-05
My store
  Headphones (headphones): Yes: must arrive at the merchant by 2026-12-18 (conservative, not a confirmed deadline).
      Conservative reminder, not a confirmed deadline
      "You can return most items within 30 days of delivery." (policy text)
      "Electronics must be returned within 15 days of delivery." (policy text)
  ...
```

The text does not say whether delivery day is day 1, so the earlier date (Dec 18) is used. On the page, the two fields
of the first screen take the same text.

## Use it

| where | how |
|---|---|
| Web | `python3 -m counter serve`, then `/returnby/`. Reminders (3 days before by default, changeable) appear in the page's To do list; refunds are tracked per item. |
| CLI | `python3 -m counter.returnby --help`: `store add`, `store list`, `store delete`, `order`, `orders`, `orders delete`, `fix`, `refund`, `import`, `export`; add `--json` for the whole answer |
| Skill | `skills/returnby/SKILL.md` with `skills/returnby/scripts/returnby.py`, the same commands as JSON |
| API | `POST /api/returns/stores`, then `POST /api/returns/resolve` with `X-Purpose: resolve_returns`; all routes in `data-dictionary.md` |
| Python | `counter.sdk.Client()`: `add_store(...)`, `resolve_returns({...})`, `stores()`, `orders()`, `export_returns()`, `import_returns(data)` |

## What it does

- **Import**: pasted text, `.eml` (forwarded emails: the newest message counts; quoted older dates are ignored),
  typed values, batch import (`/returns/batch`). Recognizes each item line, the actual
  seller, region, channel, order and delivery dates (time stamps converted to the ship-to time zone; with no ship-to
  region the earliest plausible US local date is used and the item is not confirmed; a missing year inferred from the
  email date). Split packages join the same saved order; repeated imports never duplicate
  a reminder.
- **Store matching**: the order's store is compared by name with the stores you entered. No match means a question
  (which store is it?), never another store's rules.
- **Rules**: the set in force at purchase, from your workspace (changing or adding rules checks that store's saved
  orders again); without an order date and with a policy change in the 60
  days before delivery, readings under every candidate version and the earliest date, conservative; category, membership and holiday exceptions; stacking only if
  the text says so; order-specific terms against the general rule shown side by side, earlier date used.
- **Dates**: calendar or business days, time zone, start event, final action; never a guessed store default.
- **Reminders and doing it**: 3 days before by default; for "must arrive" windows an estimated ship-by buffer is
  listed separately; link to the store's own page; return code and tracking recorded; nothing submitted.
- **Refunds**: requested, shipped back, received, partial or full refund, per item with amounts and fees
  (`core.money`); a shortfall becomes a follow-up; finishing the final action closes the reminder.
- **Exceptions**: a corrected delivery date recomputes, revokes old reminders and shows the difference; a failed
  notification stays in the app; a store without rules gives no date and asks for them; a conservative reminder is
  never written as a confirmed deadline (a final display guard pauses the product if it ever would be).
- **Outage**: if the rules are switched off by the operator, the order is saved, evidence can be added, the result is `incomplete`
  and no reminder is guessed. When the operator switches `source:store_rules` back on (core emits `source.restored`)
  incomplete saved orders are re-checked with exactly one reminder per item; the page also has a **Re-check saved
  orders** button (`POST /returns/rematch`).
- **Linking**: when a purchase record (dossier) holds a hand-off from Store Policy Book or Haggle for the same store, the result asks
  "Link this receipt to <purchase>?" and lists the fields that would pass; merchant, policy version, channel or order
  date from another product are used only through a hand-off the user accepted (`handoff_id`). `?result=<id>` opens a
  saved result; batch import takes several files or pasted emails.

## Evaluation

`sh eval/returnby/check.sh` regenerates the frozen synthetic dataset, runs the unit tests, a sensitivity check and
the 200-order evaluation, and exits non-zero on any unmet target. The orders and stores are made up and are not part of
the product. Numbers come from `evidence/returnby/eval-200.json` and are listed in `evidence/returnby/claims.json`:

| class | n | whole order correct |
|---|---|---|
| plain | 50 | 50 |
| category | 40 | 40 |
| holiday | 40 | 40 |
| non-returnable | 30 | 30 |
| mixed | 40 | 40 |

Confirmed dates too late: 0; too early: 0 of 229 confirmed dates. Date coverage of decidable items: 252 of 252. <!-- claim:returnby#23 value:229 -->
The same orders with the rules read from pasted policy text: 178 of 200 whole orders correct, <!-- claim:returnby#43 value:178 --> <!-- claim:returnby#44 value:200 -->
and 0 of 213 confirmed dates too late. <!-- claim:returnby#47 value:0 --> <!-- claim:returnby#46 value:213 -->
Most of the others get an earlier, conservative date, because the policy states a detail (such as "start a return
request online") in a separate sentence. Every failed order has a five-stage trace in
`evidence/returnby/eval-200-traces.json`. With the start-day rule broken on purpose the harness reports
140 failed orders of 200. <!-- claim:returnby#52 value:140 --> Details: `test-report.md` (generated; two runs leave the published files byte-identical).

These numbers describe synthetic orders, not accuracy on real emails or store pages.

## Files

`counter/returnby/` (engine, parser, dates, rules, stores, policies, service, CLI), `site/returnby/index.html`,
`site/returnby/returnby.js`, `skills/returnby/`, `eval/returnby/` (merchants, spec, gen, run, run_tests, check.sh),
`tests/test_returnby_*.py`, `evidence/returnby/`, and in this folder: `data-dictionary.md`, `versions.md`, `test-report.md`, `failures.md`,
`runbook.md`.
