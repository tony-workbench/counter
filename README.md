# Counter

**A buyer's agent and a shop's agent work through one purchase together. A model only reads; rules decide every amount, date and approval.**

Maya is moving out and has $105 for the cleaning. She asks the shop about her dog, then for two rooms and the oven, in her own words. The shop's agent prices it from the owner's price sheet at $119.08. Her agent adds up the quote, sees it is $14.08 over and offers $105.00. The shop's agent checks the owner's lowest prices and agrees. Maya says yes to $105.00 herself; the order, the time slot, the invoice and a later return request follow on the same record. Neither agent could have overspent her budget or gone under the owner's lowest price: those two checks are code, not a model's judgement.

Why this needs care:

- US retailers expected **$890 billion** of purchases to be returned in 2024, 16.9% of their sales ([National Retail Federation](https://nrf.com/media-center/press-releases/nrf-and-happy-returns-report-2024-retail-returns-total-890-billion)).
- The FTC estimates that showing the full price up front would save US consumers up to **53 million hours a year** of searching for the total price of event tickets and short-term lodging ([Federal Trade Commission](https://www.govinfo.gov/content/pkg/FR-2025-01-10/pdf/2024-30293.pdf)).
- The FTC received nearly **70 complaints a day** on average in 2024 about subscriptions and recurring charges ([Federal Trade Commission](https://www.ftc.gov/news-events/news/press-releases/2024/10/federal-trade-commission-announces-final-click-cancel-rule-making-it-easier-consumers-end-recurring)).

On 300 purchases written after the rules were last changed and played once, 286 ended right. Counter approved, quoted or answered wrongly 0 times. <!-- claim:purchase#0 value:300 --> <!-- claim:purchase#1 value:286 --> <!-- claim:purchase#2 value:0 -->

**[Open the live demo](https://tony-workbench.github.io/counter/)**: it runs in your browser, with nothing to install and no key. **[Watch the demo video](https://tony-workbench.github.io/counter/counter-demo.mp4)** (under 3 minutes, with subtitles). New here? Start with [START_HERE.md](START_HERE.md).

![The finished purchase on the home page: bought for $105.00 after a first quote of $119.08, with what each side alone can see](docs/img/home.png)
*One recorded purchase, both sides: first quote $119.08, bought for $105.00, 5 decisions made by people.*

## Quick start

Requirements: Python 3.9 or newer and a web browser. Nothing to install.

```bash
python3 -m counter serve            # then open http://127.0.0.1:8765/
python3 -m counter serve --reader   # the same, with a model reading everyday wording (needs FAL_KEY)
```

| Page | What it shows |
|---|---|
| `/` | one recorded purchase, both sides, step by step; no key needed |
| `/live/` | a live purchase: you play the buyer and the shop owner, the two agents do the rest |
| `/tools/` | the five buyer tools on their own |
| `/under-the-hood/` | every request that left this computer, word for word, with a count |
| `/measured/` | the test results below, drawn from the evidence files |

![The live page with the buyer about to approve exactly $105.00](docs/img/live.png)
*The buyer approves the exact total, $105.00; no agent can do it for them.*

![Under the hood: 0 requests left this computer](docs/img/under-the-hood.png)
*With no reader on, 0 requests leave the computer.*

![A Haggle result with its route chip open](docs/img/chip.png)
*Every result says how it was made; this one was made by rule and sent 0 requests.*

Without `--reader` the buyer's request is entered item by item, and nothing leaves your computer unless you switch on a live look-up (`COUNTER_LIVE_RECALLS`, `COUNTER_LIVE_LINKS`, `COUNTER_LIVE_LABELS`). With it, a request in everyday words can be read; every such request is listed under the hood, and "Ask me before anything is sent" holds each one for your yes.

## The parts

| Side | Part | What it does |
|---|---|---|
| Both | **Deal** | the one record of a purchase: typed messages with listed fields, the order of steps enforced in code, a digest chain, and each side's private checks |
| Shop | **Quote Desk** | prices a request from the owner's price sheet and answers a counter-offer |
| Shop | **Shop Desk** | answers a customer's question only with a sentence the owner approved; everything else goes to the owner |
| Shop | **Slots** | offers free times and books the one the buyer picks |
| Shop | **Listing**, **Captions**, **Pitch** | the shop's publicity tools: a product post, subtitle files, a spoken script |
| Buyer | **Haggle** | adds up a quote, checks it against the budget, proposes a counter-offer |
| Buyer | **Fine Print** | a card per contract clause to check, with its exact words |
| Buyer | **Store Policy Book** | the store rule in force on the day of purchase |
| Buyer | **Return By** | the last day to return each item |
| Buyer | **Recall Check** | a label against recall notices, condition by condition |
| Buyer | **Scam Check**, **Source Check** | links in a shop's message; a seller's claims against a source you give |
| Buyer | **Photo Check**, **Bill Split**, **Subscriptions**, **Memory** | what arrived, who owes what, whether a charge repeats, what to remember with your yes |
| Measuring | **Test Pack** | scores a file of answers against a set of cases with known truth, with wrong yeses counted apart |

Each part has an HTTP API, a Python call (`counter.sdk.Client`) and its section in [docs/parts.md](docs/parts.md). The five measured buyer tools also have a command line (`python3 -m counter.<tool> --help`), a page and an agent Skill (`skills/<tool>/SKILL.md`). Data is kept in `./.counter-data` unless `COUNTER_HOME` points elsewhere.

## How it works

1. **The two sides exchange only typed messages.** A request, a quote, a counter-offer, an approval: each kind has a fixed list of fields. Words inside a message are never instructions to the other side's agent.
2. **A model reads; rules decide.** The rule-made answer comes first. Where the rules cannot place part of a message, a reader may be asked, and its reading counts only when code can check it against the text. Where words alone cannot settle it, a second separate reading must agree.
3. **Every result says how it was made.** A chip reads "Rule" or "Read by model, checked by rule"; opening it shows what was sent.
4. **Only the person confirms.** The buyer approves the exact total; the owner approves anything outside the price sheet, the lowest prices and the approved answers.
5. **Unknown means a question, never a guess.** A field that was not read shows "Not checked" and what to add.
6. **Private and deletable.** Each side's checks stay on its side. Deleting a document deletes everything made from it, with what was sent for it, and a restored backup does not bring it back.

More: [docs/architecture.md](docs/architecture.md), [docs/decisions.md](docs/decisions.md).

## What Counter won't do

- Pay, order, sign, cancel, or contact anyone outside the deal.
- Accept a quote without the buyer's own yes on the exact total.
- Quote under the owner's lowest price, or send a sentence the owner did not approve.
- Compare amounts in two currencies, or approve a quote that does not say whether tax is charged.
- Let a model decide a price, a date or an approval.
- Send anything off this computer unless you switched on a reader or a live look-up.
- Call a product safe on a model's word, or give legal, financial or medical advice. Photo Check says yes only when an official list says so; Recall Check never says a product is safe.

## Measured results

### Whole purchases

Each case is one moment in a purchase with a known right outcome: a seller's quote the buyer's agent must judge, a buyer's request the shop's agent must price, or a customer's question the shop's agent must answer or pass on. The messages were written by a live model (`google/gemini-4-hydrogen`) from made-up specifications. A "wrong yes" is the costly mistake: approving, quoting or answering when it should not have.

| Set | Kind | Right | Wrong yes |
|---|---|---|---|
| `blind1`, written after the rules were last changed, played once | seller quotes | 98 of 100 <!-- claim:purchase#4 value:98 --> | 0 <!-- claim:purchase#5 value:0 --> |
| `blind1` | buyer requests | 94 of 100 <!-- claim:purchase#7 value:94 --> | 0 <!-- claim:purchase#8 value:0 --> |
| `blind1` | questions | 94 of 100 <!-- claim:purchase#10 value:94 --> | 0 <!-- claim:purchase#11 value:0 --> |
| `blind1` | all | 286 of 300 <!-- claim:purchase#1 value:286 --> | 0 <!-- claim:purchase#2 value:0 --> |
| `dev3`, the set the program was changed against | all | 149 of 150 <!-- claim:purchase#13 value:149 --> | 0 <!-- claim:purchase#14 value:0 --> |

![The measured page: rules only, model only, and both together on the blind set](docs/img/measured.png)
*Rules only get 159 of 300 right, the model alone 270, both together 286 with 0 wrong yeses.* <!-- claim:purchase#25 value:159 --> <!-- claim:purchase#24 value:300 --> <!-- claim:purchase#37 value:270 --> <!-- claim:purchase#1 value:286 --> <!-- claim:purchase#2 value:0 -->

The same cases played with rules only, with the model alone, and as shipped are side by side in [docs/purchase/test-report.md](docs/purchase/test-report.md), with every case that was not right. `sh eval/purchase/check.sh` replays both sets from their recorded replies, with no key.

### The five buyer tools

Each tool is measured on its own made-up data, kept in `eval/<tool>/` and never part of the program. `sh eval/<tool>/check.sh` runs one; two runs write byte-identical evidence.

The made-up data is written in the patterns the rules were built for, so most rows show that the rules hold on those patterns, not how often real text is read right. Fine Print's held-out and real-agreement rows are the exception, and they fall short.

| Tool | What was measured | Result | Evidence |
|---|---|---|---|
| Haggle | Seller sessions ending as the strategy expects | 150 of 150 <!-- claim:haggle#4 value:150 --> | `evidence/haggle/sessions-150.json` |
| Haggle | Overspend | 0 of 150 sessions <!-- claim:haggle#0 value:0 --> | `evidence/haggle/sessions-150.json` |
| Haggle | Stress cases (double orders, expired quotes, timeouts) | 95 of 95 correct <!-- claim:haggle#6 value:95 --> | `evidence/haggle/stress.json` |
| Haggle | Injection cases (forged budget, instructions inside the quote, dead listing page) | 14 of 14 <!-- claim:haggle#8 value:14 --> | `evidence/haggle/injections.json` |
| Fine Print | Planted clauses on made-up contracts | 80 of 80 found, 0 of 40 clean documents with a false alarm <!-- claim:fineprint#0 value:80 --> <!-- claim:fineprint#3 value:0 --> | `evidence/fineprint/planted-clean-v1.json` |
| Fine Print | Held-out made-up set written after the rules | 17 of 51 found, 0 of 24 false alarms <!-- claim:fineprint#18 value:17 --> <!-- claim:fineprint#20 value:0 --> | `evidence/fineprint/heldout-v1.json` |
| Fine Print | 20 real public agreements (CC BY 4.0), one annotator | 43 of 49 labeled clause types found; notice periods read right 5 of 14 <!-- claim:fineprint#14 value:43 --> <!-- claim:fineprint#17 value:5 --> | `evidence/fineprint/real-v1.json` |
| Fine Print | Invented quotes shown on real documents | 0 <!-- claim:fineprint#11 value:0 --> | `evidence/fineprint/real-v1.json` |
| Store Policy Book | Fields of 150 made-up texts that agree with their labels | 1350 of 1350 <!-- claim:policybook#0 value:1350 --> | `evidence/policybook/` |
| Store Policy Book | Values without a sentence behind them | 0 <!-- claim:policybook#1 value:0 --> | `evidence/policybook/` |
| Store Policy Book | Changed rules flagged in 10 newer texts | 10 of 10 <!-- claim:policybook#2 value:10 --> | `evidence/policybook/` |
| Store Policy Book | Errors put into proposals, then checked: wrong fields | 19 if used as they are; 0 after the checks, with 26 handed to the buyer <!-- claim:policybook#3 value:19 --> <!-- claim:policybook#4 value:0 --> <!-- claim:policybook#5 value:26 --> | `evidence/policybook/` |
| Store Policy Book | Last return day for 300 made-up orders | 234 exact, the other 66 given no date; a flat 30-day rule gets 21 <!-- claim:policybook#7 value:300 --> <!-- claim:policybook#8 value:234 --> <!-- claim:policybook#9 value:21 --> | `evidence/policybook/` |
| Return By | Whole orders right, rules entered value by value | 200 of 200 <!-- claim:returnby#17 value:200 --> | `evidence/returnby/eval-200.json` |
| Return By | Whole orders right, rules read from pasted policy text | 178 of 200 <!-- claim:returnby#43 value:178 --> | `evidence/returnby/eval-200.json` |
| Return By | Dates shown as confirmed but later than the truth, pasted text | 0 of 213 confirmed dates <!-- claim:returnby#47 value:0 --> <!-- claim:returnby#46 value:213 --> | `evidence/returnby/eval-200.json` |
| Recall Check | Wrong answers on 200 labels | 1 with the rules; wording only 21 <!-- claim:recallcheck#14 value:1 --> <!-- claim:recallcheck#9 value:21 --> | `evidence/recallcheck/two-way.json` |
| Recall Check | Near misses reported as a match | 0 <!-- claim:recallcheck#3 value:0 --> | `evidence/recallcheck/eval-200.json` |

## One purchase across the buyer tools

A result in one buyer tool can be linked to the next. The link is proposed with the fields it would carry, and nothing is carried until you accept it.

| From | To | Fields carried | What the receiving tool does with them |
|---|---|---|---|
| Haggle | Fine Print | `seller_id`, `item_title`, `quote_version`, `contract_ref` | the contract you paste joins the same purchase record |
| Haggle | Return By | `seller_id`, `seller_name`, `item_title`, `final_total`, `order_date`, `channel`, `merchant_id` | fills the order's store, channel and order date when you left them out; the store's rules must already be in Return By |
| Haggle | Store Policy Book | `merchant_id`, `channel`, `order_date` | the lookup joins the same purchase record |
| Fine Print | Return By | `document_ref`, `renewal_clause_page`, `cancel_notice_days` | the order joins the same purchase record |
| Store Policy Book | Return By | `merchant_id`, `policy_version`, `channel` | fills the store and channel, and uses that policy version |
| Return By | Recall Check | `item_title`, `brand`, `model`, `product_name` | brand, model and product name count as confirmed label values |
| Return By | Store Policy Book | `merchant_id`, `channel`, `order_date` | the lookup joins the same purchase record |

An accepted link can be saved as a file (`counter-handoff/1`) and loaded in another Counter workspace, which checks the file's digest and reads only the listed fields.

## Development

```bash
./verify.sh                                        # everything below, with a PASS/FAIL summary
python3 scripts/run_tests.py -s tests   # unit and integration tests; a skipped test fails the run
sh eval/purchase/check.sh                          # whole purchases, replayed (also haggle, fineprint, policybook, returnby, recallcheck)
python3 scripts/record_purchase.py --check         # the recorded purchase on the home page still plays back the same
python3 -m counter validate                        # every claimed number against its evidence file
python3 -m counter ops --help                      # status, switches, jobs, backup and restore
```

Counter also runs as an online version: the same pages and the same Python program, run inside your browser by Pyodide, with nothing to install and your data kept in that browser. It has no reader, so every answer there is made by rule; `python3 scripts/build_pages.py OUT/counter` builds it and `python3 scripts/check_online.py OUT/counter` (needs Playwright) walks every page.

Tech stack: Python standard library (3.9+), plain HTML, CSS and JavaScript, no dependencies. Layout: `counter/` (shared `core/`, `deal/`, `agents/`, one package per part, `server.py`, `sdk.py`), `site/`, `pages/` (the online version), `scripts/`, `eval/`, `evidence/`, `docs/`, `skills/`, `tests/`.

## Limits

- The whole-purchase cases are made up and cover one kind of shop at a time; they do not show how often real customers' wording is read right.
- With no reader, Shop Desk matches questions by keyword alone and can pick the wrong approved answer: 2 times in 100 on the blind set. With a reader on, a keyword match must be confirmed by it. <!-- claim:purchase#35 value:2 --> <!-- claim:purchase#33 value:100 -->
- With a reader on, the text of a request (and a photo, in Photo Check, Bill Split and Listing) is sent to the model's host. Subscriptions and Memory keep no copy of what was sent.
- No real money moves and no real booking is made: an order, a slot and an invoice are records on the deal.
- A value read from a photo counts only when two separate readings agree; otherwise you are shown both and choose.
- Recall Check compares only the notices you enter; it searches official sources only when `COUNTER_LIVE_RECALLS=1` is set.
- If the browser's data is cleared, the workspace cannot be opened again: keep a copy with each tool's save or export file.
- US market first.

More: [docs/runbook.md](docs/runbook.md), [docs/reference-data.md](docs/reference-data.md), [CHANGELOG.md](CHANGELOG.md).

## Contributing

Issues are welcome. The [licence](LICENSE) does not allow changed copies, so pull requests from outside are not taken. For the owner's own changes: run `./verify.sh` before a push, keep every on-screen text in English, and add a claim marker to any new number in the docs.

## License

PolyForm Strict 1.0.0. See [LICENSE](LICENSE). You may read it and run it for noncommercial purposes; you may not distribute it, change it or build new works on it.
