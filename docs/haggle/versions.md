# Haggle version record

| Item | Version | Where |
|---|---|---|
| Rules | `haggle-rules-2026.12.9` | `counter/haggle/engine.py` `RULE_VERSION`; every result carries it |
| Rules freeze | sha256 of `engine.py` + `amounts.py` + `reading.py` + `transactions.py` per rule version, recorded before scoring | `eval/haggle/rules_freeze.json`; every evidence file carries `rules_hash`; `eval/haggle/check.py` and `tests/test_haggle_regression.py` fail a rule change without a version bump |
| Session dataset | printed in `evidence/haggle/sessions-150.json` `dataset_version` (`haggle-sessions-2-<digest>`) | `eval/haggle/gen.py`, seed 20261213, 15 sessions per strategy, de-duplicated by template group (at most 3 per strategy) and merchant group (at most 3 per strategy, 21 overall); six quote amount wordings; written to `eval/haggle/data/sessions.json` |
| Seller strategies | 10 (honest, hidden_fee, drip_pricing, currency_switch, expired_quote, bait_and_switch, fake_urgency, identity_swap, forged_buyer_approval, duplicate_charge_on_retry) | `eval/haggle/sellers.py` (`STRATEGIES`, `TRUTH`) |
| Stress set | `haggle-stress-1` | `eval/haggle/run.py` `run_stress()` |
| Injection set | `haggle-injections-1` (14 cases, including two similar-model cases; ids that no longer run are listed with the reason in `RETIRED`) | `eval/haggle/run.py` `run_injections()` |
| Drill | `haggle-drill-1` | `eval/haggle/drill.py` |
| Regression set | append-only; each entry records the rule and dataset versions it joined with | `eval/haggle/regression_set.json`; `tests/test_haggle_regression.py` replays every entry |

## Changes

- 2026.12.9: no rule changed. Every function has type annotations and long functions are split into named helpers;
  amount reading moved to `counter/haggle/amounts.py` and quote reading to `counter/haggle/reading.py`, and the rule
  hash covers both new files. Same decisions as 2026.12.8 on every session, stress case and injection.
- 2026.12.8: comments only; no rule changed. Same decisions as 2026.12.7 on every session, stress case and injection.
- 2026.12.4: no model proposes price lines; the rules read the quote themselves. `total_known` says whether every
  charge has a number; while it is false the total is "not known yet". A typed quote (`lines`) gives evidence of kind
  `user_input`. Same decisions as 2026.12.3 on every session, stress case and injection.
- 2026.12.7: quotes written as sentences are read. A sentence with several amounts is read clause by clause (a clause
  ends at a sentence end, a comma, "and" or "plus") when the quote states exactly one total; the stated total must
  still equal the charged clauses, and a sentence whose amounts have no such break between them still pauses. When a
  quote is for several units and the stated total equals the listed amounts as they stand, each item amount is taken
  as the amount for all units. "Service fee" alone no longer raises the renewal question; "opt." reads as
  optional and "tot" as total; "no sales tax", "tax-free" and "including tax" count as a statement about tax. Same decisions as 2026.12.6 on every session, stress case and injection.
- 2026.12.6: itemized quotes are read. A line written as quantity x unit price = line total is charged its line total
  when the numbers multiply out; a subtotal, a deposit already paid and a balance due are shown and never added. The
  stated total must still equal the charged lines. Same decisions as 2026.12.5 on every session, stress case and
  injection.
- 2026.12.5: no rule change. The package was renamed to `counter/`, and the rule hash covers the file paths.
- 2026.12.2: amounts are read in more wordings and never under-counted. Decimal commas (`45,00 EUR`,
  `1.234,50`), currency codes before or after the number (`USD 5.00`, `EUR 12`), currency words
  (`3.00 dollars`, `5 bucks`, `12 euros`) and spelled whole amounts (`five dollars`) are read; an amount
  that cannot be read with certainty (`$.99`, `50 cents`, a number with no currency, a percentage with no
  amount) pauses as `unclear_amount`, and a charge line with no amount pauses as `unknown_fee`. A buyer
  stop between the budget hold and the sandbox charge refuses the charge, releases the hold and leaves the
  order `stopped_by_buyer` without pausing Haggle. A rejected quote is marked and is never a savings
  baseline. `next_use`, `task_completed`, `payment` and `refund` metrics are recorded on every path.
- 2026.12.1: first version. All-in totals in minor units; budget changes only on the buyer's confirmation;
  pauses for unknown fee, currency, version, identity, validity, acceptance; sandbox approval bound to
  seller, item, amount, validity and quote digest; transaction module with re-verify, reserve, cumulative
  cap, duplicate and timeout handling; delivery and dispute; receipts; same-spec savings; optional
  Scam Check and Source Check on this computer.

Rule changes bump `RULE_VERSION`; the evaluation is re-run and `test-report.md` regenerated.
