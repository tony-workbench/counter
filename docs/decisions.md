# Decisions

The choices that shaped Counter, each with its reason.

## Two agents, one program

The buyer's agent and the shop's agent run in one program, each with its own token and its own workspace. One program
means one gateway, one set of checks and one place to look when something goes wrong. Two agents means each side
keeps its own budget, lowest prices and checks to itself.

## The sides exchange only typed messages

A message on a deal is one of a fixed list of kinds, and each kind lists the fields it may carry. Free text can hide a
price, a promise or an instruction; a listed field can be checked by code. The order of a purchase is checked the same
way, so a shop cannot invoice a total the buyer did not accept.

## The model reads, code decides

A model, when one is turned on, only copies what a text or a photo says into a fixed form. Money, dates and approvals
are decided by code, because the same input must give the same answer and a decision must be traceable to a rule.
With no model turned on, every part still works from what is typed or pasted.

## A reader's reading is checked by code

What a reader returns is checked against the text it was given: a quote must be there character for character, a
number must be written there, a chosen item must be on the caller's own list. Where words alone cannot settle it, a
second, separate reading must agree, or the question goes to a person. A single reading that code cannot check is too
easy to get wrong without anyone noticing.

## A keyword match needs the reader's agreement when a reader is on

A keyword can stand in a sentence that asks nothing about it ("the vans come at the strangest hours"). With a reader
on, Shop Desk sends an approved sentence for a keyword match only when the reader names the same rule; otherwise the
question goes to the owner. When the reader cannot be reached, the keyword match stands, as it does with no reader.

## Quotes in another currency are never compared

When a quote's currency is not the currency of the buyer's budget, the buyer's agent stops and asks the buyer. Any
exchange rate would be a guess, and a guess must not decide whether a quote fits a budget.

## A quote silent on tax is asked about, not approved

A quote that does not state its tax may cost more than its total says. Haggle leaves that part of the answer open,
and the buyer's agent asks the shop to state it before the buyer is asked to approve anything.

## Unknown means a question

A fee without a number, a missing order date, two policy versions that both may apply, a label value the buyer did
not give: each leaves that part of the answer open and says what to add. A partial sum or a guessed default is never
shown as the answer.

## Typed values and quoted text are told apart

A value read from pasted text keeps its exact place in that text. A value typed by hand is shown as "entered by you",
never as a quote. An empty box is unknown, never zero or "no".

## The agent never accepts for the buyer

Accepting a quote needs the buyer's own yes on the exact total. An agent that could accept would turn a reading
mistake into a purchase. By default each agent drafts every message and sends none; its user can allow it to send
questions, counter-offers, approved answers and quotes.

## Everything sent off the computer is written down

Each request to a reader or to a web address is kept word for word in the workspace's outbound list, with its reply.
A person can also switch on ask-first, and then each request waits for a yes. People should be able to see exactly
what left, not be told that it is safe.

## The outbound list keeps no pasted words for Subscriptions and Memory

Both promise to store nothing of what is pasted into them: a bank statement, a sentence about oneself. Keeping those
words in the outbound list would break that promise, so the list keeps the instructions, the size and the digest of
what went, and neither the words nor the reply.

## Blind sets are written after the last change and played once

A set the program was changed against only shows that the changes fit that set. A blind set of whole purchases is
written after the last change, played once and never read again, so its score says something about purchases the
program has not seen. Every reply of that one run is stored, so the score can be rebuilt with no key and no network.

## The program ships with no data

People use Counter on their own purchases, so the program holds no seller, store, policy, order, label or notice of
its own. Each part starts empty and answers only from what is entered. The exceptions are the public reference lists
in `docs/reference-data.md` and the one recorded purchase the home page plays. Made-up records exist only under
`tests/` and `eval/`, and the no-shipped-data tests fail if one of them reaches the package, the site or the Skills.

## Links carry only what the buyer accepted

A link between two tools lists the fields it would carry. Nothing passes until the buyer accepts it, and only the
fields listed for that pair of tools pass. A receiving tool uses a passed field only where the buyer left that value
out, or as a confirmed value the buyer can see. A store's rules or a recall notice are never carried: they must be
entered in the tool that reads them.

## A token, not an account

A workspace has no account name, no password and no household, because a name without a password would let anyone
who types it open someone else's data. The random token is the only key.

## Local by default

SQLite, a private folder and an outbox table mean there is nothing to install. Reminders and to-dos are shown in the
app. Live look-ups (recall sources, short links, drug labels) and the reader are off unless the person running
Counter turns them on.

## Every published number comes from a stored run

Each marked number in the docs is checked by `python3 -m counter validate` against an evidence file, and published evidence
is byte-reproducible: no timings, generated ids or timestamps. A target that is missed is reported with its misses.

## Made-up evaluation data

Every seller, store, product and notice in the evaluations is made up and uses `.example` domains, so no real
business is described or rated. Fine Print's real-document set is 20 public agreements published under CC BY 4.0,
kept as published under `eval/fineprint/real/`.
