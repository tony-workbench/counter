# Haggle: check a quote against your budget

Haggle checks a seller's quote against your own purchase order before you pay. It adds up the all-in price in minor
currency units (item x quantity, required fees, shipping, tax, required add-ons, minus discounts), blocks a quote over
your budget with a counter-offer, pauses when something cannot be checked and says what to ask, and ties every number
to an exact place in the quote or marks it "entered by you". It is advice: Haggle never pays or contacts a seller.
Approvals and submissions in the API's sandbox go to a local ledger with no real money.

Haggle starts empty and answers only from what you enter. Quotes are read by fixed rules; no model is used.

## What you enter

| | Paste | Or type |
|---|---|---|
| What you need | | item, how many, budget all-in; optional: currency, model or version you need, conditions you accept, whether renewal is acceptable, how you will check what you receive |
| The seller's quote | the quote message | item price, shipping, sales tax, other fees (empty = not stated, 0 = none); seller name and the date the price holds |

Everything stays in your workspace, can be changed or deleted, and can be saved to and loaded from one JSON file.

## Worked run

Put your own quote in `quote.txt`:

```text
Standing desk, 60 inch: $279.00
Delivery: $35.00
Sales tax: $23.02
```

```console
$ python3 -m counter.haggle check --item "Standing desk" --budget 320 --quote quote.txt --seller "Desk seller" --check-by inspection
  "status": "blocked",
  "summary": "Blocked. Total $337.02, over by $17.02. You can counter at $320.00 including all fees. ...",
  "counter_offer": "$320.00 including all fees",
  "ask_the_seller": ["Ask the seller how long this price holds"],
  ...
```

With `Delivery: calculated at checkout` instead, the status is `paused` and the total is "not known yet". On the page,
the two panels of the first screen take the same values.

## Use it

| where | how |
|---|---|
| Web | `python3 -m counter serve`, then `/haggle/`. The answer, your purchases (open, edit, compare, delete), to-dos and **Save or load a file** are on the same page; `?result=<id>` reopens a saved result. |
| CLI | `python3 -m counter.haggle --help`: `check`, `compare`, `list`, `delete`, `export`, `import`, `receipts`; add `--json` for the whole answer |
| Skill | `skills/haggle/SKILL.md` with `skills/haggle/scripts/haggle.py`, the same commands as JSON |
| API | `POST /api/quotes/evaluate` with `X-Purpose: evaluate_quote`; all routes in `data-dictionary.md` |
| Python | `counter.sdk.Client()`: `evaluate_quote({...})`, `compare_quotes({...})`, `purchases()`, `delete_purchase(...)`, `export_haggle()`, `import_haggle(data)` |
| Evaluation | `sh eval/haggle/check.sh` (runs `eval/haggle/run.py`, then `eval/haggle/check.py`) |
| Tests | `python3 -m unittest discover -s tests -p 'test_haggle_*.py'` |

## Usage notes

- **Purchase order** (`POST /haggle/orders`, `create_purchase_order`, or inline in every evaluation):
  currency, quantity, total budget (all-in), must-haves (`field`, `op` eq/in/lte/gte, `value`), negotiable
  preferences (kept separate; a field cannot be both), whether renewal is acceptable, negotiation rounds,
  scope of authority (`advice_only` default, or `sandbox_submit`), and how acceptance is checked
  (`inspection_on_delivery`, `delivery_sample`, `trial_call`). Every change makes a new version.
- **Only the buyer changes the budget.** A changed budget needs `buyer_confirmation`
  `{"confirmed": true, "new_budget": "<the new amount>"}` from the buyer's own request (not inside the
  quote). A budget, approval or decision written by the seller is ignored and shown as a warning.
- **Statuses**: `blocked` (over budget, expired, must-have unmet, renewal not acceptable, failed trial,
  self-dealing, quantity mismatch, buyer stop), `paused` (unknown fee or tax, currency mismatch, unclear
  amount, parts that do not add up, unclear quantity or validity, unclear seller identity or unreachable
  listing, changed product version, no way to check acceptance), `within_budget` (fits; `approvable` says
  whether anything is still pending), `needs_input` (purchase order incomplete).
- **Amounts** are read with a currency symbol (`$24.00`, `€12`, `US$5`), a currency code before or after
  (`USD 5.00`, `45.00 EUR`), a currency word (`3.00 dollars`, `5 bucks`, `12 euros`), either decimal
  convention (`1,234.50` and `1.234,50`, `45,00 EUR`) and spelled whole amounts (`five dollars`). Nothing is
  silently dropped: an amount that cannot be read with certainty (`$.99`, `fifty cents`, `five dollars and
  fifty cents`, `Shipping: 5.00` with no currency, `8% of the order`) pauses as `unclear_amount`, and a
  charge line with no amount (`Handling: by courier`, `Platform fee: calculated at checkout`) pauses as
  `unknown_fee`. Each pause says what to ask the seller.
- **Quotes and sellers**: quote versions, validity, seller identity and the conversation are kept per
  thread (`POST /haggle/overview`). Seller statements are evidence of kind `seller_claim` and never count
  as verified. A marketplace listing or rating does not prove a seller is reliable.
- **Acceptance**: `POST /haggle/verify` records a trial call, a first delivery or an inspection of a quote you checked; a failed one blocks.
- **Decisions**: `POST /haggle/decide` with `reject` (needs a reason, kept and shown later),
  `keep_negotiating` (records a counter-offer for the buyer to send; never above the budget) or
  `ask_terms` (proposes a hand-off to Fine Print with seller id, item, quote version and contract
  reference; the user accepts or declines the link).
- **Approval** (`POST /haggle/approve`, `confirm: true`): with authority `advice_only` it is the buyer's own record; with `sandbox_submit` it is: bound to seller, payee, item,
  amount, currency, validity (at most 24 hours, never past the quote's validity), purchase order version
  and quote digest. A correction or a new purchase order version expires unsubmitted approvals.
- **Sandbox submission** (`POST /haggle/submit`, `request_key`): the transaction module alone
  submits. It re-verifies everything against the seller's checkout, reserves budget against the
  cumulative cap under a database lock, refuses duplicate request keys and consumed approvals, and after a
  timeout checks the sandbox ledger before any retry, so a charge is never made twice.
- **Delivery and dispute** (`POST /haggle/delivery`): delivered, trial passed or failed, undelivered (to
  tracking, or to a dispute after the expected date), refund received (only when the user confirms it).
- **Stop**: `POST /haggle/stop` at any time revokes approvals and releases reservations. A stop that lands
  after the budget hold but before the sandbox charge refuses the charge: the submission answers `stopped`,
  the order is `stopped_by_buyer`, nothing is charged, and Haggle itself stays on (a buyer stop is not a
  stop condition).
- **Receipts**: `POST /haggle/receipts/export` returns CSV and JSON.
- **Metrics**: `POST /haggle/metrics` (purpose `view_metrics`) returns this workspace's counts of
  `task_completed` (a quote evaluated, quotes compared, a quote approved, an order accepted after delivery),
  `next_use` (another purchase order after the first, on any path: `/quotes/evaluate`, compare,
  `/haggle/orders`, corrections), `payment` (sandbox charges), `refund` (only refunds the buyer confirmed)
  and `saving`, with the counted savings.
- **Your purchases**: `GET /haggle/purchases` (`list_purchases`) lists each purchase order with the newest version of
  each quote, its status and total (`null` while not known), and the quote as you entered it.
  `POST /haggle/purchases/delete` (`delete_purchase`) with `po_id` or `thread_id` deletes it and everything made from
  it. `GET /haggle/data/export` (`export_haggle_data`) writes one `haggle/1` file; `POST /haggle/data/import`
  (`import_haggle_data`) loads one and checks every quote again.
- **Savings** count only the difference between a valid initial quote and the final price of the same
  spec on the same fee basis (`core.ledger.check_saving`); list prices, rejected or expired quotes are
  never counted. A quote rejected with `POST /haggle/decide` is marked `status_for_saving: rejected`, so a
  later version of that thread never uses it as the starting price.
- **Quick local flags** (off by default; each needs `{"integrations": {"<name>": {"consent": true}}}` in the
  request): `scam_check` looks in the quote for a fixed list of warning signs (a payment method that is hard to
  reverse, a move off the platform, pressure to decide fast, a claimed buyer approval, a payee who is not the seller,
  a seller who changed between versions) and adds a risk score from 0 to 100; `source_check` lists the exact place in
  the quote each amount came from. Both are Haggle's own code, run on this computer and change no decision: a risk
  score never approves or blocks a quote. For the full checks, with a verdict and its reasons, use the Scam Check and
  Source Check parts (`docs/parts.md`).

## The quote reviewer over HTTP

Other software can call the quote reviewer alone, with a workspace token and no account: it reads, computes and
explains; it does not approve or pay.

Request:

```http
POST /api/quotes/evaluate
Content-Type: application/json
X-Purpose: evaluate_quote
Authorization: Bearer <token from POST /api/session/anonymous>

{
  "purchase_order": {
    "title": "<what you need>", "currency": "USD", "quantity": 1, "budget": "<your all-in budget>",
    "must_haves": [{"field": "product_version", "op": "eq", "value": "<model you need>"}],
    "renewal_acceptable": false, "acceptance": {"method": "inspection_on_delivery"}
  },
  "quote": {
    "seller": {"seller_id": "<id>", "display_name": "<seller name>"},
    "valid_until": "<YYYY-MM-DD>",
    "text": "<the seller's quote, pasted>"
  }
}
```

Response (shortened; every result has `result_id`, `status`, `evidence`, `missing`, `rule_version`,
`checked_at`):

```json
{
  "result_id": "res_...",
  "status": "blocked",
  "rule_version": "haggle-rules-2026.12.9",
  "data": {
    "summary": "Blocked. Total $337.02, over by $17.02. You can counter at $320.00 including all fees. ...",
    "total": {"minor": 33702, "currency": "USD", "display": "$337.02"}, "total_known": true,
    "budget": {"minor": 32000, "currency": "USD", "display": "$320.00"},
    "over_by": {"minor": 1702, "currency": "USD", "display": "$17.02"},
    "lines": [{"key": "shipping", "kind": "shipping", "label": "Delivery",
               "amount": {"minor": 3500, "currency": "USD", "display": "$35.00"}, "required": true, "evidence_index": 1}],
    "block_reasons": [{"code": "over_budget", "detail": "..."}],
    "pause_reasons": [], "pending_approval": [...],
    "counter_offer": {"amount": {"minor": 32000, "currency": "USD", "display": "$320.00"},
                      "text": "$320.00 including all fees"},
    "deal_terms": [{"term": "All-in total", "value": "$337.02", "verifiable": true}]
  },
  "evidence": [{"source": "quote:q-...:v1", "kind": "document", "quote": "$35.00", "text_range": [42, 48],
                "locator": {"line": "shipping", "label": "Delivery", "field": "amount"},
                "permitted_use": "user_private", "digest": "sha256:..."}],
  "missing": []
}
```

Exact ranges depend on the quote text; `quote` is always the text at `text_range`. Corrections:
`POST /api/results/<result_id>/correct` with `{"corrections": {"quote.corrections.shipping": "$30.00"}}`
recomputes, marks the old result out of date and lists what changed. Comparing several quotes:
`POST /api/haggle/quotes/compare` (purpose `compare_quotes`) with `purchase_order` and `quotes`.

## Limits

- Photos and screenshots are not read: paste the text or type the values.
- Quote text is read by fixed rules; unusual wording may leave a line unknown and pause the check. Type the value and
  check again. The evaluation's seller bots write in the patterns the rules were built for.
- Haggle never contacts sellers; counter-offers are written for you to send.
- Sandbox only: no real money moves. The sandbox can be told to time out before or after a charge is recorded, or to
  decline, so that those paths can be tried.
- Haggle does not say a quote, seller or contract is safe, valid or guaranteed.

See also: `data-dictionary.md`, `versions.md`, `test-report.md`, `failures.md`, `runbook.md`.
