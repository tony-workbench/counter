# Return By: failures and how they are traced

## Five stages

Every failed order of both passes of the evaluation (complete rule records, and rules read from pasted policy text) is
traced through five stages and written to `evidence/returnby/eval-200-traces.json`:

| stage | what is kept | a failure here means |
|---|---|---|
| `input` | the input with order numbers and ZIP codes masked, its format | the email could not be read, or the number of item lines differs from the email |
| `extraction` | what the parser recognized: merchant, order date, membership, per item delivered/expected date and the flags (final sale, opened, custom, seller) | a fact was read wrongly (for example a quoted older delivery date) |
| `evidence` | envelope problems and unverified quotes | a quote is not the text at its range |
| `rule` | per item status, action, date, certainty, policy version | facts and quotes were right but the rule decision differs from the labeling spec |
| `display` | the "Can I still return it?" sentences | the decision was right but the words shown disagree with it |

The stage is the first one that disagrees with the scenario facts, in that order.

## Current batch

See `docs/returnby/test-report.md` (generated): it lists every failed order of both passes. The counts are read from
`evidence/returnby/eval-200.json`, never typed here. 0 failures with complete records means none was observed in these
200 synthetic orders; it is not a claim that none can happen. The sensitivity check
(start-day rule broken on purpose) shows the same harness reporting failures, all traced to the `rule` stage.

## Known limits (not failures of this batch, but where failures would come from)

- **Same author.** The generator, the labeling spec and the product were written in the same build. The spec
  (`eval/returnby/spec.py`) does not import the product and has its own date arithmetic and its own holiday
  list, but the conventions (for example "an unstated final action is labeled must-arrive") were chosen by the
  same author. Agreement shows the rules match the written spec on these templates, not real-world accuracy.
- **Pasted policy text.** Fixed rules read it sentence by sentence. A detail in a separate sentence is read
  conservatively, and unusual wording leaves a value unknown; typing the value settles it.
- **Templates.** 200 orders come from 64 templates over 12 merchant groups (counts in the evidence file).
  Real emails are far more varied: other date formats, other item-line layouts, HTML-only emails, several
  orders in one email. These templates do not cover them.
- **Small slices.** Forwarded emails with quoted older dates, injected instructions, split shipments,
  third-party sellers and dead policy pages each have fewer than 20 samples; they are reported and not judged.
- **Business days** follow the policy text's own definition in the evaluation; a real policy that says
  "business days" without defining them gives a confirmed date only under the US federal holiday convention,
  which the product states in its rule path.

## Cases the product handles on purpose (regression tests)

| case | test |
|---|---|
| Worked example: ship by Dec 16, request by Dec 31, final sale excluded first | `test_returnby_service.Envelope` |
| Purchase before a policy change keeps the older version | `test_returnby_engine`, `test_returnby_service` |
| Cross-year date (delivered Dec 20 + 30 days -> Jan 19) and a year inferred from the email date | `test_returnby_engine`, `test_returnby_eval.Spec` |
| Forwarded email quoting an older delivery line: the quoted date is ignored | `test_returnby_engine` |
| Unstated start day / day type / action: conservative, never confirmed | `test_returnby_engine` (older version, missing delivery) |
| Holiday and membership extensions that may or may not stack | `test_returnby_service.HolidayAndMembership` |
| Third-party seller without a note: to confirm; with a note: the note governs | `test_returnby_engine`, `test_returnby_service`  |
| Split shipment: undelivered item to confirm, later package merged, no duplicate reminder | `test_returnby_service` |
| Delivery-date correction: recomputed, old reminders revoked, diff shown | `test_returnby_service` |
| Notification failure stays in the app | `test_returnby_service` |
| Rules cannot be read: order saved, evidence accepted, one reminder after recovery | `test_returnby_outage` |
| Rules added or changed later: saved orders checked again with the reason | `test_returnby_outage` |
| A confirmed date without a verified rule pauses the capability | `test_returnby_service.DisplayGuard` |
| The harness catches a broken start-day rule | `test_returnby_eval` |
| No order date and a policy change in the purchase window: readings under each candidate version, earliest date, conservative | `test_returnby_fixes.MissingOrderDateAndPolicyChange`; templates `mixed-oakhollow-version-no-order-date` |
| Delivery time with no ship-to region: earliest plausible local date, not confirmed | `test_returnby_fixes.GuessedTimeZone`; template `mixed-maple-row-stamp-no-ship-to` |
| No rules entered: no date, and what to add | `test_returnby_stores.NothingEntered` |
| The order's store is not one you entered: a question, never another store's rules | `test_returnby_stores.StoreMatch` |
| An item whose kind is not known gets the earliest date, never confirmed | `test_returnby_stores.Rules` |
| Deleting rules deletes every date made from them | `test_returnby_stores.Private` |
| Hand-off values only from an accepted hand-off; "Link this receipt to ...?" proposal | `test_returnby_fixes.HandOffs` |
| Category words match whole words ("socket" is not "sock"; "game" alone is not a toy) | `test_returnby_fixes.CategoryWords` |
| "Ship it back" is the ship action | `test_returnby_fixes.TermsWording` |
| Completion, unprompted next use and confirmed refunds are recorded | `test_returnby_fixes.Metrics`, `test_returnby_service` |

Every fix adds a test here or a template in `eval/returnby/gen.py`.
