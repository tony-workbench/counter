# Store Policy Book data dictionary

The record shape is in `counter/core/policy_schema.py`; the checks on values are in `counter/policybook/values.py`.

## Record (one version of one store's policy)

| Key | Meaning |
|---|---|
| `merchant_id`, `merchant_name` | id made from the store's name; the name you entered |
| `region` | `US` |
| `channel_scope` | list: `online`, `store` or both |
| `version` | the effective date, or `undated-<day added>` |
| `effective_from` | from the text or typed by you; null when neither gives it; never the day it was added |
| `effective_to` | the day before the next version of the same channel takes effect; worked out for a lookup |
| `effective_from_basis` | `page_text`, `announcement`, `entered_by_you` or `unknown` |
| `effective_quote` | the sentence that states the date |
| `text_effective_from`, `page_last_updated` | the date in the text, and a "last updated" line; the second is never used as the effective date |
| `source_url` | the link you entered |
| `added_at` | when you saved it |
| `snapshot_text`, `snapshot_digest` | the pasted text and its SHA-256 digest |
| `fields`, `warranty` | eight field groups, and the warranty entry apart from them |
| `rule_version` | version of the reader's rules |

## Entry (each field group and the warranty)

| Key | Meaning |
|---|---|
| `status` | `stated`, `not_stated`, `explicitly_not_offered`, `needs_reading`, `conflicting`, `not_entered` |
| `source` | `text` (read from the quoted sentences) or `you` (typed by you) |
| `value` | only when `status` is `stated` |
| `evidence` | for a value from the text: `quote` (word for word) and its `text_range` [start, end) in `snapshot_text` |
| `passages` | for a value you typed: the sentences of the text about the same subject |
| `reasons` | why a value needs your reading |

## Values by group

| Group | Value |
|---|---|
| `return_window` | `{days, start_event: purchase/delivery/pickup/ship, first_day_counts: true/false/null, day_type: calendar/business/null, final_action: request/ship/deliver/null}` |
| `category_exceptions` | list of `{category, days, start_event, opened, condition, seller: any/third_party, channel: any/online/store, exclusions, final_action, rule}` |
| `holiday_extension` | `{purchase_from: MM-DD, purchase_to: MM-DD, fixed_deadline: MM-DD, combine: later_of/replace/add/not_stated}`; a season may cross the year end |
| `membership_extension` | list of `{tier, extra_days}` or `{tier, total_days}`, with `eligibility_from` and `stacks` when the text says them |
| `non_returnable` | list of `{label, categories, condition, exceptions}` |
| `price_adjustment` | `{window_days, compared_against: own_price_same_item/competitor_same_item, proof, max_claims}` |
| `refund_method` | `{methods: [original_payment, store_credit, gift_card], processing: {days, day_type}}` |
| `return_fees` | `{mail_shipping: free/fee, mail_fee: {minor, currency}, store: free/fee, restocking: [{category, percent}]}` |
| `warranty` | `{responsible: manufacturer/store_then_manufacturer/manufacturer_only_store_declines, store_days}` |

`null` inside a value means the policy does not say; it is never filled with a default.

## JSON file

`{"format", "rule_version", "records": [record, ...]}`. On import each record is read again from its text, and a value that its text does not support is kept as "entered by you".

## CSV file

One row per version and entry: `store, region, channels, version, effective_from, effective_to, effective_from_basis, field,
status, value_from, summary, value_json, quotes, text_ranges, policy_url, added_at, text_digest`. Several quotes are joined with ` | `.

## schema.org file (`MerchantReturnPolicy`)

| Policy Book | schema.org |
|---|---|
| `return_window.days` | `merchantReturnDays`, `MerchantReturnFiniteReturnWindow` |
| `channel_scope` | `returnMethod` `ReturnByMail` / `ReturnInStore` |
| `holiday_extension` | `returnPolicySeasonalOverride`, one per year the version covers; an open-ended version lists its first year and the next two |
| `non_returnable`, `category_exceptions` | `x-policybook-category-policies`: one policy per category, to be linked from that category's offers |
| `refund_method.methods` | `refundType` `FullRefund` / `StoreCreditRefund` |
| `return_fees` | `returnFees`, `returnShippingFeesAmount`, `restockingFee` |
| `region` | `applicableCountry` |

Everything else is an `additionalProperty` whose name starts with `ext:`, such as the start event, membership, price adjustment and who a value came from. `x-policybook-mapping` in the file lists which is which.
