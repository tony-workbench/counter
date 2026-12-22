# Start here

Three ways in, by how much time you have.

## 1 minute: watch one purchase

```bash
python3 -m counter serve
```

Open `http://127.0.0.1:8765/`. The home page shows one recorded purchase from both sides: question, request, quote, counter-offer, approval, order, time slot, invoice, return request. It is played from `site/replay/purchase.json`; no key, no network.

## 5 minutes: play both sides

Open `/live/`. Set up the example shop, enter a request as the buyer, and let the two agents work. You approve the total as the buyer and decide anything the shop's agent passes to its owner. Then open `/under-the-hood/`: it reads "0 requests left this computer".

To let a model read everyday wording, start with `python3 -m counter serve --reader` (needs `FAL_KEY`). Every request it makes is then listed under the hood, word for word.

## 15 minutes: check the numbers

```bash
./verify.sh                      # tests, every evaluation replayed, every marked number checked
sh eval/purchase/check.sh        # only the whole-purchase sets
python3 -m counter validate      # only the numbers in the docs against the evidence files
```

Then read [docs/purchase/test-report.md](docs/purchase/test-report.md): the three-way table (rules only, model only, model read and rules checked) and every case that was not right.

## Where things are

| You want to see | Look at |
|---|---|
| what the two sides may say to each other | `counter/deal/thread.py` |
| what each agent may do without its person | `counter/agents/buyer.py`, `counter/agents/shop.py` |
| how a model's reading is checked | `counter/quotedesk/reading.py`, `counter/shopdesk/engine.py` |
| what was sent off this computer | `counter/core/outbound.py` |
| every part and its routes | [docs/parts.md](docs/parts.md) |
| why it is built this way | [docs/decisions.md](docs/decisions.md) |

## Run log

| Build | Tool | Set | Result |
|---|---|---|---|
| 1.0.0 | whole purchase | `blind1` (300 cases, played once) <!-- claim:purchase#0 value:300 --> | 286 right, 0 wrong yes <!-- claim:purchase#1 value:286 --> <!-- claim:purchase#2 value:0 --> |
| 1.0.0 | whole purchase | `dev3` (150 cases, development) <!-- claim:purchase#12 value:150 --> | 149 right, 0 wrong yes <!-- claim:purchase#13 value:149 --> <!-- claim:purchase#14 value:0 --> |
| 1.0.0 | whole purchase, rules only | `blind1` | 159 right, 2 wrong yes <!-- claim:purchase#25 value:159 --> <!-- claim:purchase#26 value:2 --> |
| 1.0.0 | whole purchase, model only | `blind1` | 270 right, 1 wrong yes <!-- claim:purchase#37 value:270 --> <!-- claim:purchase#38 value:1 --> |
| 1.0.0 | Haggle | 150 seller sessions | 150 as expected, 0 overspend |
| 1.0.0 | Fine Print | held-out set | 17 of 51 clauses found, 0 false alarms |
| 1.0.0 | Return By | 200 orders, pasted policy text | 178 whole orders right |
| 1.0.0 | Recall Check | 200 labels | 1 wrong answer |
