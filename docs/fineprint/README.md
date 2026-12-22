# Fine Print

Fine Print reads the text of a contract or terms document that you paste, page by page, and flags eight
kinds of clauses to check. Each card shows the exact words with their page, section and character range,
what they mean in plain words, and what to ask next. It only flags: it never says a contract or a clause is
valid, invalid or enforceable, and signing, cancelling or disputing is your decision.

Clause types: automatic renewal; cancellation requirement; early termination fee; deposit deduction;
unilateral price increase; data sharing or sale; arbitration or class-action waiver; liability waiver.

The clauses are found by fixed rules (`counter/fineprint/rules.py`); there is no AI model, key, account
or network. Fine Print starts empty and reads only what you give it. The 20 real documents in the evaluation
are unmodified Common Paper templates (CC BY 4.0, see `eval/fineprint/real/LICENSE-SOURCES.md`).

## What you enter and what you get back

| You enter | You get back |
|---|---|
| the contract's text, pasted (a form feed or a line `--- page break ---` starts a new page) or from a `.txt` file | the page register (every page and whether it was read), a card per clause with its exact words and page, conflicts between passages, attachments the text names but you did not include, and the status |
| optionally, the pages to read (`3-7`) | cards from those pages only; the other pages are listed as not requested |
| a renewal or anniversary date, when the contract does not give one | the notice due date and a reminder a week earlier, as an `.ics` file; saved once you confirm the date |
| a corrected page text, or a page you left out | the contract read again; the old reading is marked out of date and the changes are listed |

Status: `to_confirm` (clauses found, something to confirm), `partial` (a page was not read, the text counts more
pages than were given, or it refers to a section that was not given), `to_verify` (among others, an attachment
is missing), `no_flags` (no clause of the eight kinds, and nothing the text points to is missing; not a statement
that the contract is safe).

## How a reading works

1. The text is stored as one document with a version (`store.register`). Each page is a text page or a
   missing page; the page register lists every page and whether it was read. Images and PDFs are refused with
   the message to paste the text. Unread pages, pages the text counts ("Page 1 of 3") but that were not
   given, and sections the text refers to but that were not given are listed first and the status becomes
   `partial`.
2. The rules scan every requested page (`engine.scan`) for each clause type's words. A negation or exception
   is read with its clause, even across a page break; amounts, periods and units are read from the original
   sentence, and two readings of the same number make the card `to_verify`.
3. Cross-checks: two passages that set the same thing differently are both shown; an addendum that overrides
   a clause is linked to it; an exhibit or schedule the text names but does not include is listed as missing.
4. Every quote is checked against the stored text before the result is built; a quote that is not there
   stops the result and pauses the tool (`core/controls.py`).
5. After a correction (a renewal date, an anchor date, a corrected page text) the old result is marked
   out of date, the rules run again and the changes are shown. A value you entered is shown as "entered by
   you" (evidence kind `user_input`).

## Interfaces

| Path | Purpose | What it does |
|---|---|---|
| `POST /clauses/review` | `review_clauses` | Read pasted `text`, `pages` (`[{page, kind: "text", text}]`), a text file (`file_base64`, `filename`) or a stored `document_ref`; optional `title`, `page_range`, `renewal_date`, `anchor_dates`, `page_text_corrections`, `version` |
| `POST /fineprint/documents` | `register_document` | Store a document, or a new version of one (`document_ref` plus the added pages), without reading it |
| `GET /fineprint/documents` | `list_documents` | Your documents with their latest reading (result id, status, number of clauses) |
| `POST /fineprint/document` | `read_document` | The stored text and page ranges (for the side-by-side reader) |
| `POST /fineprint/compare` | `compare_versions` | Compare two versions clause by clause (added, removed, changed, unchanged); each side is a stored `document_ref` or pasted text |
| `POST /fineprint/batch` | `batch_review` | Read up to 20 of your stored documents at once (`document_refs`) |
| `POST /fineprint/questions/export` | `export_questions` | Questions to ask before signing, as Markdown or JSON |
| `POST /fineprint/reminders` | `set_contract_reminder` | Needs your date; saved only with `confirm: true`; an `.ics` file is always offered |
| `POST /fineprint/purge` | `purge_document` | One action deletes the document, every version, page text, readings, reminders, to-dos, subscription links, notice-proof files and the purchase folder made for the link (`confirm: "purge"`). With `keep_linked: true` the links and notice proofs stay, are listed with the contract fields they hold, are counted in `remaining_traces`, and `complete` is false until a second purge of the same `document_ref` removes them. A subscription you entered is not taken from the contract and is kept (listed under `kept_not_from_contract`) |
| `GET /fineprint/data/export` | `export_documents` | Every document you entered, all versions and page texts, as one `fineprint/1` JSON document |
| `POST /fineprint/data/import` | `import_documents` | Load such a file (`data`) and read every document again; a document that cannot be read is named in `problems` and the rest still load |
| `POST /fineprint/subscriptions/import` | `import_subscription_record` | A subscription you enter (`service_name`, `billing_cycle`), with `consent: true` |
| `POST /fineprint/subscriptions/link` | `link_subscription` | Propose a link that carries only the document reference, version, notice method and notice days |
| `POST /fineprint/subscriptions/confirm` | `confirm_subscription_link` | You accept or decline; nothing is shared by default |
| `POST /fineprint/notice-proof` | `add_notice_proof` | Keep proof that notice was sent with a linked subscription |

Every channel (HTTP via `python3 -m counter serve`, the SDK, the Skill script) goes through
`Toolkit.call` and returns the shared Result envelope. Every call needs the workspace token; one workspace's
token cannot read, change or delete another's documents (`tests/test_workspaces.py`).

## Other entry points

- Web page: `/fineprint/` (paste box first; then the two-pane reader: tap a card to highlight its words; adding a
  missing page; corrections and the list of changes; questions download; reminder and `.ics`; version
  comparison; your contracts with open and delete; save or load a file).
- CLI: `python3 -m counter.fineprint {review,compare,questions,remind,list,delete,export,import} [--json] [--home DIR]`.
- Skill: `skills/fineprint/SKILL.md` with `skills/fineprint/scripts/fineprint.py`.

## Results

All numbers are produced by `eval/fineprint/run.py` and stored in `evidence/fineprint/`; the published
values are listed in `evidence/fineprint/claims.json` and the full tables in [test-report.md](test-report.md).
The made-up contracts of the development set: planted clauses found 80 of 80, false alarms on clean <!-- claim:fineprint#0 value:80 -->
documents 0 of 40, invented quotes shown 0, amounts and periods read correctly 38 of 38. These <!-- claim:fineprint#6 value:38 -->
contracts were written by the same builder as the rules, so they show the rules hold on that wording only.

Two sets were not used to write the rules, and they show that the development numbers do not carry over:

- **Held-out synthetic set** (`eval/fineprint/heldout/`, new wordings written after the rules were frozen):
  planted clauses found 17 of 51, false alarms on clean documents 0 of 24, amounts and periods read <!-- claim:fineprint#18 value:17 -->
  correctly 8 of 18, invented quotes shown 0. The recall and value targets are not met; the misses are <!-- claim:fineprint#21 value:8 -->
  listed in the test report and were not tuned away.
- **20 real agreements** (Common Paper, CC BY 4.0; 13 distinct documents, the rest are versions), labeled by
  one annotator in `eval/fineprint/real/labels.json`: labeled clause types found 43 of 49 (document and <!-- claim:fineprint#14 value:43 -->
  type), false alarms on types labeled absent 4 of 111, labeled notice periods read correctly 5 of 14. <!-- claim:fineprint#16 value:4 -->
  Four of the eight clause types do not occur in these agreements, so their recall cannot be judged there.

`check.sh` gates the development set, the injections, the long document and invented quotes everywhere; the
held-out and real-document recall and value targets are reported, never gated (`REPORTED_NOT_GATED` in
`run.py`), so a miss there stays published as a miss. Wall-clock times are printed by `run.py` and never
written to the published files, so two runs leave them byte-identical.

## How the real-document labels were made, and what a second annotator would add

The labels for the 20 real agreements are in `eval/fineprint/real/labels.json`, with the method recorded in the
file itself (`method`).

- **Who.** One annotator, who also worked on this tool. There was no second annotator, so agreement between
  annotators was not measured and no agreement figure is given anywhere.
- **When.** After the clause rules were frozen (`eval/fineprint/heldout/freeze.json` holds the digests of the
  rule files and of the labels file) and before any per-document output of the tool on these files was looked
  at. Only the total count of cards shown had been seen.
- **How.** Each of the 13 distinct documents was read section by section, helped by a keyword pass, against a
  written one-line guide per clause type that also says what does not count (for example, a confidentiality
  duty alone is not data sharing, and a warranty disclaimer alone is not a liability waiver). For each file and
  clause type the label says whether the type is present and gives the fragments of text that show it, with
  periods or amounts where the text states them.
- **Checks.** A script checked that every labeled fragment occurs in the plain text of its file; files that
  are versions of one template reuse that template's labels after the same check. `run.py` groups files whose
  text is at least 90% the same and reports the count of distinct documents. The digest of the labels file is
  written into `evidence/fineprint/real-v1.json`, so a later edit of the labels shows.

What this leaves open: a single annotator's reading of the guide is the only reading, so a label can be wrong
or debatable with nothing to catch it, and the annotator was not independent of the tool.

A second-annotator pass would be: a person who has not seen the first labels or the tool's output labels the
same 13 distinct documents from the same guide; the two sets are compared per document and clause type
(present or absent) and per labeled passage; agreement is reported per clause type, with the count of
disagreements; each disagreement is settled by discussion or a third reader and the guide is made clearer
where it caused one; the results are then scored again against the settled labels and published beside the
current ones, not in place of them. That pass has not been done.

## Run

```bash
PYTHONPATH=.:tests python3 -W ignore -m unittest discover -s tests -p 'test_fineprint_*.py'
python3 eval/fineprint/gen.py          # regenerate the synthetic set (seeded)
python3 eval/fineprint/run.py          # run every batch, write evidence and test-report.md
sh eval/fineprint/check.sh             # exits non-zero if a measurable target is not met
```

See also [data-dictionary.md](data-dictionary.md), [versions.md](versions.md), [failures.md](failures.md)
and [runbook.md](runbook.md).
