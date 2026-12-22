# Architecture

Counter is one program. A buyer's agent and a shop's agent work through one purchase on a deal. Each side keeps its
own workspace and its own tools, and the two sides exchange only typed messages. A model, when one is turned on, only
reads; code decides money, dates and approvals. No real money moves.

```text
site/ (web pages)   chat.py (structured messages)   sdk.py (Python)   skills/ (Skill scripts)   agents/ (buyer, shop)
        \                  |                            |                   |                      /
         +--------- Toolkit.call  (the gateway: token, purpose, input, switches, repeated requests)
                           |
   deal/                                         the thread of typed messages between a buyer and a shop
   quotedesk/ shopdesk/ slots/ listing/ captions/ pitch/                           the shop's tools
   haggle/ fineprint/ policybook/ returnby/ recallcheck/                           the five measured buyer tools
   scamcheck/ sourcecheck/ photocheck/ billsplit/ subscriptions/ memory/           more of the buyer's tools
   testpack/                                                                       scoring
                           |
   core/: envelope (Result, Evidence, Missing) · db (SQLite) · blobs (private files)
          reader (the one place a model is called) · outbound (what was sent, and ask-first)
          outbox (events written with the change) · reminders and to-dos · dossier (links between tools)
          controls (switches, stop conditions, source freshness) · ledger (costs, quota, metrics)
          lifecycle (delete, backup, restore with tombstones) · workspaces (random tokens)
          handoff_file (an accepted link as a file) · policy_schema (store policy records)
   router.py (the paste box: which tool reads this)
```

`counter/__init__.py` names the five measured buyer tools (`PRODUCTS`) and every other part (`SERVICES`).
`docs/parts.md` describes each part and its routes. Operator commands are in `docs/runbook.md`.

## The gateway

Every channel calls `Toolkit.call` (`counter/core/kit.py`): the web pages, structured messages, the Python client, the
Skill scripts and the two agents. One call does this, in order:

1. The token opens one workspace. Nothing else identifies a caller.
2. The purpose must be the one the route names. The route's required fields must be present.
3. The part's switch must be on (`capability:<part>`).
4. With an `Idempotency-Key`, a repeated request returns the first answer again. The same key with a different
   request is refused.
5. The part's handler runs and returns a `Result`, or a plain record for a list or a setting.
6. A `Result` is stored with its evidence, its sources, its costs and a `result.created` event in one transaction.

## Results and evidence

Every result carries `result_id`, `status`, `evidence`, `missing`, `rule_version` and `checked_at`
(`counter/core/envelope.py`). Each evidence item carries `source`, `version`, `text_range`, `digest` and
`permitted_use`. A quote in an evidence item is always the exact text of its source at `text_range`. A value typed by
hand is evidence of kind `user_input`, shown as "entered by you". `missing` lists what is still unknown, with a reason
and, where there is one, the question to ask.

A result also carries a `route` note that says how the answer was made:

| Field | Meaning |
|---|---|
| `by` | `rules` when code alone made the answer; `reader_checked_by_rules` when a reader was asked and code checked what it read |
| `requests_sent` | how many requests this call sent or recorded |
| `waiting_for_your_yes` | how many requests of this call wait for the person's yes (ask-first) |
| `ms` | how long the call took |

A correction (`POST /results/<id>/correct`) runs the same route again with the changed input. It makes a new result,
marks the old one out of date and lists what changed.

## The deal

A deal is one thread of typed messages for one purchase (`counter/deal/thread.py`). A shop opens a counter and hands
out its code. A buyer who has the code starts a deal there. From then on the buyer's workspace and the shop's
workspace share that thread and nothing else.

A message is one of these kinds. A field that is not listed for its kind is refused. Fields in bold are required.

| Kind | Sent by | Fields |
|---|---|---|
| `ask` | buyer | **`text`** |
| `quote_request` | buyer | `text` or `lines` (item, quantity), at least one; `needed_by` |
| `answer` | shop | **`text`**, `sentences` (text, rule id, rule version), `sent_to_owner`, `answered_by` |
| `policy` | shop | **`text`**, **`effective_date`**, `channel`, `url`, `store_name` |
| `quote` | shop | **`quote_ref`**, **`version`**, **`text`**, **`currency`**, **`total_minor`**, **`valid_until`**, `seller_name`, `seller_id`, `item`, `terms_text` |
| `counter_offer` | buyer | **`quote_ref`**, **`version`**, **`offer_total_minor`**, **`currency`**, `note` |
| `accept` | buyer | **`quote_ref`**, **`version`**, **`total_minor`**, **`currency`**, `approved_by` |
| `order` | shop | **`order_ref`**, **`quote_ref`**, **`version`**, **`total_minor`**, **`currency`**, **`order_date`**, **`text`**, `channel` |
| `slot_offer` | shop | **`slots`** (slot reference, local start, UTC start, minutes, label), `for_what` |
| `slot_pick` | buyer | **`slot_ref`**, `note` |
| `slot_confirm` | shop | **`slot_ref`**, **`booking_ref`**, `local_start` |
| `invoice` | shop | **`invoice_ref`**, **`order_ref`**, **`total_minor`**, **`currency`**, **`text`** |
| `return_request` | buyer | **`order_ref`**, **`item`**, **`reason`** |
| `return_answer` | shop | **`order_ref`**, **`text`**, `return_ref`, `sentences` |
| `notice` | shop | **`notice_ref`**, **`text`**, `published`, `url` |
| `close` | either | `reason` |

`GET /deal/kinds` returns the same list from the code.

The order of a purchase is a state machine in code. The stage is read from the thread alone: `talking`, `quoted`,
`accepted`, `ordered`, `invoiced`.

| Message | Accepted only when |
|---|---|
| `quote` | no quote was accepted yet, and its version is the next one for that quote reference |
| `counter_offer`, `accept` | it names the newest quote, its version and its currency, and no quote was accepted yet |
| `accept` | also: its total is the quote's total, and today is not after the quote's valid-until date |
| `order` | a quote was accepted, there is no order yet, and it carries the accepted quote, version, total and currency |
| `invoice` | there is an order, there is no invoice yet, and it carries the order's reference and total |
| `slot_pick` | the slot is among the slots the shop last offered |
| `slot_confirm` | the slot is the one the buyer picked |
| `return_request`, `return_answer` | it names this deal's order; an answer also needs a request |

Text inside a message never changes these rules.

Each message keeps a digest of its own content chained to the digest of the message before it. The thread reports
`chain_ok`: true when every digest follows, false when a message was changed, and unknown once a message was erased.

Each side can note which of its own saved results checked a message (`POST /deal/check`). Those notes are that side's
private checks: the other side never sees them. Leaving a deal erases the leaving side's messages (kind and time
stay, fields go) and closes the deal.

## The two agents

`counter/agents/buyer.py` and `counter/agents/shop.py` are clients of the gateway. An agent holds its user's token and
nothing more. It reads the thread with `GET /deal/thread`, calls its side's tools through `Toolkit.call` with the
purpose each route names, and sends with `POST /deal/send`. So an agent passes the same checks as any other caller,
and it cannot read the other side's workspace.

An agent has no knowledge of its own. Every number it reports comes from a tool's saved result, and the step names
that result. A step is safe to call again: each message carries a request key, so nothing is sent twice. What each
agent may send on its own, and what always needs its user, is in `docs/parts.md`.

## The reader

`counter/core/reader.py` is the one place a model is called. A model here only reads: it copies what a photo, a
statement line or a message says into a fixed form. Every decision after that is code.

The contract every part keeps:

- No reader is on unless the person running Counter turns one on (`python3 -m counter serve --reader`). With none,
  every part works from what is typed or pasted.
- A part asks a reader with `read(task, instructions, text, images)` and gets back one JSON object.
- Code checks what the reader returned against the text it was given: a quote must be in that text character for
  character, a number must be written there, a chosen item must be on the caller's own list.
- A reply that is late raises `ModelTimeout`. A reply that is not the object asked for raises `ModelMalformed`. A
  part turns both into "not sure" or a question, never into a guess.
- Text inside what is read never changes a rule. Parts list such text under `ignored_instructions`.

Three readers exist:

| Reader | What it does |
|---|---|
| `LiveReader` | Calls `google/gemini-4-hydrogen` at fal.run. The key comes from the environment variable `FAL_KEY` and is sent to fal.run and to no other host. Another endpoint needs its own key given by name, and must use https. |
| `Recorder` | Wraps a reader and keeps each reply in a folder, one file per request. |
| `Replay` | Answers from such a folder and calls nothing. A request that was never recorded counts as a reader that did not answer. |

Where a reader is used:

| Part | What the reader does there |
|---|---|
| Quote Desk | reads a request the rules could not place on the price sheet, sentence by sentence |
| Shop Desk | names the approved sentence for a question, and confirms a keyword match |
| Listing | copies what a photo shows; offers wording for a confirmed fact |
| Captions | drafts a translation |
| Pitch | drafts wording for a script |
| Scam Check | adds entries to the form about what a message claims and asks for |
| Source Check | proposes which sentence of a source supports a claim |
| Photo Check | copies a photo into the form; proposes a label sentence for a medicine |
| Bill Split | copies a photo of a bill; maps a message about who had what |
| Subscriptions | names the merchant behind a cleaned statement description |
| Memory | proposes candidates from a sentence |

The deal, Slots, Test Pack and the five measured buyer tools read with fixed rules only. Recall Check can take a
wording model passed to `Toolkit(model=...)` for the summary of its comparison; `counter/core/model.py` rejects a
malformed or late answer, and the program's own summary is then used.

### Prompt catalogue

Every request to a reader has a task name. The task, the instructions and the text together name a recorded reply
(`request_id` in `counter/core/reader.py`), so the wording of a prompt is never changed without recording again. A
photo is read twice (`read_twice`); the second request has the same task name with `#2` added.

| Task | File | What the reader is asked | What code checks afterwards |
|---|---|---|---|
| `quotedesk_request_lines` | `counter/quotedesk/reading.py` | per sentence of a request: which price sheet items are asked for, how many, in which words | the item is one of the sheet's own names; the quoted words stand in that sentence as whole words and name that item more than any other; the quantity is written in those words; otherwise the line is dropped and the customer is asked |
| `quotedesk_confirm_items` | `counter/quotedesk/reading.py` | a second, separate reading of the pieces the first reading left unsure: which sheet item, or nothing | a piece counts only when this reading gives exactly one answer and it is the same item as the first reading |
| `shopdesk_pick_sentence` | `counter/shopdesk/service.py` | for one part of a customer's message: the id of the approved answer that answers it, or none | the id must be one of the shop's published rules (`counter/shopdesk/engine.py`); a keyword match the reader does not confirm goes to the owner; the reply text is never sent to a customer |
| `listing_photo_notes` (read twice) | `counter/listing/engine.py`, asked in `counter/listing/service.py` | copy what a product photo shows: a description and a visible price | both readings must give the same price in minor units, else a question with both readings; the notes are marked unverified and never used in the copy |
| `listing_wording` | `counter/listing/engine.py`, asked in `counter/listing/service.py` | other wording, per channel, for facts the owner confirmed | `engine.build` keeps a line only when it states nothing beyond the confirmed facts; other keys in the reply are listed as ignored; a failed reply leaves the owner's own wording |
| `captions_translate` | `counter/captions/engine.py`, asked in `counter/captions/service.py` | translate the cue lines, with names and numbers replaced by markers | one line per cue, else malformed; a line that does not carry exactly its source line's markers is dropped; names and numbers are put back from the original (`engine.unmask`); other keys are listed as ignored |
| `pitch_draft` | `counter/pitch/engine.py` | draft the shots of a script from a description, within a length | the reply has the shape asked for (`valid_draft`); every shot passes the script checks (`violations`): claims are in the description, no dates, word rate per second; a shot that breaks a check is dropped |
| `pitch_fix` | `counter/pitch/engine.py` | the same draft again with the rules it broke, to be fixed | the same checks; the better of the two drafts is kept |
| `scamcheck_form` | `counter/scamcheck/form.py` | fill the form about a message: who it claims to be from, what it asks for, an offer, a threat, a promise of money | every entry needs a quote that is in the message character for character (`_locate`), else it is dropped and listed; kinds must be on the fixed lists; the rules' own form is the base and is kept when the reader fails |
| `sourcecheck_propose` | `counter/sourcecheck/engine.py` | for each claim: the sentence of a given source that supports it | the quote must be in the named source; the claim is then judged by the same rules as a quote the caller gave; a quote that is not in a source is counted under `not_in_source` |
| `photocheck_copy` (read twice) | `counter/photocheck/engine.py`, asked in `counter/photocheck/service.py` | copy a photo of a plant, a food label or a medicine into the form | a value counts only when both readings give it; lists keep the entries both give; where they differ the answer is NOT_SURE with both readings as choices; printed instructions are listed as ignored |
| `photocheck_label_sentence` | `counter/photocheck/pills.py`, asked in `counter/photocheck/service.py` | the sentence of a drug label that warns about one of the buyer's medicines | the sentence must be in the label text and name the medicine, or a group the medicine's own label names |
| `billsplit_copy` (read twice) | `counter/billsplit/intake.py`, asked in `counter/billsplit/service.py` | copy a photo of a bill: lines, subtotal, charges, total, currency | both copies go through the same form check as typed input; a value counts only when both readings give it; the sums must add up (`counter/billsplit/engine.py`); a difference is a question with both readings |
| `billsplit_who_had_what` | `counter/billsplit/intake.py`, asked in `counter/billsplit/service.py` | map a message about who had what onto the bill's lines | the mapping goes through the same split rules as a typed table: every line needs an owner, shares add up to the total, tips are bounded |
| `subscriptions.name_merchants` | `counter/subscriptions/names.py` | name the merchant behind each cleaned statement description | the id must be one that was asked; the name must be non-empty text that does not read like an instruction; the kind must be on the fixed list; a skipped description is asked once more, then keeps its code name |
| `subscriptions.same_merchant` | `counter/subscriptions/names.py` | which of the given names are one merchant | only names the code itself sent are kept; a group needs two of them |
| `subscriptions.steady_plan` | `counter/subscriptions/names.py` | which repeating charges look like a plan (merchant, description and pattern in words; never an amount or a date) | only whole-number ids that were asked count; a late or malformed reply is no answer, never a "no" |
| `memory.candidates` | `counter/memory/extract.py`, asked in `counter/memory/service.py` | propose facts worth remembering from one sentence | each candidate is checked against the sentence (`extract.check`): a known topic name and a value that stands in the sentence; the rest is listed as dropped; nothing is saved without the person's yes |

Recall Check does not use `read`: a wording model passed as `Toolkit(model=...)` may propose its summary through
`run("recall_explain", ...)`, and `counter/core/model.py` and the service reject any proposal that is malformed, late
or changes the status.

## The outbound list and ask-first

`counter/core/outbound.py` keeps, per workspace, everything the program sent off this computer.

- With no reader and no live look-up switched on, nothing leaves and the list is empty.
- When a part asks a reader, or looks up a web address, one row is written: who it went to, the exact words, the
  reply, how long it took and which result it was for. A reader that did not answer is written down too.
- A web look-up (Scam Check's short links and registration dates, Photo Check's drug labels, Recall Check's official
  sources) is a row of kind `web`: the host, what it was for, the method and exact address, the status of the answer
  and not its body. The code that makes the request gets `web_log(ctx)` from `counter/core/weblog.py`.
- A photo is read twice, so it writes two rows; the second request's task ends in `#2`.
- A photo is kept as its size and digest, not as the picture.
- Subscriptions and Memory store nothing of what is pasted into them. For those two, a row keeps the instructions,
  the size and the digest of what went, and neither the words nor the reply.
- A reader that answers from recorded replies sends nothing. Its rows are listed and not counted as sent.

Ask first: a workspace can switch on "ask me before anything is sent" (`POST /outbound/ask-first`). Then a request to
a reader is not sent. It waits in the list with its exact words, and the part goes on with what its rules alone can
say. The person says yes or no to that one request (`POST /outbound/decide`). A yes covers those exact words once;
running the step again sends it. A no sends nothing.

`GET /outbound` returns the rows, how many left this computer and how many wait for a yes. The page "Under the hood"
shows them. Each row has `usage`: the input, cached input and output tokens the reader's service
reported for that request, or null when it reported none (a recorded reply, a web look-up, a waiting request).

## Workspaces

- There are no accounts. `POST /session/anonymous` makes an empty workspace and a random token
  (`counter/core/workspaces.py`); only the token's digest is stored. The token opens that one workspace and nothing
  else does. The web page keeps it in the browser, the command lines in `<home>/cli-session` (Store Policy Book's in
  `<home>/session.token`), mode 0600.
- To move a tool's data to another browser or computer, export it to a file and import the file there.
- Reads check access twice: `Toolkit._access` (an ordinary 403, which never pauses anything) and `_guard_egress`
  right before a row leaves (`result`, `results`, `todos`, `search`, purchase record views). A row that reaches the
  guard without a right to it triggers the `cross_workspace_read` stop condition, and the part pauses until every
  resume step is recorded.

## Deleting, backup and tombstones

- Each part has its own delete routes; each deletes the item and everything made from it.
- `POST /me/delete` with `confirm: "delete everything"` deletes the workspace: results, records, files, reminders,
  search entries, the outbound list, and everything the workspace put on any deal.
- Every deletion is also written to `tombstones.log`, an append-only file kept outside the database
  (`counter/core/lifecycle.py`). A backup carries the log. Restore merges the logs it is given and applies every
  deletion again, so restoring an older backup never brings deleted data back. Restore refuses a home that has no
  log unless the newest log is given. Messages a side erased by leaving a deal are erased again the same way.

## Purchase records and links

- A purchase record (`counter/core/dossier.py`) groups the saved results of one purchase.
- A link proposes the exact fields one tool would pass to another. Nothing passes until the user accepts, and only
  the fields listed in `dossier.HANDOFF_FIELDS` for that pair of tools pass. Accepting without a purchase record
  creates one titled from the item and attaches the source result.
- The receiving tool reads the passed fields with `ctx.handoff_fields(handoff_id)`, which refuses unless the link was
  accepted, is in this workspace and is addressed to that tool. A call whose payload holds `handoff_id` joins the
  link's purchase record. `/dossier/` can also attach any saved result. An accepted link to Fine Print, Return By or
  Recall Check has an **Open** button to `/<product>/?handoff=<id>`; that page sends the link with the next check.
- What each receiver does with the fields: Return By fills the order's store, channel and order date when they were
  left out and pins a passed policy version; Recall Check counts brand, model and product name as confirmed label
  values; Fine Print and Store Policy Book join the result to the purchase record. `tests/test_handoff_chain.py`
  runs the whole chain from an empty workspace.
- Unlink keeps every original and reports `originals_checked` and `originals_changed`, measured from content digests.

### Link files

`counter/core/handoff_file.py` carries an accepted link between two Counter workspaces or installs.
`GET /links/<id>/export` writes a `counter-handoff/1` file: the accepted fields, the sending and receiving tool, the
purchase title and a SHA-256 digest of the fields. It holds no ids, tokens or times, and the same link always gives
the same bytes. `POST /handoffs/import` checks the format, the receiving tool and the digest, and refuses a file with
a field that is not allowed for that pair. It stores the file as a read-only source record in a purchase record and
proposes the link again: nothing passes until the user accepts it there too. Tests: `tests/test_handoff_file.py`.

## Operations

- Switches: an absent row means on. Turning a `source:*` switch back on emits `source.restored`; Return By checks
  again the orders that waited for its store rules.
- Live look-ups are off unless the person running Counter sets them: `COUNTER_LIVE_RECALLS=1` (Recall Check's
  official sources), `COUNTER_LIVE_LINKS=1` (Scam Check's short links and registration dates),
  `COUNTER_LIVE_LABELS=1` (Photo Check's drug labels).
- Costs: every retry, storage, notification (per delivery attempt) and review unit is a row in `costs`;
  `ledger.cost_report`, `metrics_report` and `contribution_report` read only recorded rows.
- `python3 -m counter validate` checks every claim in `evidence/*/claims.json`, every evidence file's denominator
  (only `*-traces.json` files are exempt), the top-level `README.md` (required) and the claim markers
  `<!-- claim:<product>#<index> value:<v> -->` in `README.md` and `docs/<product>/*.md`: the marker must equal the
  evidence and its number must be typed on the same line.

## Storage and delivery

| What | How | Where |
|---|---|---|
| Database | SQLite in WAL mode, in SQL that PostgreSQL also accepts | `counter/core/db.py` |
| Private files | one folder per workspace, files 0600; deleting a file also deletes what was derived from it | `counter/core/blobs.py` |
| Background queue | an outbox table written in the same transaction as the change; `run_queue()` | `counter/core/outbox.py` |
| Reminders | shown in the app | `counter/core/reminders.py` |
| Payments | a sandbox ledger only | `counter/haggle/transactions.py`, `counter/core/ledger.py` |
| Policy records | the store's own words for each value, versioned by effective date | `counter/core/policy_schema.py`, `counter/shared/policies.py` |
| Reference lists | the only data files in the package | `docs/reference-data.md` |

### Schema version and migrations

The database carries its schema version in `PRAGMA user_version`. `counter/core/db.py` holds an ordered list of
migrations and applies the ones a database has not had yet, all in one transaction; opening a database that is
already at the latest version changes nothing.

| Version | What it does |
|---|---|
| 1 | the base schema; drops the account and household tables of earlier versions and the session tokens issued by sign-in |
| 2 | indexes: `events (state, next_at)`, `outbound (workspace_id, result_id)`, `reminders (state, remind_on)`, and `workspace_id` on `costs`, `metrics`, `handoffs`, `dossier_items`, `blobs` |
| 3 | token-usage columns on `outbound`: `input_tokens`, `cached_input_tokens`, `output_tokens` (empty for older rows) |

### How long each table keeps its rows

Three rules cover every table. Deleting a workspace (`POST /me/delete`) deletes all its rows in every table below.
Deleting one item deletes the rows made from it (`Lifecycle._delete_items`). The background worker purges
bookkeeping rows older than 30 days.

| Table | Kept until |
|---|---|
| `workspaces`, `sessions`, `outbound_settings`, `meter` | the workspace is deleted |
| `results`, `result_sources`, `evidence`, `search_index` | the result is deleted by its part's delete route, or the workspace is deleted |
| `records` | its part deletes it (a job, a rule set, a habit), or the workspace is deleted |
| `blobs` (and the files) | the file is deleted, which also deletes what was derived from it, or the workspace is deleted |
| `dossiers`, `dossier_items`, `handoffs` | the purchase record or its result is deleted, or the workspace is deleted |
| `reminders`, `todos` | the result is deleted (a reminder is revoked or dropped with it), or the workspace is deleted |
| `outbound` | its result is deleted, a yes is used up by sending, or the workspace is deleted; a refused request keeps no words |
| `costs`, `metrics`, `notices_sent` | the workspace is deleted; a metric that names a deleted result goes with it |
| `events` | a finished (`done`) event is purged after 30 days; a `dead` event stays until an operator retries it (`ops retry`); events that name a deleted result go with it; all of a workspace's events go with the workspace |
| `processed_events` | purged after 30 days once its event is finished or gone; the rows of a workspace's events go with the workspace |
| `idempotency` | purged after 30 days (a repeated request after that runs again); replies that name a deleted result go with it; all go with the workspace |
| `audit` | rows that name a workspace go with the workspace; rows with no workspace (an operator's switch, pause or resume) are kept as the operator's record |
| `switches`, `sources` | operator state, kept until an operator changes it |
| `deal_counters`, `deals`, `deal_messages`, `deal_checks` | a side that leaves or deletes its workspace erases what it put on the deal; a deal goes when both sides are gone (`counter/deal/`) |
| `slots_resources`, `slots_refs`, `slots_bookings`, `slots_busy`, `slots_waitlist` | the job is deleted (`POST /slots/jobs/delete`), or the workspace is deleted |

Every deletion a person asks for is also written to `tombstones.log`, so a restored backup does not bring the rows
back. The 30-day purge needs no tombstone: those rows hold no content of their own that a deletion promised to remove
and a restored copy is purged again on the next pass.

## The online version

`scripts/build_pages.py` copies `site/`, moves its addresses under one folder and adds `pages/`. There `browser.js`
sets the folder (`COUNTER_BASE`) and answers the pages' API calls (`COUNTER_FETCH`, used by `site/assets/app.js`,
`counter.js`, `live/live.js` and `under-the-hood/hood.js`) from `worker.js`, which runs this package under Pyodide and
calls `Platform.respond`, the same function the HTTP handler calls. The data folder is kept in the browser's IndexedDB:
a lock lets one tab at a time read it, answer and save it.

| What | Online |
|---|---|
| First page | plays `site/replay/purchase.json` and downloads none of the program; the first API call on any other page starts it |
| The program | one zip file: `counter/**/*.py`, the reference lists, `evidence/purchase/*.json` for `GET /evidence/purchase`, and the time zone database Slots needs. No test, evaluation or document |
| Downloads at build time | Pyodide from the npm registry and tzdata from PyPI, each pinned by version and digest and served from the site itself; a page loads nothing from another host |
| Reader | none: `GET /reader` answers off, the buyer asks in lines of item and quantity, and under the hood always shows 0 requests |
| Delete everything | empties the whole data folder; the live page's start over deletes its two workspaces only |
| Check | `scripts/check_online.py` walks every page in a headless browser at 1280x800 and 390x844 |

## HTTP routes

`counter/server.py` serves the routes of every part (listed in `docs/parts.md` and `docs/<tool>/README.md`) and the
shared routes below. Call each one under `/api/` (for example `GET /api/session`). Send
`Authorization: Bearer <token>` and, for a part's route, `X-Purpose: <purpose>` (or `purpose` in the body).

| Route | What it does |
|---|---|
| `POST /session/anonymous` | start an empty workspace; returns its token |
| `GET /session` | the workspace this token opens |
| `POST /route` | suggest a tool for `text` or `filename`, and a stored store's page when the text names one |
| `GET /results`, `GET /results/<id>` | own results, optionally `?product=`; one result |
| `POST /results/<id>/correct` | correct a result with `corrections` and a `reason` |
| `GET /todos` | own to-dos and reminders |
| `POST /search` | search this workspace for `text` |
| `POST /chat` | structured messages (`request`, `correct`, `todos`, `route`, `describe`) that reach the same calls |
| `GET /dossiers`, `POST /dossiers`, `GET /dossiers/<id>` | list, create (`title`) and open purchase records |
| `POST /dossiers/<id>/attach` | attach a saved `result_id` to a purchase record |
| `POST /links/propose` | propose passing fields from `result_id` to `to_product` |
| `POST /links/<id>/accept`, `/decline`, `/unlink` | decide on a link, or unlink it (the originals stay) |
| `GET /links/<id>/export` | an accepted link as a `counter-handoff/1` file |
| `POST /handoffs/import` | read a link `file` (optionally into `dossier_id`) and propose it for acceptance |
| `GET /outbound` | what this workspace sent off this computer, optionally for one `result_id` |
| `POST /outbound/ask-first` | switch ask-first on or off (`on`: true or false) |
| `POST /outbound/decide` | the yes or no (`yes`) to one waiting request (`outbound_id`) |
| `POST /agents/buyer/step`, `/approve`, `/send`, `/pick`, `/return` | the buyer's agent on one deal |
| `POST /agents/buyer/claims`, `/split`, `/statement`, `/remember`, `/recall`, `/photo` | the buyer's other tools, on request |
| `POST /agents/shop/step`, `/send`, `/invoice` | the shop's agent on one deal |
| `GET /status`, `GET /health` | versions, switches and sources; liveness |
| `GET /usage`, `GET /costs`, `GET /metrics` | quota and costs, cost report, metrics and contribution |
| `POST /me/delete` | delete this workspace; needs `confirm: "delete everything"` |
| `POST /support`, `GET /support` | keep a support request (`topic`, `message`) in this workspace; list them |

Errors are JSON with `error` and `message`: 400 bad input, 401 bad token, 403 not yours, 404 not found, 409 conflict,
429 too many new workspaces in a minute, 500 an unexpected error (a fixed sentence; the cause goes to stderr),
503 a paused part, 504 a reader that did not answer, 502 a reader reply that could not be used.

## Writing a part

Each part is `counter/<name>/` with:

- `service.py` exposing `PRODUCT = Product(name, title, rule_version, endpoints=[Endpoint(...)], ...)`. An `Endpoint`
  names its method, path, handler, purpose and required fields.
- `engine.py` with the rules as plain code, no storage. No data files ship beside the code except the reference
  lists in `docs/reference-data.md`.
- A handler is `fn(ctx: Context, payload: dict) -> Result | dict`. Return a `Result` for anything a user can act on.
- Raise `InputError` for bad input.
- Every `Evidence` quote must be an exact substring of its source text at `text_range` (`verify_quote`).
- Ask a reader only through `ctx.model`, which is absent when no reader is on. `ctx.model` writes every request to
  the outbound list and holds it back under ask-first. Set `keeps_sent_words=False` on the `Product` when the part
  must not store what is pasted into it.
- Use `ctx.cost(kind, units)` for storage, notification and review costs, and `ctx.metric(kind, value)` for
  completion, next use, payment, refund and saving.
- Read fields passed by a link with `ctx.handoff_fields(handoff_id)`; put `handoff_id` in the payload.
- Corrections go through `Toolkit.correct`; implement `on_superseded(ctx, conn, old_body, new_result)` to expire
  approvals. Implement `on_workspace_exit` and `on_items_delete` when the part keeps rows in tables of its own.
