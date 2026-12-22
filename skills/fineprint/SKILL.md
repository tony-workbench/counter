---
name: fineprint
description: Read a contract or terms document the person gives you, page by page, and flag eight kinds of clauses to check (automatic renewal, cancellation requirements, early termination fees, deposit deductions, unilateral price increases, data sharing or sale, arbitration or class-action waivers, liability waivers), each with the exact original words, its page, line and character range, what triggers it, what happens, and what to ask next. Use when someone asks what a contract, membership, lease, service plan or terms page commits them to, how to cancel, or what to ask before signing. It only flags; it never says a contract or clause is valid, invalid or enforceable, and signing or disputing is the person's decision.
---

# Fine Print

One thing goes in, from the person: **the text of their contract**. Rules read it; no model is involved. Every
clause comes back with the exact words, so every quote you relay is verbatim.

## Steps

1. Ask for the contract as text: paste it into a file. A form feed (`\f`) or a line `--- page break ---` starts a
   new page; without them, a page break is added about every 3,000 characters. Images and PDFs are not read: ask for the text.
2. Review it:

```bash
python3 skills/fineprint/scripts/fineprint.py review contract.txt --title "Gym membership"
python3 skills/fineprint/scripts/fineprint.py review - < contract.txt --renewal-date 2027-06-15
```

3. Read `status`:

| status | meaning |
|---|---|
| `partial` | at least one page was not read (missing or empty); `pages_not_read` lists them first |
| `to_verify` | more than one reading of a value, an addendum that replaces a section, conflicting clauses, or a missing attachment; both passages are shown |
| `to_confirm` | something must come from the person, such as the renewal date, before a reminder or a firm deadline |
| `to_check` | clauses were found and located; read each one |
| `no_flags` | none of the eight kinds was found in the pages read (this says nothing about pages not read) |

Each entry in `clauses` has `where` (page and section), `words` (the contract's own words), `says` and `to_confirm`.
A sentence that says a clause does not apply and then makes an exception ("We do not sell your personal
information, except to our advertising partners.") is marked `to verify`, never dropped. An amount written only in
words is shown with its reading and marked `to verify`.

## Other commands

```bash
python3 skills/fineprint/scripts/fineprint.py compare old.txt new.txt            # what changed, clause by clause
python3 skills/fineprint/scripts/fineprint.py questions RESULT_ID                 # questions to ask before signing (Markdown)
python3 skills/fineprint/scripts/fineprint.py remind RESULT_ID --date 2027-06-15  # notice date and an .ics file; add --confirm to schedule
python3 skills/fineprint/scripts/fineprint.py list                                # documents and their latest review
python3 skills/fineprint/scripts/fineprint.py delete DOCUMENT_REF                 # the text and everything made from it
python3 skills/fineprint/scripts/fineprint.py export > fineprint.json             # and: import fineprint.json
```

Exit code 0 means the call ran; read `status` for the outcome. 1 is an input problem, printed as `error: ...`.

## Rules for relaying

- Never say a contract or clause is valid, invalid, legal, illegal, enforceable or fair. Say what the clause says,
  where it is, and what to ask. Signing, cancelling and disputes are the person's decision; relay `disclaimer`.
- List unread pages first and ask the person to add their text.
- Quote `words` with the page and section; never paraphrase a quote.
- When `to_confirm` asks for a date, do not state a deadline or schedule a reminder until the person gives it.
- When a value has more than one reading, ask which one is meant; do not pick.
- When a clause cites an addendum, a definition or another passage, mention both places.
