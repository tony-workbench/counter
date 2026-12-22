# Return By: data dictionary

Every Return By result uses the shared envelope (`counter/core/envelope.py`): `result_id`, `product`
(`returnby`), `status`, `data`, `evidence` (exact quotes with verified character ranges), `missing`,
`rule_version`, `checked_at`, `input_digest`, `stale`. Dates are ISO `YYYY-MM-DD` local calendar dates in the
order's time zone (from the ship-to state). With no ship-to region a delivery time stamp is converted for every US
time zone, the earliest local date is used, `delivered_zone_guess` lists the candidates and the item is not confirmed. Money uses `core.money`
(`{"minor", "currency", "display"}`), never floats.

## POST /returns/stores (`save_store_rules`)

Adds a store's return rules, or changes them when `rule_id` is sent. Send `policy_text`, typed values, or both; a typed
value wins over the same value in the text.

| field | type | meaning |
|---|---|---|
| `store` | string, required | the store's name; one name is one store |
| `rule_id` | string | the set of rules to change |
| `policy_text` | string | the store's policy text; each value read from it keeps its exact sentence |
| `days` | int 1-730 | the return window |
| `start_event` | `delivery`, `purchase`, `pickup` | what the days are counted from |
| `day_type` | `calendar`, `business` | kind of days |
| `first_day_counts` | bool | true when the start day is day 1 |
| `final_action` | `request`, `ship`, `deliver` | what must be done by the last day |
| `categories[]` | `{category, days, start_event, final_action}` | a different window for a kind of item |
| `not_returnable` | list of strings | kinds that cannot be returned |
| `final_sale` | bool | final sale items cannot be returned |
| `holiday` | `{purchase_from, purchase_to, fixed_deadline, combine}` | month and day (`MM-DD`): orders placed in this span can be returned until the fixed day |
| `members[]` | `{tier, extra_days, stacks}` | extra days for a membership |
| `effective_from` | date | when the rules took effect; empty means they are used for every order date |
| `website` | address | the store's return page, linked from the result |

Output: `saved` (`rule_id`, `store`, `rules` in words, `notes`, `entry` to edit again), `replaced`, `orders_checked`
(saved orders of this store, worked out again). A value neither typed nor stated stays unknown and the earliest reading is used.

## POST /returns/resolve (`resolve_returns`)

Input (one of `source`, `order`, `order_key`):

| field | type | meaning |
|---|---|---|
| `source` | `{kind: paste\|eml, text \| data_base64}` | the order as the person has it |
| `order` | object | typed values: `store` (name) or `merchant_id`, `order_number`, `order_date`, `region`, `channel`, `membership`, `items[]` (`title`, `qty`, `category`, `final_sale`, `custom`, `opened`, `price`, `seller_name`, `seller`, `delivered_on`, `expected_on`, `package`) and `events.delivered_on` |
| `order_key` | string | a saved order |
| `terms` | list of strings | a seller's order-specific return note(s); applies to third-party items when the order has any |
| `membership` | string or list | membership tier(s) the person holds |
| `merchant_id`, `channel`, `policy_version` | strings | hints typed by the caller; the version in force on the purchase date always wins and a mismatch is reported |
| `handoff_id` | string | a hand-off to Return By from Policy Book or Haggle; its `merchant_id`, `policy_version`, `channel`, `order_date` are used only if the user accepted it (`core.dossier.accepted_fields`); a raw `handoff` object is ignored |
| `prompted` | bool | the import came from a reminder or a to-do (recorded with `next_use`) |
| `overrides` | object | user corrections: `merchant_id` (which of your stores), `delivered_on` (all items), `items.<line_key>.<field>`, `order_date`, `membership` |
| `remind`, `days_before` | bool, int 0-30 | reminders (off until asked for; default 3 days before) |
| `save` | bool | default true |

`data`:

| field | meaning |
|---|---|
| `order` | recognized order: merchant, order number, order date, email date, region, ship-to state, time zone, channel, membership, recognition (how it was entered), sources (texts quoted), `order_terms`, `quoted_dates_ignored` |
| `order_key` | `merchant_id:order_number` (or a digest when there is no number); the dedup key for saving and reminders |
| `store` | which of your stores the order is compared with: `state` (`matched`, `ask`, `no_rules`, `no_rules_for_order`, `unavailable`), the name `seen` in the order, `how` it was matched, and the `question` to answer |
| `items[]` | one per item line, see below |
| `summary` | counts per status and the next action |
| `answers[]` | plain "Can I still return it?" sentence per item |
| `policy` | whether your rules could be read (`ok`/`down`), versions used per line, source `store_rules` |
| `today` | the evaluation date in the order's time zone |
| `settings` | `days_before`, `remind`, `ship_buffer_days` |
| `warnings`, `suspicious` | parser notes (year inference, ignored quoted dates) and text that looks like an instruction to an assistant (ignored) |
| `linked_packages` | later packages merged into a saved order (split shipments) |
| `corrections` | user corrections applied, before and after |
| `handoff` | `{handoff_id, used, fields, accepted_fields, reason}`: what came from an accepted hand-off, or why nothing was used |
| `link_proposal` | `{handoff_id, question: "Link this receipt to <purchase>?", fields, not_carried, state, dossier_id, dossier_title, from_product}` when a purchase record holds a hand-off from Store Policy Book or Haggle for the same store; nothing passes until the user accepts (`POST /links/<id>/accept`) |
| `alternate_versions` | policy versions also considered because the order date is missing |
| `what_changed` | after a correction, a reminder change or a rematch: per-item field diffs, the reason, revoked reminders and their outcome |
| `reminders[]` | reminders scheduled: title, due date, remind-on date, certainty and its label, merchant policy link |
| `submitted_for_user` | always `false` |
| `saved`, `refunds`, `reviews` | saved state |

`items[]`:

| field | meaning |
|---|---|
| `line_id`, `line_key` | position and stable key of the item line |
| `title`, `category`, `qty`, `price`, `seller` (`first_party`/`third_party`), `seller_name`, `package`, `delivered_on`, `expected_on` | recognized item facts |
| `status` | `open`, `closed`, `maybe_closed`, `non_returnable`, `to_confirm` |
| `final_action` | `request`, `ship` (ship back), `deliver` (must arrive at the store) |
| `action_text` | the action in words ("Ship it back by") |
| `last_date` | the last day for the final action (the earliest reading when not confirmed) |
| `certainty` | `confirmed`, `conservative`, `to_confirm` (`core.reminders.CERTAINTY`) |
| `certainty_label` | the label shown everywhere: "Deadline from the policy text", "Deadline from the rules you entered", "Conservative reminder, not a confirmed deadline", "To confirm", "Non-returnable per the policy text", or "Non-returnable per the rules you entered" |
| `readings[]` | every date the policy text allows (label, date, action) |
| `rule_path[]` | the rules applied, in order |
| `conflicts[]` | order-specific terms against the general policy, shown side by side |
| `check_date` | for `to_confirm`: a suggested early check date (not a deadline) |
| `ship_by_estimate` | for `deliver`: estimated ship-by date with the buffer (an estimate, not from the policy) |
| `reminder_plan` | due date, remind-on date, certainty |
| `policy_version`, `policy_url` | the merchant version used and the link to the merchant's own page |
| `policy_versions_considered` | when the order date is missing and the policy changed in the 60 days before delivery: every candidate version; readings are labelled `version X: ...` and the earliest date is used (conservative) |
| `fees`, `refund_processing` | restocking or mail-return fees and refund processing time when the policy states them |
| `rule_basis` | `policy text`, `entered by you`, or `policy text and what you entered` |
| `evidence_ids` | digests of the evidence entries behind this item |
| `missing[]` | what is not known for this item and what to do |

## Other endpoints

| route | purpose | input | output |
|---|---|---|---|
| `POST /returns/import` | `import_order` | `source` | recognized order for confirmation (no decision) |
| `POST /returns/reminders` | `set_return_reminders` | `order_key` or `result_id`, `on`, `days_before`, `lines` | a new result; old one marked stale; `reminder_settings` |
| `POST /returns/refund` | `track_refund` | `order_key`, `line_key`, `stage` (`requested`, `shipped_back`, `received`, `refunded_partial`, `refunded_full`), `return_code`, `tracking_number`, `carrier`, `refund_amount`, `fees[]`, `user_confirmed`, `date` | `refund` (stages, expected refund, fees, refunded, unexplained difference, proof), `follow_up[]`, `closed` |
| `POST /returns/evidence` | `add_return_evidence` | `order_key`, `kind` (`seller_note`, `receipt`, `other`), `text` | the words are kept with the order; works while the rules cannot be read |
| `POST /returns/share` | `share_return_list` | `result_id` (own workspace only) | redacted list: no order number, address, prices, codes or tracking |
| `POST /returns/batch` | `import_orders_batch` | `sources[]` (max 20), `remind`, `prompted` | one saved result per order |
| `GET /returns/stores` | `list_store_rules` | | the stores whose rules you entered |
| `POST /returns/stores` | `save_store_rules` | see above | the saved rules |
| `POST /returns/stores/delete` | `delete_store_rules` | `rule_id` | deletes the rules and every result, date and reminder made from them |
| `GET /returns/orders` | `list_return_orders` | | your orders, refunds, live reminders |
| `POST /returns/orders/delete` | `delete_return_order` | `order_key` or `result_id` | deletes the order and everything made from it |
| `GET /returns/data/export` | `export_return_data` | | `{"format": "return-by/1", "stores": [...], "orders": [...]}` |
| `POST /returns/data/import` | `import_return_data` | `data`: such a document, or `{"records": [...]}` with full policy records | `stores_added`, `orders_added`, `problems` (the rest is kept) |
| `POST /returns/rematch` | `rematch_returns` | `all` | re-check saved orders (the page's Re-check saved orders button); also run when rules are added, changed or deleted, and on `source.restored` |
| `POST /api/results/<id>/correct` | (shared) | `{"corrections": {"overrides.delivered_on": "YYYY-MM-DD"}}` | new result, `changes`, old result stale, old reminders revoked |

## Stored records

`records` kind `store_rules`: what you entered (`entry`) and the policy record made from it (`core/policy_schema.py`).
`records` kind `order`, dedup key `order_key`: the order with its source texts, settings, the latest
decisions per line, refunds per line, added evidence, reviews (policy changes), `last_result_id`,
`needs_rematch`. Reminders: dedup key `rb:<order_key>:<line_key>` (at most one live per item). To-dos:
`rbtodo:`, `rbrefund:`, `rbpolicy:` keys.

## Metrics (`core.ledger`)

Recorded with `core.ledger.record_metric` (completion, next use) or `ctx.metric` (refund, saving), each with `result_id`.

| name | when |
|---|---|
| `task_completed` (reported as `completion`) | an order resolved with status `ok` |
| `next_use` | a workspace saves a second (or later) order; `prompted` / `unprompted` say whether it came from a reminder or to-do |
| `refund` | a refund stage recorded with `user_confirmed: true` only |
| `saving` | basis `user_confirmed_refund`, only with `user_confirmed: true` |

## Evaluation files

- `eval/returnby/data/policies.json`: made-up policy records for the evaluation (validated with `core.policy_schema.problems`).
- `eval/returnby/data/emails.json`: 200 samples: `id`, `class`, `template`, `merchant_group`, `format`, `asked_on`, `text`,
  `facts` (what the labeler used), `truth[]` (per item `status`, `final_action`, `last_date`, `certainty`, `why`), `tags`, `undecidable`.
- `evidence/returnby/eval-200.json`: the batch result of both passes; `eval-200-traces.json`: five-stage traces of every failed order;
  `mutation-check.json`: the sensitivity check; `tests.json`: unit test counts; `claims.json`: every published number with its path.
