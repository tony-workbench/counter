# Recall Check: data dictionary

## Check request (`POST /recalls/check`)

| field | type | meaning |
|---|---|---|
| `category` | string | `consumer_product`, `child_product`, `vehicle`, `child_car_seat`, `food`, `drug`; anything else is "not covered" |
| `identifiers` | object | label values; each is a string, or `{value, source, confirmed}` |
| `identifiers.*.source` | string | `typed` (default), `handoff` or another name; anything but `typed` needs `confirmed: true` |
| `production_range` | object | optional `{from, to}`; becomes `production_date` `from..to` |
| `handoff` | object | optional values from a confirmed Return By hand-off: `brand`, `model`, `product_name` only |
| `label_text` | string | optional text of the label as pasted (at most 2000 characters); values found in it are tied to their place in it |

Identifier names: `brand`, `product_name`, `model`, `serial`, `lot`, `production_date`, `best_by`, `upc`, `make`,
`model_year`, `vin`. Values longer than 80 characters are refused.

## Check result `data`

| field | meaning |
|---|---|
| `status_text` | the status in words (see `README.md`) |
| `summary` | one paragraph in plain words; never contains "safe", "never recalled" or "no recall exists" |
| `candidates[]` | notices, best first: every match and every open question; plainly different ones only to fill up to 6 |
| `candidates[].notice_number`, `.title`, `.version`, `.published`, `.notice_url` | the notice as entered |
| `candidates[].notice_id`, `.entered` | which entry of yours it is; `form` or `import` |
| `candidates[].verdict` | `matches`, `possible` or `differs`; `verdict_text` in words |
| `candidates[].conditions[]` | one row per notice condition: `field_name`, `notice_condition`, `quote` (exact notice text), `source_field`, `text_range`, `label_value`, `state` (`met`, `missing`, `differs`, `near`, `manual_review`, `not_given`), `note`, `required` |
| `candidates[].remedy_quote` | the remedy, quoted from the original notice |
| `candidates[].official_link` | the official portal for this kind of notice |
| `candidates[].model_level_only`, `.vin_lookup` | vehicle notices: model level only; link to NHTSA's VIN lookup |
| `candidates[].background_only`, `.lifecycle_tracking`, `.background_note` | food and drug: enforcement record (background only, no remedy field, not tracked as a recall lifecycle); confirm on FDA's official page |
| `candidates[].manual_review` | a condition could not be compared reliably |
| `sources_checked[]` | `source`, `title`, `mode` (`entered` or `live`), `coverage`, `records_returned`, `version`, `fetched_at`, `role`, `publishable`, `review`, `unreviewed`; live mode also fills `query` |
| `source_warnings[]` | `{source, text, link?}`: NHTSA's "recent campaigns may not list every VIN" warning on vehicle results; the "unreviewed source" warning in live mode |
| `compared_notices[]`, `notice_count` | `{notice_id, key}` of every notice the label was compared with; how many |
| `mode` | `entered` or `live` |
| `handoff` | when a hand-off was named or carried: `{handoff_id, accepted, used_as_confirmed[], prefill{field: {value, confirm_required, why, from?}}, note?}` |
| `unreviewed_sources[]` | live mode: sources whose review is not recorded |
| `sources_unchecked[]` | `source`, `reason`, `snapshot_at`: sources that were off or failed |
| `referrals[]` | official channels for the category |
| `snapshot_notice` | how many of your notices were compared, or the live-check statement |
| `live_check_shown_as_successful` | `true` only when a live interface answered |
| `retry` | `{allowed, how}`; allowed when the status is "Could not complete" |
| `label` | each value with `raw`, `source`, `confirmed`, `origin` (`label_text`, `handoff` or `entered`) and `text_range` in the pasted text |
| `item_key` | a stable key for to-dos about this item (brand and model digest) |
| `model_check` | `{used: false}`; when a program passes its own wording model to `Toolkit`, whether that wording was accepted |

`missing[]` holds `{field, reason, ask, blocking}`: what is needed and how to get it, `notices` when none is entered, switched-off
sources (`source:<name>`), and the VIN referral (`vin_status`).

## Notice record (`records`, kind `notice`)

| field | meaning |
|---|---|
| `source` | `cpsc_recalls`, `nhtsa_recalls`, `openfda_food_enforcement` or `openfda_drug_enforcement` |
| `record` | the notice in that source's layout, cut down to the fields that are read |
| `form` | the short form as typed, or `null` for imported JSON |
| `link`, `entered`, `entered_at` | the notice's address; `form` or `import`; when |

Key: source and notice number; for NHTSA also make, model and model year. `GET /recalls/notices` adds `notice_id`, `title`, `kind`,
`reads` (the conditions read) and `gaps` (what the entry leaves open). At most 500 per workspace, 200 per request.

## Saved file (`recallcheck-data/1`)

`{"format": "recallcheck-data/1", "label": {category, identifiers, label_text}, "notices": [{"form": {...}} or {"source": ..., "record": {...}}], "saved_labels": [{category, identifiers, nickname, alerts}]}`.
`label` is written by the page and read back by it; the notice import ignores it.

## Saved item record (`records`, kind `item`)

`category`, `identifiers`, `meta`, `nickname`, `alerts` (any of `new_notice`, `notice_update`),
`from_result`, `history[]` (`at`, `before`, `after`, `reason`).

## Alert record (`records`, kind `alert`)

`item_id`, `notice_id`, `notice_number`, `version`, `action` (`new`, `update`), `verdict`, `source`, `title`, `at`.
Dedup key: `<item_id>|<notice_number>|<digest>|<action>`.

## To-do keys

| key | when | column |
|---|---|---|
| `recallcheck:verified:<notice>:<item_key>` | a match: "Recall: model verified", action "View notice" | handled |
| `recallcheck:remedy:<notice>:<item_key>` | a match, or remedy tracking: "Recall: follow the official remedy" | today; handled when done |
| `recallcheck:more:<notice>:<item_key>` | possibly related: "Recall: more needed" | today; handled once a later check matches |
| `recallcheck:alert:<notice>:<item_id>` | you added or changed a notice that fits a saved label | today |

## Batch result (`POST /recalls/batch`)

| field | meaning |
|---|---|
| `items[]` | per item: `ref`, `category`, `status` (as above, or `input_error` with `error`), `status_text`, `summary`, `matched_notice_numbers`, compact `candidates` with `conditions`, blocking `missing`, `sources_unchecked`, `source_warnings`, `snapshot_notice`, `saved`, `result_id`, `item_id` |
| `count`, `counts` | items and the count per status |
| `saved`, `alerts` | whether the items were saved (`save: true`) and the alerts chosen for them |

## Evaluation summary (`GET /recalls/evaluation`)

`batches.{eval-200, two-way, injections}`: `state` (`measured` or `Pending evaluation`), `denominator`, `lines[]`
of `{label, numerator, denominator}`, `targets_met`, `rule_version`, `dataset_version`, `sample_source`, `file`.
Every number is read from `evidence/recallcheck/*.json`.
