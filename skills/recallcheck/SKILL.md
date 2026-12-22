---
name: recallcheck
description: Compare a product label (model, serial, lot, production date; or a vehicle's make, model and year) with recall notices the user gives you, condition by condition, and say whether it matches, possibly matches, matches none of those notices, or cannot be completed. Use when someone asks whether an item, a vehicle, a child car seat, a food or a medicine is under a recall. It needs the notices as input and never says an item is safe or never recalled.
---

# Recall Check

Recall Check compares the values on a label with the conditions of recall notices. It ships no notices: you bring
them, as the official JSON (CPSC, NHTSA, openFDA) or in the short form.

## Steps

1. Ask for the label: what kind of product it is and the values printed on it. Never guess a character; ask.
2. Get the notices to compare with. Use the ones the user has, or help them search the official page:
   CPSC https://www.cpsc.gov/Recalls, NHTSA https://www.nhtsa.gov/recalls,
   FDA https://www.fda.gov/safety/recalls-market-withdrawals-safety-alerts.
3. Put the notices in one JSON file: an official record, a list, a response, or the short form printed by
   `python3 -m counter.recallcheck template`. Copy the sentence about lots, dates or serial numbers word for word.
4. Run the check and relay the answer with the rules below.

## Scripts

Each prints JSON. Exit code 0 means the call ran; read `status` for the outcome.

```bash
python3 skills/recallcheck/scripts/check_label.py --category child_product --brand "$BRAND" --model "$MODEL" --lot "$LOT" --notices notices.json
python3 skills/recallcheck/scripts/check_label.py --category vehicle --make "$MAKE" --model "$MODEL" --model-year "$YEAR" --notices notices.json
python3 skills/recallcheck/scripts/check_batch.py --file labels.json --notices notices.json   # [{"ref": .., "category": .., "identifiers": {..}}, ...]
python3 skills/recallcheck/scripts/sources_status.py                                          # which sources are covered
```

`check_label.py --json '{"category": ..., "identifiers": {...}, "label_text": "..."}'` takes the full request; with
`label_text` each value is tied to its place in the pasted text. Categories: child_product, consumer_product,
child_car_seat, vehicle, food, drug. The scripts use a temporary folder that is removed afterwards unless `COUNTER_HOME` is set.

## What comes back

| `status` | `data.status_text` | meaning |
|---|---|---|
| `matches` | Matches the notice | the label meets every condition of a notice |
| `possible` | Possibly related, more needed | a near model, a missing lot or date, a vehicle notice, or a notice entry that leaves something open |
| `no_match` | No match in the notices you entered | none of those notices fits; it says nothing about notices you did not enter |
| `needs_input` | No notices to compare with yet | there was nothing to compare with |
| `incomplete` | Could not complete | a source was switched off or failed |

## Rules you must keep when you relay a result

- Never write that an item is "safe", "never recalled", "not recalled" or that "no recall exists".
- For `no_match`, say how many notices were compared (`data.notice_count`) and link the official page (`data.referrals`).
- For `needs_input`, say what to add. It is not an answer about the product.
- For a vehicle, a notice covers a model, not one car. Send the person to NHTSA's VIN lookup
  (https://www.nhtsa.gov/recalls) and relay `data.source_warnings`.
- For food and medicine, openFDA records are background only and carry no remedy: relay
  `candidates[].background_note` and do not offer remedy tracking.
- Quote the remedy from the notice (`candidates[].remedy_quote`); do not paraphrase it.
- Label values from a hand-off count only after the person accepted it; `data.handoff.prefill` values are suggestions.
- With `COUNTER_LIVE_RECALLS=1`, say which sources answered (`data.sources_checked`) and which did not
  (`data.sources_unchecked`), and relay an "unreviewed source" label.
