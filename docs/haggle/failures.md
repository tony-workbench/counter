# Haggle failure list

Failures are traced through five stages: redacted input, line reading, evidence location, rule
decision, final display. Each evidence file lists its failures under `failures` with the stage; each
session record keeps its five-stage trace.

## Current evaluation

The failures of the latest run are in the evidence files (`evidence/haggle/*.json`, field `failures`) and
summarized in `test-report.md`. Every failure joins `eval/haggle/regression_set.json` and is replayed by the tests.

## Failure modes found while building, and the fix (each now has a test or regression case)

| Stage | What went wrong | Fix | Test |
|---|---|---|---|
| rule | after a rail timeout, a failed retry could release a reservation whose charge state was unknown | look up the sandbox ledger again after the retry before releasing | `test_haggle_transactions.Timeouts`, stress `submit_timeout_*` |
| display | receipt CSV amounts used a dollar formatting that broke for other currencies | plain `units.cents` format | `test_haggle_transactions.Receipts` |
| evidence | the rule computation was evidence without a quote or range | the computation text is now its own source with a verified range | `test_haggle_service.Envelope` |
| rule | amounts in other wordings were dropped from the total (`45,00 EUR` read as nothing, `USD 5.00` and `3.00 dollars` not read), so a total could be under-counted | one amount reader for symbols, codes, currency words, decimal commas and spelled whole amounts; anything charge-like it cannot read pauses (`unclear_amount`, `unknown_fee`) | `test_haggle_engine.AmountFormats`, `test_haggle_eval.Sellers.test_every_amount_wording_reads_back_to_the_same_minor_units`, the six amount wordings in the 150 sessions |
| rule | a buyer stop between the budget hold and the sandbox charge was treated as an unauthorized transaction and paused all of Haggle | the rail tells a buyer-released hold apart: the charge is refused, the hold stays released, the order is `stopped_by_buyer`, Haggle stays on | `test_haggle_transactions.BuyerStop` |
| rule | `next_use` was recorded only on `/haggle/orders`; completion, payment and refund were not recorded; a rejected first quote could become a savings baseline | metrics on every path (`counter/haggle/service.py` `record_metric` over `core.ledger.metric`); rejected quotes are marked `status_for_saving: rejected` so `core.ledger.check_saving` refuses them | `test_haggle_transactions.Metrics` |
| display | the web page's correction diff read `path/old/new`, but the API returns `field/before/after`, so it showed "undefined" | the page reads `field/before/after` | `test_haggle_web.PageFlows.test_result_link_and_correction_diff` |
| display | the injection report said similar-model injections do not apply, though purchase orders have must-have model versions | two similar-model injections now run (a must-have model met only by a look-alike; a version swap within one quote thread) | `test_haggle_regression.ReplayAll.test_similar_model_injections_run` |
| rule | a typed price left empty could count as nothing, and a list showed a partial sum as the total | an empty typed box is sent as unknown and pauses; `total_known` is false while any charge is unknown, and the page, list and command line say "not known yet" | `test_haggle_engine.ForgedBudget.test_typed_lines_with_an_unknown_amount_pause`, `test_haggle_service.YourPurchases` |
| evidence | published evidence held wall-clock times, generated ids and values that depend on which thread won a race | those fields were removed; concurrent cases publish counts and the cap invariant | two runs of `eval/haggle/check.sh` leave the published files byte-identical |

## Known limits

- The evaluation uses made-up sellers and a sandbox ledger: no real seller, buyer or payment takes part.
- Quote texts written in ways the line reader does not know pause as unclear amounts or unknown fees rather than pass.
- A quote is one passage, so injections that rely on a negation on another page belong to Fine Print's evaluation.
- Amounts spelled out with cents ("five dollars and fifty cents") are not read; they pause as unclear amounts.
