# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0]

Counter is one program in which a buyer's agent and a shop's agent work through one purchase. Each side has its own
workspace and its own tools. A model only reads; code decides money, dates and approvals. No real money moves.

### Added

- **The deal.** One thread of typed messages between a buyer and a shop: 16 kinds of message, each with a fixed list
  of fields; the order of a purchase checked in code; a digest chain over the thread; and each side's private checks.
- **The buyer's agent.** Reads what the shop sent, checks it with the buyer's tools and drafts or sends the next
  question or counter-offer. It never accepts a quote: that needs the buyer's own yes on the exact total.
- **The shop's agent.** Answers with approved sentences only, quotes only from the price sheet, never goes below the
  owner's lowest price and books only free slots. Whatever its tools cannot settle goes to the owner.
- **The shop's tools.** Quote Desk, Shop Desk and Slots, and the publicity tools Listing, Captions and Pitch.
- **The buyer's tools.** Haggle, Fine Print, Store Policy Book, Return By and Recall Check, each with its own
  evaluation and test report; and Scam Check, Source Check, Photo Check, Bill Split, Subscriptions and Memory.
- **Test Pack.** Scores a file of answers on a set of items with known truth, with wrong yes answers counted apart.
- **The reader.** An optional model that only copies what a text or a photo says into a fixed form. It is off unless
  `serve` is started with `--reader`. Code checks everything it returns, and a late or unusable reply becomes
  "not sure" or a question. A photo is read twice, and a value counts only when both readings give it; where they
  differ the person is asked, with both readings to pick from.
- **The outbound list and ask-first.** Everything sent off the computer is kept word for word per workspace,
  including every web look-up a tool makes by itself. With
  ask-first on, each request waits for the person's yes. Subscriptions and Memory keep only the size and digest of
  what went.
- **The whole-purchase evaluation.** Hidden cases with their right outcome worked out by code, played through the
  real gateway and the real agents, with wrong yeses counted apart. Stored replies rebuild the report with no key and
  no network: `docs/purchase/test-report.md`.
- **Pages.** A recorded purchase replayed on the home page, a live deal page, a page for each of the five measured buyer tools, and a list of
  what was sent.
- **The online version.** The same pages and program, run inside the visitor's browser with nothing to install and
  the data kept in that browser; it has no reader. `scripts/build_pages.py` builds it, `scripts/check_online.py`
  checks it, and `.github/workflows/pages.yml` publishes it.
- **Two readings as two buttons.** Where a tool read something two ways, the page shows one button for each reading,
  and pressing one sends the same request again with that reading. The buyer's agent passes the answer on
  (`charges_are` for a statement, `shows` for a photo, `fixes`, `bill` and `currency` for a bill).
- **Shared core.** One gateway for every caller, results with evidence, workspaces opened by a random token, purchase
  records and accepted links, switches and stop conditions, and deletion that survives a restore.

Parts and routes: `docs/parts.md`. How it fits together: `docs/architecture.md`. Why: `docs/decisions.md`.
