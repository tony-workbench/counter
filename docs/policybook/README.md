# Store Policy Book

Keep the policies of the stores you buy from, and look up the rule for one purchase. The web app walkthrough is in the
top-level README; this page covers what is stored, the command line and the API.

## What you enter

| Entry | Notes |
|---|---|
| store name | required |
| policy text | the whole page, pasted; or leave it out and enter values by hand |
| link | the store's policy page, `http` or `https` |
| effective date | leave it out if the text says it; a date you type is marked "entered by you" |
| covers | online, in store or both |

Nine values are read or entered: return window, category exceptions, holiday extension, membership extension,
non-returnable items, price adjustment, refund method, return fees and warranty. [data-dictionary.md](data-dictionary.md)
lists their fields.

## What each value says about itself

| Shown | Meaning |
|---|---|
| from your text | the value was read from the sentences shown under it |
| entered by you | you typed it; sentences of the text that mention the subject stay beside it |
| In your text, needs your reading | the text mentions it in a wording the reader does not know; no value until you enter one |
| Two passages disagree | both sentences are shown; no value until you choose |
| Not found in your text | the text has no sentence about it; this is not "not offered" |
| Not offered | the text, or you, says the store does not offer it |
| Not entered yet | this version has no text |

The service decides which mark a value gets by comparing it with the text. A caller cannot claim that a typed value is quoted.

## Versions

- A version is named by its effective date. A newer date closes the earlier version the day before. A lookup answers from
  the version in force on the purchase date.
- The same store, date and channel cannot be saved twice; edit the saved version instead.
- A text without a date is saved as undated. A lookup uses it only when no dated version covers the purchase, and asks for the date.
- "What changed" lists values that differ, and apart from them the values that cannot be compared yet because one side was never read.
- Answers made before a store was edited or given a new version are marked out of date.

## Command line

```bash
python3 -m counter.policybook --help
python3 -m counter.policybook read "STORE" --text-file policy.txt
python3 -m counter.policybook add "STORE" --text-file policy.txt [--url URL] [--effective DATE] [--channel online|store|both] [--set GROUP=VALUE]
python3 -m counter.policybook stores
python3 -m counter.policybook lookup "STORE" [--date DATE] [--channel store] [--seller third_party]
python3 -m counter.policybook versions "STORE"
python3 -m counter.policybook diff "STORE"
python3 -m counter.policybook warranty
python3 -m counter.policybook export [--format json|csv|jsonld] --out FILE
python3 -m counter.policybook import FILE
python3 -m counter.policybook validate FILE        # exit 1 when a record is refused
python3 -m counter.policybook delete "STORE"
```

`--set GROUP=none` means the store does not offer it, `GROUP=not-said` that its policy does not say.

## HTTP API

Call each route under `/api/` with `Authorization: Bearer <token>` (from `POST /api/session/anonymous`) and
`X-Purpose`. Everything stays in the caller's workspace; no account is needed.

| Route | Purpose | What it does |
|---|---|---|
| `POST /policies/read {name, text, url, effective_date, channel, fields}` | `read_policy_text` | proposes values with their sentences; saves nothing |
| `POST /policies/save` (same body, `version_id` to edit) | `save_policy` | saves a version |
| `GET /policies?merchant&date&channel&seller` | `look_up_policy` | the version in force, its values, sentences and what is missing |
| `GET /policies/stores`, `GET /policies/search?q` | `list_stores`, `search_stores` | your stores; by name or policy link |
| `GET /policies/version?version_id` | `view_policy_version` | one version with its text |
| `GET /policies/versions?merchant` | `list_policy_versions` | versions of a store |
| `GET /policies/diff?merchant[&from&to]` | `compare_policy_versions` | what changed; the newest two by default |
| `GET /policies/warranty[?merchant]` | `view_warranty` | who handles a warranty claim |
| `GET /policies/export?format=json/csv/jsonld` | `export_policies` | the book as a file |
| `GET /policies/schemaorg?merchant` | `export_schema_org` | schema.org `MerchantReturnPolicy` of one store |
| `POST /policies/import {file}` | `import_policies` | adds the versions of a JSON file, all or none; every value is checked against its text again |
| `POST /policies/validate {records}` | `validate_policy_records` | lists what is wrong with a file |
| `POST /policies/delete {merchant}` or `{version_id}` | `delete_policy` | deletes a store or a version and everything made from it |
| `POST /policies/affected {merchant, previous_version, new_version, orders}` | `explain_policy_change` | per order: affected, not affected, or not known, and why |
| `POST /policies/seller-note {merchant, note_text[, date, channel, order_ref]}` | `apply_seller_note` | an independent seller's own note beside the store's policy |

A lookup answers `empty_book` ("Nothing to compare with yet") or `not_in_book` with the name in `add_store` when there is nothing saved.

A hand-written import file is a list of entries with the same keys as `save`:

```json
[{"name": "STORE NAME", "text": "PASTED POLICY", "url": "https://...", "effective_date": "YYYY-MM-DD", "channel": "both"}]
```

## The reader's wordings

`counter/policybook/extract.py` holds the sentence patterns. A sentence must match one of them in full. Some it reads:

- "You can request a return within N days of delivery."
- "Most items can be returned within N days of purchase."
- "Price adjustments are not available."
- "Refunds go to the original payment method."

A sentence outside the patterns that talks about one of the nine values is shown for reading. An instruction hidden in the text, or a
customer comment under it, is not used as a rule.
