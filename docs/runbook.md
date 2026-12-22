# Runbook

Operator commands for one Counter home, shared by every part. Every command reads `COUNTER_HOME` (default
`.counter-data` in the current folder). Use a scratch home for trials: `export COUNTER_HOME=$(mktemp -d)`. Output is
JSON on stdout. Exit codes: 0 done, 1 refused (bad target, nothing to retry, restore refused), 2 missing argument.

```bash
python3 -m counter serve                      # the web pages and the API on http://127.0.0.1:8765/
python3 -m counter serve --reader             # the same, with a reader turned on (key in FAL_KEY)
python3 -m counter products                   # every part and how to reach it
python3 -m counter ops status                 # versions, switches (off / paused), data sources
python3 -m counter validate                   # check every published number against its evidence file
./verify.sh                                   # every test, evaluation and check on a fresh copy
```

## The reader

No model is called unless `serve` is started with `--reader`. The key is read from the environment variable `FAL_KEY`
and is sent to fal.run and to no other host. Without the key, `serve --reader` prints why and exits with 2. With a
reader on, each workspace's outbound list (`GET /api/outbound`, the page "Under the hood") shows every request word
for word, and a workspace can switch on ask-first so that each request waits for a yes. Each row also shows the
token counts the model reported for it (`usage`: input, cached input, output), when it reported any.

A reader spends the operator's key for whoever can reach the server. So with `--reader` and a `--host` other than
this computer (`127.0.0.1`, `localhost`, `::1`), `serve` prints why and exits with 2, unless it is started with
`--allow-remote-reader`.

## Errors and limits

- An unexpected error is always written to stderr as one line: `counter error class=<class> route=<route>
  reason=<code>`. The line never holds request content. `COUNTER_DEBUG` adds the traceback after it. Failed
  background jobs are written the same way with `reason=job_failed`.
- The caller sees the words of an error only when the program wrote them for the caller (a bad input, a conflict, a
  paused part). Any other error answers 500 with one fixed sentence.
- Every route answers 401 without a workspace token, except the ones in `PUBLIC` in `counter/server.py`.
- `POST /api/session/anonymous` makes at most 30 new workspaces a minute for the whole server, then answers 429.
- Every variable is also listed, without a value, in the example environment file at the repository root;
  `counter/config.py` is the only module that reads the environment.

## Whole-purchase evaluation

```bash
python3 eval/purchase/run.py                  # play every stored set again, no key and no network; rewrite the evidence
python3 eval/purchase/run.py dev3 -v          # one set, listing every case that is not right
python3 eval/purchase/check.py                # every reply was in the recording, there is a blind set, the targets hold
FAL_KEY=... python3 eval/purchase/live.py <set name> <seed> <sellers> <buyers> <questions>   # write a new set and play it once
python3 scripts/record_purchase.py --check    # the purchase the home page plays still gives the stored recording
sh eval/purchase/check.sh                     # run.py, check.py and the recording check in one go
```

`run.py` writes `evidence/purchase/` and `docs/purchase/test-report.md`. A set is written once and never changed:
`live.py` refuses a set name that already exists. Write a blind set only after the last change to the program, and
play it once.

## Environment variables

| Variable | Default | Effect |
|---|---|---|
| `COUNTER_HOME` | `./.counter-data` | data folder (SQLite database, blobs, outbox) |
| `COUNTER_NOW` | unset (real clock) | pin the clock to an ISO time in UTC, written `YYYY-MM-DDTHH:MM:SSZ` |
| `COUNTER_NOTIFY_FAIL` | unset | `1` makes every notification fail, to test that reminders stay in the app |
| `FAL_KEY` | unset | the reader's key, used only with `serve --reader` and by `eval/purchase/live.py` |
| `COUNTER_LIVE_RECALLS` | unset (entered notices) | `1` lets Recall Check query the official recall interfaces for every check |
| `COUNTER_HOST_NAME` | unset | one more name (without the port) this server answers to, when it is reached under a name other than the address it listens on |
| `COUNTER_LIVE_LINKS` | unset | `1` lets Scam Check ask a link-shortening service where a short link points and look up a domain's registration date |
| `COUNTER_LIVE_LABELS` | unset (pasted label text) | `1` lets Photo Check read a medicine's label from openFDA |
| `COUNTER_TESTPACK_SETS` | unset (no shared sets) | the folder Test Pack reads shared test sets from |
| `COUNTER_RECALL_FAIL` | unset | comma list of recall sources to treat as down, for example `cpsc_recalls` |
| `COUNTER_WORKER_SECONDS` | `3` | seconds between background queue and reminder runs in `serve` |
| `COUNTER_HTTP_LOG` | unset | any value prints one access-log line per HTTP request in `serve` |
| `COUNTER_DEBUG` | unset | any value adds the traceback to the one-line record of an unexpected server or worker error |

## Switches

An absent switch means on. Targets: `capability:<part>` (any name `python3 -m counter products` lists, for example
`haggle`, `deal` or `quotedesk`), `rule:<part>:<rule>`, `source:<name>` (for example `source:store_rules`,
`source:cpsc_recalls`). While a part is off or paused, its routes answer 503 with the reason.

```bash
python3 -m counter ops off capability:haggle --reason "rules under repair"
python3 -m counter ops on  capability:haggle
```

Turning a `source:*` switch back on emits a `source.restored` event in the same transaction. Return By listens for
`source:store_rules` and checks again the orders that waited for their store's rules. The queue runs
event handlers (`run_queue`, or the server's background loop).

## Stop conditions and resume

Stop conditions pause a part (`state = paused`): `cross_workspace_read`, `unauthorized_transaction`,
`false_safety_claim`, `forged_quote`, `unknown_rule_as_deadline`. `ops on` refuses a paused capability; resume needs a
reference for every step:

```bash
python3 -m counter ops resume capability:haggle \
  --impact-review IR-12 --fix PR-345 --retest RT-6 --user-correction "not_needed: no other workspace saw a row"
```

`cross_workspace_read` is raised by the egress guard (`Toolkit._guard_egress`): every row that leaves `result`, `results`,
`todos`, `search` and purchase record views is checked against the session's workspace. An ordinary refusal
(asking for someone else's result id) is a 403 and pauses nothing; only a row that got past the ordinary check pauses.

## Jobs

```bash
python3 -m counter ops jobs               # dead jobs (gave up after 5 attempts) and jobs waiting for a retry
python3 -m counter ops retry evt_123      # make it due now and run the queue once; prints the job's new state
```

Payloads are not printed, only ids, types, attempts and the last error. A handler that already ran for an event is not
run again (`processed_events`).

## Costs and metrics

```bash
python3 -m counter ops costs      # by kind and by product, cost per solved problem
python3 -m counter ops metrics    # completions, next uses, payments, refunds per product; contribution per transaction
```

HTTP: `GET /api/usage` (quota and this workspace's costs), `GET /api/costs`, `GET /api/metrics`. Every reminder delivery
attempt, sent or failed, records one `notification` cost.
Contribution per transaction is computed only from recorded rows (sandbox `revenue` metrics minus recorded costs of the
same workspace and month); with no revenue recorded the report says so. Counter takes no payment. Savings count
only as a traceable same-spec price difference or a refund the user confirmed (`ledger.check_saving`).

Parts record metrics with `ctx.metric(kind, value)` inside a handler, or
`ledger.record_metric(conn_or_db, workspace_id, product, kind, value=None, result_id=None)` elsewhere; kind is
`completion` (alias `task_completed`), `next_use`, `payment`, `refund`, `saving` or `revenue`.

## Backup and restore

```bash
python3 -m counter ops backup /backups/latest
python3 -m counter ops restore /backups/older --tombstones /backups/latest
python3 -m counter ops restore /backups/latest --newest
```

A backup holds the database, the private files and `tombstones.log` (every deletion made in that home). Restore merges
the home's log, the backup's log and every `--tombstones` folder or file, then re-applies all deletions, so a restore never
brings back data a user deleted, including messages a side erased by leaving a deal. Restoring into a home that has no log (a new machine) is refused unless you pass the
newest backup (or the old home's `tombstones.log`) with `--tombstones`, or `--newest` when the backup being restored is
itself the newest.
