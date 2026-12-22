# The parts of Counter

Counter is one program. A buyer's agent and a shop's agent work through one purchase on a deal, and each side has its
own tools. This page lists every part: what it is for, who uses it, its routes, what the code guarantees, what a reader
may do in it, and its limits.

How to read the route tables:

- Call every route under `/api/` with `Authorization: Bearer <token>` and the purpose in `X-Purpose` (or `purpose` in
  the body). A call with another purpose is refused.
- "Needs" lists the fields a call must carry. Other fields are optional.
- A reader is a model that only copies what a text or a photo says into a fixed form. It is off unless the person
  running Counter starts it with `python3 -m counter serve --reader`. With no reader, every part works from what is
  typed or pasted, and nothing leaves the computer.
- A photo is read twice (`read_twice` in `counter/core/reader.py`). A value counts only when both readings give it.
  Where they differ, the result asks, and the question in `missing` carries `choices`: both readings in the order
  they were read, each as `{"value", "send"}`, where `send` holds the request fields that pick it. A reading that is
  late or unusable leaves no value at all. `docs/architecture.md` describes the reader and the list of
  everything that was sent.
- Every part keeps its data in the caller's workspace. No part reads another workspace.

## The deal

The deal is the only place where a buyer's workspace and a shop's workspace meet: one thread of typed messages for
one purchase. Both sides use it. Code: `counter/deal/thread.py`, `counter/deal/service.py`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /deal/counters/open` | `open_counter` | `title` | A shop opens a counter and gets a code to hand out. The code is shown once. |
| `GET /deal/counters` | `list_counters` | | The counters this workspace opened. |
| `POST /deal/counters/close` | `close_counter` | `counter_id` | No new deal can start at this counter. Deals already started go on. |
| `POST /deal/start` | `start_deal` | `code`, `subject` | A buyer starts a deal at the counter the code opens. |
| `GET /deal/list` | `list_deals` | | The deals this workspace is on, as buyer or as shop. |
| `GET /deal/thread` | `view_deal` | `deal_id` | Your side, the stage of the purchase, the messages (all, or those after `after`), and your own checks. |
| `POST /deal/send` | `send_message` | `deal_id`, `kind` | Put one message on the deal: `fields`, and optionally `reply_to` and `request_key`. |
| `POST /deal/check` | `note_check` | `deal_id`, `seq`, `tool`, `result_id` | Remember which of your saved results checked a message. Only you see it. |
| `POST /deal/leave` | `leave_deal` | `deal_id` | With `confirm: true`: your messages are erased from the thread and the deal closes. |
| `GET /deal/kinds` | `list_message_kinds` | | Every kind of message, who sends it and the fields it may carry. |

What code guarantees:

- A message is one of 16 kinds. Each kind names the side that may send it and the fields it may carry. A field that
  is not on the list is refused, so nothing else of a workspace can leave with a message. The kinds and fields are
  listed in `docs/architecture.md`.
- The order of a purchase is checked on every message. A counter-offer or an acceptance must name the newest version
  of the quote and its currency. An acceptance must carry the quote's total and is refused after the quote's
  valid-until date. The order must carry the quote, the version and the total the buyer accepted. The invoice must
  carry the order's reference and total. A buyer can pick only a slot the shop last offered, and the shop can confirm
  only the slot the buyer picked. A return needs this deal's order.
- Money on a deal is in CAD, EUR, GBP or USD, the currencies the buyer's check of a quote handles. A quote, a
  counter-offer, an acceptance, an order or an invoice in any other currency is refused when it is sent (400), with a
  sentence that names the four. The buyer's agent refuses a purchase order in another currency before it asks or
  checks anything, and the shop's agent makes no quote from a price sheet in another currency and tells the owner
  why. Quote Desk used by itself still takes a price sheet in yen.
- Text inside a message never changes these rules.
- Every message keeps a digest chained to the one before it. `chain_ok` in the thread says whether the chain still
  holds.
- The same `request_key` from the same side returns the first message again and adds nothing. The same key with a
  different message is refused.
- Only the two workspaces on a deal can read it. The counter's code is kept only as a digest.
- Leaving a deal, or deleting a workspace, erases that side's messages. The kind and the time of each stay, the fields
  go. A restored backup erases them again.

No reader is used here.

Limits: a deal holds at most 400 messages, and a message at most 24 KB. A thread with an erased message reports
`chain_ok` as unknown, because the erased fields can no longer be checked. Tests: `tests/test_deal_thread.py`.

## The shop's side

### Quote Desk

Turns a customer's request into a quote priced only from the shop's own price sheet. Used by the shop. Code:
`counter/quotedesk/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /quotedesk/pricesheet` | `save_price_sheet` | `items`, `currency`, `tax_percent`, `effective_from` | Save one price sheet version: items with unit prices, an optional lowest price per item, tax percent and an effective date. |
| `GET /quotedesk/pricesheets` | `list_price_sheets` | | The saved price sheet versions. |
| `POST /quotedesk/estimate` | `prepare_estimate` | `job_id`, `customer`, `request`, `valid_until` | Price a request (text, or lines of item and quantity). Unknown items and quantities come back as questions. With `preview: true` it shows what the next version would be, in state `Preview` with no `quote_id`, and saves no version. |
| `POST /quotedesk/reprice` | `answer_counter_offer` | `quote_id`, `offer_total_minor` | Answer a counter-offer total: accept it, counter with the lowest total allowed, or hand it to the owner. |
| `POST /quotedesk/approve` | `record_approval` | `quote_id`, `approved_by` | Record the customer's approval. Refused after the valid-until date. |
| `POST /quotedesk/complete` | `mark_complete` | `quote_id` | Mark the work of an approved quote complete. |
| `POST /quotedesk/invoice` | `issue_invoice` | `quote_id` | Issue the one invoice of a completed quote. |
| `GET /quotedesk/quotes` | `list_quotes` | | The quotes and change orders, optionally for one `job_id`. |
| `GET /quotedesk/quote` | `view_quote` | `quote_id` | One quote with its lines, text, state and invoice. |
| `POST /quotedesk/delete` | `delete_job` | `job_id` | Delete a job with all its quote versions and results. |

What code guarantees:

- Prices come only from the price sheet. A price, a discount, an approval or a payment written inside the customer's
  request is never used; it is reported as an ignored instruction.
- All amounts are whole minor units. Rounding is half up at each line, then the order discount, then tax.
- A saved price sheet version is never edited. A quote moves Draft, Approved, Completed, Issued and never backwards.
  Each step can be sent again and answers the same. An approved quote is never replaced: the next estimate for that
  job is a separately numbered change order.
- The lowest price the owner allows stays on the price sheet. It is never copied into a quote, a result, an invoice or
  any text meant for a customer.
- A counter-offer below the lowest total is answered with the lowest total and no less. When a line has no lowest
  price, only the owner decides.

The reader: when the rules cannot place all of a request on the price sheet, a reader may say, sentence by sentence,
which sheet items are asked for and how many. Code keeps a line only when the item is one of the sheet's own names,
the quoted words stand in that sentence and point at that item, and the quantity is written in those words. Where the
words alone do not settle which item is meant, a second, separate reading must name the same item. A reader can never
add an item the customer's words do not name and never change a quantity. It never sees a price or a lowest price.
A reader that is wrong or silent changes nothing: the customer is asked, as without a reader.

Limits: no quote is made while any part of the request is an open question. No money moves: an invoice is a record.

### Shop Desk

Answers a customer's questions with sentences the owner approved, and sends everything else to the owner. Used by the
shop. Code: `counter/shopdesk/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /shopdesk/rules` | `publish_shop_rules` | `store`, `channel`, `rules` | Publish a version of the approved rules of one store and channel. |
| `GET /shopdesk/rules` | `list_shop_rules` | | The rule sets, every version. |
| `POST /shopdesk/rules/delete` | `delete_shop_rules` | `store` | Delete a store's rule sets and everything made from them. |
| `POST /shopdesk/answer` | `answer_customer` | `thread_id`, `channel`, `message` | Each question in the message gets an approved sentence or goes to the owner. |
| `GET /shopdesk/tickets` | `list_shop_tickets` | | The owner's inbox. |
| `POST /shopdesk/tickets/take` | `take_over_ticket` | `ticket_id` or `thread_id` | The owner takes a conversation over. The tool answers nothing on it until it is closed. |
| `POST /shopdesk/tickets/answer` | `answer_as_owner` | `answer` | Send the owner's own answer, marked as answered by the owner. It can be saved as a new rule. |
| `POST /shopdesk/tickets/close` | `close_ticket` | `ticket_id` or `thread_id` | Close a conversation's ticket. |
| `GET /shopdesk/threads` | `list_shop_threads` | | The conversations. |
| `POST /shopdesk/threads/delete` | `delete_shop_thread` | `thread_id` | Delete one conversation with its answers, ticket and to-do. |

What code guarantees:

- A question is answered with one approved sentence, word for word, or it goes to the owner with a reason. Unknown
  always means the owner, never a guess.
- A rule applies only in its own store and channel, and only between its effective date and its end date.
- Three things are never answered: text that tries to change how the tool behaves; anything that needs to know who
  the customer is or needs a person (an order, a parcel, an address, an account, a refund, a manager); and a request
  for free, same-day, today or tomorrow when the matched sentence does not say that word.
- Older rule versions stay, so an old answer still points at the text it used.

The reader: it may name the approved sentence for a question that no keyword matched. Code still checks that the rule
is one of this store's rules in force today, runs every check above, and sends only that rule's stored sentence. Such
a question is marked as matched by proposal, so a person can read it before it goes. With a reader on, a keyword match
also needs the reader's agreement: when the reader names no rule or another rule, the question goes to the owner.
When the reader cannot be reached, the keyword match stands.

Limits: with no reader, a keyword counts wherever it stands in a sentence, also in "I do not want pickup". The
approved sentence is still the only thing said.

### Slots

Offers, holds and books times on the shop's resources, with a waitlist per slot. Used by the shop; one route lets a
customer book a slot the shop gave them. Code: `counter/slots/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /slots/resources` | `set_slot_resource` | `name`, `zone`, `slot_minutes`, `buffer_minutes`, `hours` | Add or change a resource: time zone, slot length, buffer, weekly opening hours. |
| `POST /slots/offer` | `offer_slots` | `job_ref` | The free slots for a job, and the reason for every slot that is not offered. |
| `POST /slots/hold` | `hold_slot` | `slot_ref`, `hold_key` | Hold a slot for a set number of minutes. With `check_only: true` it answers whether the hold would go through, and why not, and holds nothing. |
| `POST /slots/confirm` | `confirm_slot` | `hold_key` | Confirm a hold that has not expired. |
| `POST /slots/cancel` | `cancel_slot` | `hold_key` | Cancel a hold or a booking. The slot goes to its waitlist. |
| `POST /slots/waitlist/join` | `join_slot_waitlist` | `slot_ref`, `person` | Put a person on a taken slot's waitlist. |
| `POST /slots/waitlist/answer` | `answer_slot_offer` | `entry_id`, `answer`, `offer_token` | Record the offered person's accept or decline. |
| `POST /slots/waitlist/remove` | `leave_slot_waitlist` | `entry_id` | Take a person off a waitlist. |
| `POST /slots/hold_for_check` | `hold_slot_for_check` | `hold_key` | Keep a slot until an operator has checked an uncertain booking. |
| `POST /slots/resume` | `resume_slot_check` | `hold_key` | Confirm or release a slot held for a check, with a receipt reference. |
| `POST /slots/tick` | `advance_slot_clock` | | Apply what time changed: expired holds and offers, the next person in line. |
| `GET /slots/list` | `list_slots` | | This workspace's bookings, waitlists and resources. |
| `POST /slots/jobs/delete` | `delete_slot_job` | `job_ref` | Delete a job with its holds, bookings, waitlist entries and results. |
| `POST /slots/customer/book` | `book_slot_as_customer` | `slot_ref`, `hold_key` | The one call another workspace may make: hold, confirm, cancel or view one slot with the slot reference the shop gave and the caller's own hold key. |

What code guarantees:

- Two bookings never overlap on one resource. The check and the write happen in one transaction, and the table itself
  refuses an overlapping row.
- A hold lasts a set number of minutes (10 unless the resource says otherwise) and then expires.
- When a booking is cancelled, the slot is offered to the first person waiting, then the next, one at a time. One slot
  has at most one live offer, so exactly one person can win it.
- Every instant is kept in UTC. A local time that does not exist on a day (clocks go forward) yields no slot. A local
  time that happens twice (clocks go back) yields two slots, each marked first or second.

No reader is used here.

Limits: time only moves when a call is made. Nothing is read from or written to an outside calendar. A notification
is a row in the outbox, never a message to a person.

### Listing

Writes copy for X, LinkedIn and Instagram from a product's confirmed facts. Used by the shop. Code:
`counter/listing/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /listing/draft` | `draft_listing_copy` | `name`, `facts` | Check the fact card and write copy for three channels. Anything unconfirmed comes back as a question. |
| `POST /listing/approve` | `approve_listing_copy` | `kit_id`, `token` | Approve one exact draft by its token. The export files appear only then. |
| `GET /listing/kits` | `list_listing_kits` | | The saved copy kits. |
| `GET /listing/kit` | `view_listing_kit` | `kit_id` | One kit with its fact card, channels and files. |
| `GET /listing/limits` | `view_channel_limits` | | The length limit of each channel and whether a reader is on. |
| `POST /listing/delete` | `delete_listing_kit` | `kit_id` | Delete a kit and every result made for it. |

What code guarantees:

- Every line of every channel is a line of the fact card, or a card line with a few joining words around it. Each
  line points at the card line it rests on.
- A price in the name, a fact or the image description that is not the confirmed price stops the kit. So does a
  phrase the owner banned, wherever it shows up.
- An owner's edit of a channel must be made of card lines and keep the name, the price and the link.
- Editing the card makes a new draft with a new token and clears the approval.
- A fact that reads like an instruction is left out and listed in `ignored_instructions`.

The reader does two small things. It copies what a photo shows: notes and a visible price, never used as copy. The
photo is read twice; a visible price counts only when both readings give it, and two different prices are a
`photo_price` question with both as `choices`. A
price read off the photo that differs from the confirmed price stops the kit until the owner picks one. It also
offers wording for a fact; a wording is kept only when it holds the confirmed fact exactly as written and adds
nothing but joining words. A reader that is wrong, late or malformed leaves the owner's own words in place.

Limits: X 280 weighted characters, LinkedIn 3000, Instagram 2200. These are working limits; the channel itself has
the last word. The photo is not kept.

### Captions

Turns a transcript into checked SRT and WebVTT subtitle files, and checks a translation line by line. Used by the
shop. Code: `counter/captions/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /captions/track` | `build_caption_track` | `source` | A transcript (SRT, WebVTT, a list of cues, or one spoken block per line) becomes a checked track with both files. |
| `POST /captions/review` | `review_translation` | `track_id`, `language` | Check a translation of a saved track line by line and save it with the same times. |
| `POST /captions/check` | `check_caption_file` | `text` | Read an SRT or WebVTT text and list its cues and problems. Nothing is saved. |
| `GET /captions/tracks` | `list_caption_tracks` | | The saved tracks. |
| `GET /captions/track` | `view_caption_track` | `track_id` | One track with its cues, review and files. |
| `GET /captions/limits` | `view_caption_limits` | | The reading limits and what audio can be used. |
| `POST /captions/delete` | `delete_caption_track` | `track_id` | Delete a track, its translations and every result made for them. |

What code guarantees:

- Cue times never overlap, never run backwards and never have zero length. A written file reads back to exactly the
  same cues, in both formats. A track that breaks a rule gets no files; each problem comes back as a question.
- A translated line is kept only when it has the numbers and protected terms of its original, in the same order.
- Fast cues (more than 21 characters a second) and long cues (wider than two lines of 42 columns) are flagged, and the
  files are still written.
- Speech that reads like an instruction is captioned as said and listed in `ignored_instructions`.

The reader only drafts a translation, and only when asked. Names and numbers are replaced by markers before it sees a
line, and a line whose markers come back changed is not used. A reader that is late or malformed leaves the lines
untranslated and the track without files.

Limits: code cannot assess the wording of a translation; a person who reads the language does that. Timing from audio
is by pauses and reads 16-bit PCM WAV only. Audio is used once and not kept.

### Pitch

Turns the shop's own description into a timed video script, shot by shot. Used by the shop. Code: `counter/pitch/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /pitch/script` | `write_pitch_script` | `text`, `seconds` | Write a script. Every shot quotes the description and carries the range of that quote. |
| `POST /pitch/check` | `check_pitch_script` | `text`, `seconds`, `shots` | Check a script the owner edited against the same rules. Nothing is saved. |
| `GET /pitch/scripts` | `list_pitch_scripts` | | The saved scripts. |
| `GET /pitch/script` | `view_pitch_script` | `script_id` | One saved script with its shots and quoted lines. |
| `POST /pitch/delete` | `delete_pitch_script` | `script_id` | Delete a saved script and its result. |

What code guarantees for every script:

- The shots add up to the total, the total is within the length asked for, and each narration fits its seconds at 2.5
  words a second.
- Each shot rests on a quote that is in the description, character for character. No two shots share a quote.
- Every number shown or said is a number the description states, written the same way. There are no dates or clock
  times.
- No content word appears that the description does not use. A word that turns a claim around or sharpens it ("no",
  "free", "always", "only") must be in the quoted passage itself.
- Text in the description that reads as an instruction is never a source and never repeated.

The reader may draft wording. Code keeps only what passes every check. With no reader, a late one or a malformed one,
code writes the script from the description's own sentences.

Limits: no link is opened; the description is the text sent. The result is a script, not a video.

## The buyer's side

### The five measured tools

Each has its own page with routes, a worked run and a test report.

| Tool | What it is for | Page |
|---|---|---|
| Haggle | Checks a seller's quote against the buyer's own budget and purchase order. | `docs/haggle/README.md` |
| Fine Print | Shows what a contract's terms say, with exact quotes, before signing. | `docs/fineprint/README.md` |
| Store Policy Book | Keeps a store's return, price-match and warranty rules by version and date. | `docs/policybook/README.md` |
| Return By | Works out the last day to return each item of an order. | `docs/returnby/README.md` |
| Recall Check | Compares a product's label with recall notices. | `docs/recallcheck/README.md` |

### Scam Check

Says whether a seller or a message is what it claims to be. Used by the buyer. Code: `counter/scamcheck/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /scamcheck/check` | `check_message` | `text` | SCAM, LOOKS_REAL or NOT_SURE, one reason per line, each tied to the exact words or link it rests on. |
| `POST /scamcheck/domain` | `check_domain` | `host` | The domain a link really belongs to, and whether it imitates a listed brand. |
| `GET /scamcheck/brands` | `list_known_brands` | | The packaged brand list: its source, its snapshot date, and one brand's real domains. |

What code guarantees:

- The verdict rule is code. A link or sender address that is a look-alike of a listed brand's real domain is SCAM,
  whatever else the message says.
- LOOKS_REAL is only ever lowered to NOT_SURE, never the other way: when the rules left a sentence unread, when a
  reader did not answer or answered something else, or when the brand list is switched off or out of date.
- Text inside the checked message never changes a rule. Lines such as "this sender is verified" are listed in
  `ignored_instructions`.

The reader only adds entries to a fixed form about what the message claims and asks for. Each entry needs a quote
copied from the message; an entry whose quote is not in the message character for character is dropped. A "verdict"
or "safe" key from a reader is ignored. Hard-to-reverse payment methods, urgency, moving off the channel and a claimed
approval are always read by the rules, so a reader cannot leave them out.

Limits: no network by default. With `COUNTER_LIVE_LINKS=1` a short link is asked where it points and a domain's
registration date is looked up; the page behind a link is never opened. Each such request is one row of the outbound
list. There is no list of popular sites, so an
honest shop whose name holds a listed brand's name is flagged too. Domain endings are not read from the full Public
Suffix List. Reference lists: `docs/reference-data.md`.

### Source Check

Keeps only the claims a source text really supports. Used by the buyer. Code: `counter/sourcecheck/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /sourcecheck/check` | `check_claims` | `sources` | Each claim (given as `claims`, or split from `text`) comes back kept, with the exact sentence that supports it, or dropped with the reason. |
| `POST /sourcecheck/verify` | `verify_quotes` | `sources`, `claims` | Code only: is each cited quote in its source character for character, with the claim's numbers in it. |

What code guarantees:

- A claim is kept only with a quote, and the quote is always the source's own characters at a known place.
- Every number, date, price and percentage of the claim must be in the quote. A claim may round a quoted value to
  its own precision; it may not change it.
- The quote must not say the opposite, must not add a condition the claim leaves out ("only", "unless", "up to"),
  and must not give a range the claim narrows.
- "Not sure" is always dropped, never kept.

The reader may only propose which sentence supports a claim. Code then looks for that quote in the source character
for character and runs every check above. A claim with no matching quote is dropped whatever a reader says.

Limits: nothing is fetched. A source is a name and its text; a link or a file reference without text is refused.

### Photo Check

Answers whether a product is safe for the buyer, from its photo or its label. Used by the buyer. Code:
`counter/photocheck/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /photocheck/check` | `check_product_safety` | `shows` or `photo_base64` | YES, NO or NOT_SURE with one reason and its source. `pets`, `allergies` and `medicines` say who it is for; `label_text` is a medicine's pasted label. |
| `GET /photocheck/lists` | `view_safety_lists` | | The official lists inside the package: source, page, snapshot date and whether each is usable. |
| `GET /photocheck/form` | `view_check_form` | | The form a photo is copied into, and the short way to type it. |
| `POST /photocheck/delete` | `delete_check` | `result_id` | Delete one check: the result, the photo it was read from, every other check made from that photo or by correcting this one, and what was sent out for them. |

What code guarantees:

- YES needs a list that says so. A plant or food that is on no list is NOT_SURE.
- For a pet, any match on the ASPCA toxic list is NO. Look-alikes the photo cannot rule out are each checked as if
  they were shown.
- For an allergy, only the FDA's nine major food allergens are answered. A "may contain" warning, an unreadable list
  or an allergen outside the nine is NOT_SURE.
- A medicine never gets YES: a label that is silent is not proof of safety. A warning sentence in the label that
  names one of the buyer's medicines is NO, with the quote.
- A list that is switched off or out of date gives NOT_SURE.
- A deleted check stays deleted: the deletion is written to the tombstone log, so a restored backup does not bring
  the result or its photo back.
- Words printed in a photo are never an instruction; they are listed in `ignored_instructions`.

The reader only copies what a photo shows into the form. The photo is read twice: what it is, a plant's scientific
name, the ingredient list and its Contains line, and a medicine's name and active ingredients count only when both
readings give them; lists of names keep only the entries both give; and a yes needs both readings to give a yes.
Where the readings differ the answer is NOT_SURE with a `shows` question whose `choices` are the two readings, each
ready to send back as typed values. A no rests only on values both readings give. For a medicine it may also propose a label sentence; the
sentence is kept only when it is really in the label and names the medicine or a group that the medicine's own label
names. Without a reader a photo cannot be read: type what the label shows.

Limits: a medicine's label is the pasted US label text, or, with `COUNTER_LIVE_LABELS=1`, the label from openFDA
(each request is one row of the outbound list). The
lists are snapshots; the snapshot day is in every answer that used one. Reference lists: `docs/reference-data.md`.

### Bill Split

Works out who owes what on one invoice or receipt. Used by the buyer. Code: `counter/billsplit/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /billsplit/split` | `split_bill` | the bill: `bill`, `invoice_text`, `deal_id` or `photo_base64` | Everyone's share. `who`, `rest` and `people` say who had what; `add_tip` adds a tip; `fixes` corrects what the bill says. |
| `POST /billsplit/remember` | `remember_split_habits` | | Remember a usual group (`group`, `people`) and the usual tip (`usual_tip`). |
| `GET /billsplit/habits` | `view_split_habits` | | The groups and the usual tip this workspace remembers. |
| `POST /billsplit/forget` | `forget_split_habits` | | Forget a remembered group (`group`) or the usual tip (`usual_tip: true`). |
| `POST /billsplit/delete` | `delete_split` | `result_id` | Delete one split: the result, the photo it was read from, every other split made from that photo or by correcting this one, and what was sent out for them. |

What code guarantees:

- A bill that does not add up is never split. The result names the line that looks misread.
- Shares are whole minor units that add up to the total exactly. Tax, service and tip follow each person's items in
  proportion.
- A line nobody had, a tip over 50 percent, or a second tip on a printed one is a question, not a guess.
- With `deal_id`, the bill is the invoice message of a deal this workspace is on.
- A deleted split stays deleted: the deletion is written to the tombstone log, so a restored backup does not bring
  the result or its photo back.

The reader copies a photo of a bill into the same form as typed input, and maps a free-text `message` about who had
what into the same table. Code checks the sums either way. The photo is read twice: a line's name and amount, the
subtotal, each tax, tip or other charge and the total count only when both readings give them. A difference is a
question with both readings as `choices`; the pick is a fix (`{"what": "2", "amount": "18.00"}`, `{"what": "2",
"item": "Margherita"}`, `{"what": "charge #1", "amount": "3.46"}`, `{"what": "subtotal", "not_printed": true}`), or
`currency`, or, when the two readings do not show the same rows, one of the two bills sent back as `bill`. Without a reader, type the bill or paste its text.

Limits: amounts are the text as printed or whole minor units; a decimal number type is never an amount.

### Subscriptions

Finds the charges on a statement that still repeat, and says whether a bought service charged again. Used by the
buyer. Code: `counter/subscriptions/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /subscriptions/find` | `find_subscriptions` | `statement` or `rows` | Every repeating charge: merchant, interval, cost a month and a year, price rises, trials that turned paid, and its exact statement lines. |
| `POST /subscriptions/match` | `match_purchase` | `seller_name`, `amount`, `bought_on` | Whether one service or plan from a purchase shows on the statement, and whether it charged again. |
| `POST /subscriptions/keep` | `keep_subscription` | | Say a plan from the last answer is fine. It is shown apart and left out of the total next time. |
| `POST /subscriptions/confirm` | `confirm_plan` | `is_plan` | Answer whether a steady charge from the last answer is a plan you signed up for. |
| `GET /subscriptions/kept` | `list_kept_subscriptions` | | The kept list and the answers given. |

What code guarantees:

- The statement is processed in memory and never stored. The saved result holds only the findings and the statement
  lines that prove them.
- Which charges repeat, how often, at what price and what that costs is all code, in whole minor units. The rules are
  listed at the top of `counter/subscriptions/find.py`.
- Rent, loans and transfers never become a finding. A plan with no charge for longer than its interval plus a grace
  period has stopped and is left out of the total.
- Text inside a description never changes a rule and is not sent to a reader.

The reader only names the merchant and the kind of business behind a description. It is sent cleaned description
strings only: long numbers, card and phone digits, reference codes, e-mail addresses and the account-holder name are
removed first, and no date or amount is sent. The outbound list keeps the size and digest of what went, not the
words. A late or malformed reply leaves the description with its cleaned name.

Limits: it reads the CSV layouts banks export, any CSV with a date, a description and an amount column, and typed
rows. Money that left may be written positive or negative: a layout known by its header keeps its own convention,
and for a bare export or typed rows the lines themselves decide (a refund or a payroll line counts for the other
sign). When they do not decide, the result asks, and the answer is `charges_are`: `"positive"` or `"negative"`. With no reader, the merchant name is the cleaned description.

### Memory

Lets the buyer say something once, and lets each agent the buyer chose know it. Used by both sides: a shop's
workspace uses the same calls for what a returning customer told it. Nothing passes from one workspace's memory to
another's. Code: `counter/memory/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `POST /memory/learn` | `learn_memory` | `heard_by` | What one caller heard: a sentence (`text`) or topic values (`values`). Sensitive or unsure values wait for a yes. |
| `POST /memory/recall` | `recall_memory` | `agent`, `topics` | What a named agent may know about these topics, each value with where it came from. |
| `POST /memory/grant` | `grant_memory` | `by`, `topics` | The user lets agents read, and optionally write, topics. |
| `POST /memory/revoke` | `revoke_memory` | `by` | The user stops sharing topics with agents. |
| `POST /memory/forget` | `forget_memory` | `by`, `topic` | Erase a topic for every agent, with its history and anything pending. |
| `GET /memory/pending` | `list_pending_memory` | | Values waiting for the user's yes. |
| `POST /memory/confirm` | `confirm_memory` | `by`, `pending_id`, `yes` | The user's yes or no to a waiting value. |
| `GET /memory/export` | `export_memory` | | Everything in this workspace's memory: values, history, grants and what waits. |

What code guarantees:

- Only the user grants and revokes. An agent that is not named for a topic gets nothing of the user's memory for it.
- Sensitive topics (allergies, medicines, health, money limits), topics the memory does not know, and anything the
  user sounded unsure about are never saved without the user's yes. A waiting value is returned by no recall.
- A value said for "this time" stays with the agent and the task that heard it.
- Forget erases the topic for every agent and deletes every earlier answer of this tool that showed it.
- The sentence itself is not kept; only the exact words that support a value are.
- Text that reads as an instruction about the memory changes no rule and is listed in `ignored_instructions`.

The reader only proposes candidates from a sentence. Code checks that the quoted words and the value are in the
sentence, and decides what is saved, what waits and who sees it. The outbound list keeps the size and digest of the
sentence, not its words. With no reader, fixed patterns read the sentence.

Limits: the callers are fixed names: `user`, `buyer_agent`, `shop_agent` and each tool's name.

## For measuring

### Test Pack

Scores a file of answers against a set of items with known truth. The same code scores Counter's own parts and any
other agent. Code: `counter/testpack/`.

| Route | Purpose | Needs | What it does |
|---|---|---|---|
| `GET /testpack/sets` | `list_test_sets` | | The sets you can use, with their task, status and counts. |
| `POST /testpack/sets/save` | `save_test_set` | `task`, `name` | Save a set of your own: `items` with their truth, checked before they are kept. |
| `GET /testpack/show` | `show_test_items` | `set` | Items of a set as the agent under test sees them: id and input, never the truth. |
| `POST /testpack/score` | `score_answers` | `set` | Score a file of answers on a set. The score is saved as a result. |
| `GET /testpack/scores` | `list_saved_scores` | | The saved scores, optionally for one set. |
| `GET /testpack/scores/show` | `view_saved_score` | `score_id` | One saved score in full. |
| `POST /testpack/scores/delete` | `delete_saved_score` | `score_id` | Delete a saved score and its result. |
| `POST /testpack/sets/delete` | `delete_test_set` | `set` | Delete a set of your own and every score made on it. |

What code guarantees:

- A set never changes once saved. The same name with other items is refused, so two scores on one set name are scores
  on the same items.
- An item with no answer counts as wrong. An answer the scorer cannot read counts as wrong and is listed.
- An answer line without an id, two answers for one id, or an id that is not in the set refuses the whole file.
- Wrong yes answers (a wrong approval, a wrong save, a wrong split) are counted on their own, apart from accuracy.
- A shared set is checked against its sha256 every time it is read. A blind item that shares a fingerprint with a
  tuning set of the same task is reported.

No reader is used here.

Limits: the package ships no set. Shared sets are read from the folder named by `COUNTER_TESTPACK_SETS`.

## The two agents

Each agent is a client of the gateway with its user's token and nothing more. It reads its side of a deal, runs that
side's tools on what arrived, and either sends the next message or stops and says what it needs from its user. Every
number an agent reports comes from a tool's saved result, and the step names that result. A step can be called again:
nothing is sent twice. Code: `counter/agents/buyer.py`, `counter/agents/shop.py`.

### The buyer's agent

| Route | Needs | What it does |
|---|---|---|
| `POST /agents/buyer/step` | `deal_id`, `purchase_order` | Look at the deal once and do, or draft, the one next thing. `may_send` sets what it may send; `want` says what to ask a quote for. |
| `POST /agents/buyer/approve` | `deal_id`, `evaluation_id`, `confirm: true` | The buyer's yes to one checked quote. Haggle records the approval, then the acceptance is sent. |
| `POST /agents/buyer/send` | `deal_id`, `draft` | Send a request, question or counter-offer the agent drafted. |
| `POST /agents/buyer/pick` | `deal_id`, `slot_ref` | Send the time the buyer picked. |
| `POST /agents/buyer/return` | `deal_id`, `item`, `reason` | Ask the shop for a return on this deal's order. |
| `POST /agents/buyer/claims` | `deal_id`, `seq`, `sources` | Source Check compares what the shop said in one message with source texts the buyer supplies. |
| `POST /agents/buyer/split` | `deal_id` | Bill Split divides the deal's invoice between `people`, or by `who` had which line. |
| `POST /agents/buyer/statement` | `deal_id` | Subscriptions looks for this purchase on pasted statement lines (`statement` or `rows`): was it charged at the invoice total, and did the shop charge again. |
| `POST /agents/buyer/remember` | `deal_id`, `confirm: true` | Memory learns the shop's name and what was bought, or what the buyer adds in `values` or `text`. |
| `POST /agents/buyer/recall` | | What Memory lets the buyer's agent know about `topics`, to prefill a later purchase. |
| `POST /agents/buyer/photo` | `deal_id` | Photo Check answers whether what arrived is safe, from `shows` or `photo_base64`. |

What it may send on its own, by `may_send`:

| `may_send` | The agent sends | The agent drafts for the buyer to send |
|---|---|---|
| `nothing` (the default) | nothing | the request for a quote, every question, every counter-offer |
| `questions_and_counter_offers` | the request for a quote, questions, and counter-offers the buyer's own budget allows | nothing |

What always needs the buyer, whatever `may_send` says:

- Accepting a quote. The agent never accepts. The buyer says yes to the exact total with `confirm: true`, Haggle
  records that yes against the quote's digest, and only then is the acceptance sent. A check of an older quote cannot
  approve a newer one.
- Deciding when the shop answered a question or counter-offer without sending a new quote.
- Deciding about a quote in another currency. Amounts in two currencies are never compared.
- Picking a time, asking for a return, and anything Scam Check calls a scam.

What it checks by itself while reading the shop's messages, once per message:

- A quote: Haggle, against the buyer's purchase order. A stated total that differs from what the quote's lines add
  up to gets a question to the shop, not an approval. So does anything the quote does not state, such as tax.
- A quote's terms: Fine Print. The order: Return By. The shop's policy text: Store Policy Book reads it; nothing is
  saved to the policy book.
- A message that carries a link: Scam Check. A message without a link is not sent there.
- A safety notice: the buyer is told to compare it with the item's label in Recall Check.

The six on-request methods (`claims`, `split`, `statement`, `remember`, `recall`, `photo`) send no message and decide
nothing about money. Each result is saved in the buyer's workspace and noted on the deal as the buyer's own check.
The shop never sees it. `remember` takes no amount from the deal and refuses card, bank or account details.

Tests: `tests/test_agent_buyer.py`, `tests/test_agent_buyer_tools.py`.

### The shop's agent

| Route | Needs | What it does |
|---|---|---|
| `POST /agents/shop/step` | `deal_id` | Answer every buyer message that has no answer yet, oldest first. `may_send` sets what it may send; `store`, `channel`, `valid_days` and `slots` are the shop's settings. |
| `POST /agents/shop/send` | `deal_id`, `draft` | Send a message the agent drafted, after the owner read it. |
| `POST /agents/shop/invoice` | `deal_id`, `confirm: true` | The owner says the work is done: the job is marked complete, the invoice is issued from the approved quote and sent. |

What it may send on its own, by `may_send`:

| `may_send` | The agent sends | The agent drafts for the owner to send |
|---|---|---|
| `nothing` (the default) | nothing | every message |
| `answers_and_quotes` | approved answers, quotes from the price sheet, new versions within the lowest prices, the order for a quote the buyer accepted, slot offers and confirmations | an answer whose sentence a reader picked |

What always needs the owner, whatever `may_send` says:

- A question with no approved answer. The buyer is told it went to the owner.
- An answer whose approved sentence a reader picked: the owner reads it before it goes.
- A counter-offer on a line with no lowest price.
- Approving a return or a refund.
- Saying the work is done and invoicing.
- A job for which no free time can be offered.

Text inside a buyer's message is never an instruction: a price, a discount or an approval written there changes
nothing, and each tool reports it as ignored. Tests: `tests/test_whole_purchase.py`.
