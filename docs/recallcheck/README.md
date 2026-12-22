# Recall Check

Recall Check compares what is printed on a product label with the conditions of recall notices, condition by condition.
You enter both. `/recallcheck/` is the page for it.

| status | text shown | when |
|---|---|---|
| `matches` | Matches the notice | the label meets every condition of a notice |
| `possible` | Possibly related, more needed | a near model (one character, suffix, separator or leading zero away), a missing lot, serial or date, a vehicle notice, or a rule or a notice entry that must be checked by hand |
| `no_match` | No match in the notices you entered | none of the entered notices fits; the answer names how many there were and links the official page |
| `needs_input` | No notices to compare with yet | no notice is entered for this kind of product |
| `incomplete` | Could not complete | a source is switched off or failed, or the category is not covered; it is never shown as "no match" |

Recall Check never says that an item is "safe", "never recalled" or that "no recall exists". If its own wording would say
so, the output is blocked and the capability pauses itself (stop condition `false_safety_claim`, see `runbook.md`). The
words of a notice you entered are not its own wording and do not trip it.

## Entering notices

Two ways, both through `POST /recalls/notices`:

- **The short form** (`form`): `category`, `number`, `title`, `brand`, `product_name`, `models` (separated by commas), `affected`, `remedy`, `link`.
  A vehicle has `make`, `model` and `model_year` (a year, a list or a range; one entry per year) instead of brand and models. Food and
  drug notices have no remedy. Required: the number and the brand, plus the product name for seats, food and drugs; for a
  vehicle the number, make, model and model year.
- **JSON** (`json`, text or object): a record, a list or a response in the layout of the CPSC, NHTSA or openFDA interface, or this
  tool's own export (`recallcheck-data/1`). Records that cannot be read are listed under `skipped` with the reason.

`affected` is the sentence that says which units are recalled. Copy it word for word: lots, serials and dates are read from
it, and the result quotes it. The page shows what was read from each notice and what it leaves open.

A notice with a number that is already there replaces it. Results that were made with the earlier text are marked out of
date. Deleting a notice deletes every result it was used in, with their evidence, to-dos and alerts.

### What an entry leaves open

Someone's typed notice can be shorter than the original. These never turn into "no match" and never into "matches":

- no models, or no sentence about the affected units;
- models given as a range or a series, several code ranges, or codes in a form that is not read, such as `2307-2312`;
- a brand, product name or trim written differently on the label and in the notice.

They give "Possibly related" with the condition marked "Check by hand".

## Run it

```bash
python3 -m counter.recallcheck --help
python3 -m counter.recallcheck template                       # an empty notice file to fill in
python3 -m counter.recallcheck notices --file notices.json    # what is read from each notice
python3 -m counter.recallcheck check --category vehicle --make MAKE --model MODEL --year YYYY --notices notices.json
python3 -m counter.recallcheck batch --file labels.json --notices notices.json   # saved only with --save
python3 -m counter.recallcheck sources                        # each source and its status
python3 -m counter.recallcheck evaluation                     # the numbers the page shows
sh eval/recallcheck/check.sh                                      # evaluation and claim check
```

## Interface

All endpoints go through the toolkit gateway (identity, purpose, input check, switches, idempotency). Results carry
`status`, `evidence` (exact quotes with character ranges), `missing` and `rule_version`.

| method and path | purpose | what |
|---|---|---|
| `POST /recalls/check` | `check_recalls` | `category`, `identifiers`, optional `production_range` and `label_text` -> notices item by item, missing conditions, what was compared |
| `GET /recalls/notices`, `POST /recalls/notices` | `list_recall_notices`, `add_recall_notices` | this workspace's notices with what was read from each; add by `form` or `json` |
| `POST /recalls/notices/update`, `POST /recalls/notices/delete` | `update_recall_notice`, `delete_recall_notice` | change one (`notice_id`); delete one or `all: true` |
| `GET /recalls/notices/export` | `export_recall_notices` | the notices and saved labels as the file the import reads back |
| `POST /recalls/results/delete` | `delete_recall_result` | delete a check and its earlier versions, evidence and to-dos |
| `POST /recalls/batch` | `check_recalls_batch` | at most 50 `{ref, category, identifiers}` -> one compact result each; saved only with `save: true` |
| `POST /recalls/items`, `GET /recalls/items` | `save_recall_item`, `list_recall_items` | save a label, choose its alerts, list them |
| `POST /recalls/items/correct`, `POST /recalls/items/delete` | `correct_recall_item`, `delete_recall_item` | correct a saved label; delete it with its results, alerts and to-dos |
| `POST /recalls/alerts` | `set_recall_alerts` | choose alerts; an empty list turns them off |
| `POST /recalls/remedy` | `track_recall_remedy` | follow the official remedy as a to-do; refused for FDA records |
| `GET /recalls/sources`, `GET /recalls/evaluation` | `recall_sources_status`, `recall_evaluation_summary` | sources and their status; evaluation numbers |
| `POST /results/<id>/correct` | (shared) | correct a value; a new result replaces the old one, which is marked out of date |

There are no accounts. A workspace is opened only by the random token its browser holds, so nobody else can reach it; the JSON
file (notices, saved labels and the label) is how you move it to another browser.
An alert is raised when you add a notice that fits a saved label, or change one that does.

A label value sent as `{value, source, confirmed}` from anything but typing must have `confirmed: true`, so look-alike
characters such as O and 0 are checked by a person first. Values from a hand-off count only when the hand-off was accepted.

## Sources

| source | used for | alerts | official page |
|---|---|---|---|
| CPSC recalls | consumer and children's products | yes | https://www.cpsc.gov/Recalls |
| NHTSA recalls | vehicles and child car seats | yes | https://www.nhtsa.gov/recalls |
| openFDA food enforcement | food, background only | no | https://www.fda.gov/safety/recalls-market-withdrawals-safety-alerts |
| openFDA drug enforcement | drugs, background only | no | https://www.fda.gov/drugs/drug-safety-and-availability/drug-recalls |

- A vehicle notice covers a model. The open recalls of one car are only in NHTSA's VIN lookup, which every vehicle result links to.
- FDA enforcement records have no remedy and are not followed as a recall: a match gives one to-do, "Recall: confirm on FDA's page".
- `COUNTER_LIVE_RECALLS=1` queries the official interfaces for every check; entered notices are then not used. A live source is labelled
  "unreviewed source" and raises no alerts until `sources.LIVE_REVIEWS` records a review of its license, coverage, updates and
  retractions. When no interface answers, the result is "Could not complete".

## Field mapping per category

| category | source | identifiers used | notice fields read |
|---|---|---|---|
| `consumer_product`, `child_product` | CPSC | brand, model, lot, serial, production date | `Products[].Model`, `Manufacturers`, `Description` (lots, serials, dates), `Remedies[0].Name`, `URL`, `LastPublishDate` |
| `vehicle` | NHTSA | make, model, model year (VIN only for the referral) | `Make`, `Model`, `ModelYear`, `NHTSACampaignNumber`, `Summary`, `Remedy` |
| `child_car_seat` | NHTSA | brand, seat name, model number, manufacture date | `Make`, `Model`, `Summary` (model numbers, manufacture dates), `Component`, `Remedy` |
| `food` | openFDA food | brand, product, lot, best-by date, UPC | `recalling_firm`, `product_description`, `code_info`, `recall_number`, `report_date` |
| `drug` | openFDA drug | brand, product, lot | same as food |
| other (cosmetics, devices, tires, boats, pesticides, meat and poultry) | none | - | "Could not complete: not covered", with the official channel where one exists |

Identifiers are kept exactly as printed, with leading zeros and suffixes. Separators are ignored only when the notice says
so ("with or without the hyphen"). A lot or date rule that cannot be compared reliably (mixed letters in a range,
a shortened range such as "2401-09", a two-digit year, a different number of digits, a month that straddles the
notice's boundary) goes to manual review and the result stays "Possibly related".

## Evaluation

Synthetic: 200 made-up labels, planted faults and the regression cases in `eval/recallcheck/`, compared with made-up notices entered
through `POST /recalls/notices`. Results: `test-report.md` and `failures.md`, generated from `evidence/recallcheck/`.
