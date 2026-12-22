# Return By: versions

| what | version | where |
|---|---|---|
| Rules | `returnby-rules-2026.12.17.1` | `counter/returnby/engine.py` `RULE_VERSION`; every result carries it |
| Evaluation dataset | `returnby-eval-2026.12.17.1`, seed 20261213 | `eval/returnby/gen.py` `DATASET_VERSION`, `SEED` |
| Evaluation policy records | `returnby-eval-policies-2026.12.13` (13 records, 11 fictional merchants plus one with no record) | `eval/returnby/merchants.py` |
| Your rules | a date-based version per set; a change adds `-edit-N` | `store_rules` records in your workspace |

## Policy versions in a result

The policy record used for an item is the version in force on the purchase date (`effective_from` <= order
date <= `effective_to`). Without an order date the purchase date is only known to lie in the 60 days before the
earliest delivery (`policies.ORDER_DATE_LOOKBACK_DAYS`): every version in force at some point of that span is a
candidate, the rules compute readings under each candidate version, the earliest date is used and the item is
never confirmed (`items[].policy_versions_considered`, readings labelled `version X: ...`).
`items[].policy_version` and `data.policy.versions` name the version used. A `policy_version` hint that differs from
the version in force is reported, not used; a hint arrives only through a hand-off the user accepted.

The rules come from your own workspace. Adding, changing or deleting a store's rules checks that store's saved orders
again. An order bought on or after the new start date moves to the new rules and shows what changed and why; an earlier
one keeps its version. Deleting rules deletes the results made from them.

## Changing the rules

1. Change `engine.py` and bump `RULE_VERSION` (date-stamped).
2. Run `sh eval/returnby/check.sh`. The frozen dataset must regenerate byte for byte; if the generator changes,
   bump `DATASET_VERSION` and say why in this file.
3. Every fix adds a regression test (`tests/test_returnby_*.py`) or a generator template.

## History

- `returnby-rules-2026.12.17.1` (dataset `returnby-eval-2026.12.17.1`): the rules come from what the buyer entered, as
  pasted text or typed values. An item that may be a kind with its own rule gets the earliest date, conservative, and a
  question about its kind; "custom" and "personalized" count as one kind. The evaluation runs each order twice: with
  complete rule records and with rules read from pasted policy text. Orders are pasted text or `.eml` files.
- `returnby-rules-2026.12.13.2` (dataset `returnby-eval-2026.12.13.2`): audit fixes. A missing order date with a policy
  change in the 60 days before delivery gives readings under every candidate version and a conservative earliest date
 ; a delivery time converted without a ship-to region uses the earliest plausible US local date and is never
  confirmed; a stated holiday extension with no order date is not confirmed; category words match whole words
  only ("sock" no longer matches "socket", "game" alone is no longer a toy); "ship it back" reads as the ship action; Two generator templates were added for the new cases
  (`mixed-oakhollow-version-no-order-date`, `mixed-maple-row-stamp-no-ship-to`), so the dataset version was bumped.

- `returnby-rules-2026.12.13`: first version. Seller notes on marketplace orders apply only to third-party items
  (found while building the evaluation's mixed class, before the first scored run). Final display guard added:
  a confirmed date or exclusion without a verified rule pauses the capability (`unknown_rule_as_deadline`).
