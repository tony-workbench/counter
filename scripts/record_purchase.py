"""One whole purchase between the two agents, written down step by step for the home page.

    python3 scripts/record_purchase.py            # play it with the stored reader replies; rewrite site/replay/purchase.json
    python3 scripts/record_purchase.py --check    # play it and compare with the stored file; exit 1 when they differ
    FAL_KEY=... python3 scripts/record_purchase.py --live    # play it with the live model and store its replies

The purchase runs through the real gateway and the real agents in a temporary folder. The shop below is an example
typed in for this recording: its price sheet, its approved sentences and its crew exist only here. The model's replies
(the reader inside the shop's tools) were recorded from one live run and are stored beside the recording, so playing
it again needs no key and no network.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from counter.agents.buyer import BuyerAgent                     # noqa: E402
from counter.agents.shop import ShopAgent                       # noqa: E402
from counter.core.ids import pin_clock                          # noqa: E402
from counter.core.kit import Toolkit                            # noqa: E402
from counter.core.reader import LiveReader, Recorder, Replay    # noqa: E402

OUT = ROOT / "site" / "replay"
CLOCK = "2026-12-14T15:00:00Z"
STORE = "Bright Home Cleaning (example)"
SHEET = {"currency": "USD", "tax_percent": "8.25", "effective_from": "2026-12-01", "items": [
    {"name": "room clean", "unit": "room", "unit_price": "$40.00", "floor_minor": 3500},
    {"name": "oven clean", "unit": "oven", "unit_price": "$30.00", "floor_minor": 2500},
    {"name": "window wash", "unit": "window", "unit_price": "$12.00", "floor_minor": 1000}]}
RULES = [
    {"id": "R-hours", "keywords": ["open", "hours", "saturday"], "answer": "We work Monday to Saturday, 8am to 6pm.", "effective_from": "2026-12-01"},
    {"id": "R-pets", "keywords": ["pet", "pets", "dog", "cat"], "answer": "Pets are welcome, but please keep them in another room while we work.",
     "effective_from": "2026-12-01"},
    {"id": "R-redo", "keywords": ["guarantee", "redo", "unhappy"], "answer": "If you are not happy, tell us within 2 days and we put it right at no charge.",
     "effective_from": "2026-12-01"},
    {"id": "R-cancel", "keywords": ["cancel", "reschedule"], "answer": "You can cancel or move a booking up to 24 hours before it at no charge.",
     "effective_from": "2026-12-01"}]
CREW = {"name": "Crew A", "zone": "America/New_York", "slot_minutes": 120, "buffer_minutes": 30,
        "hours": {"tue": [["09:00", "17:00"]], "wed": [["09:00", "17:00"]]}}
SLOTS = {"resources": ["Crew A"], "duration_minutes": 120, "date_from": "2026-12-15", "date_to": "2026-12-16", "show": 3}
PURCHASE_ORDER = {"po_id": "po-house-clean", "title": "House clean", "currency": "USD", "quantity": 1, "budget": "$105.00", "must_haves": [],
                  "renewal_acceptable": False, "max_rounds": 2, "authority": {"mode": "advice_only", "may_counter": True},
                  "acceptance": {"method": "inspection_on_delivery"}}
QUESTION = "Is it a problem if my dog is home that day?"
WANT = "Could you tidy two bedrooms and scrub the oven?"
RETURN_REASON = "The oven door still has grease on it."

_RANDOM = re.compile(r"\b[a-z]{1,12}_[0-9a-f]{20}\b|sha256:[0-9a-f]{64}|\b[QO]-[0-9a-f]{8}\b|\bslot_[A-Za-z0-9_-]{24}|\b[0-9A-HJ-NP-Z]{4}-[0-9A-HJ-NP-Z]{4}\b")


class _Recording:
    """One deal as it is played: the two agents, and the steps written down so far."""

    def __init__(self, kit: Toolkit, shop: str, buyer: str, deal: str) -> None:
        self.kit, self.shop, self.buyer, self.deal = kit, shop, buyer, deal
        self.buyer_agent, self.shop_agent = BuyerAgent(kit, buyer), ShopAgent(kit, shop)
        self.frames: list[dict[str, Any]] = []
        self.seen = 0

    def thread(self, token: str) -> dict[str, Any]:
        return self.kit.call(token, "GET", "/deal/thread", {"deal_id": self.deal}, purpose="view_deal")

    def frame(self, who: str, title: str, report: Optional[dict[str, Any]] = None, person: Optional[str] = None) -> Optional[dict[str, Any]]:
        """One step: who acted, what their agent reported, and the messages that step added to the deal."""
        t = self.thread(self.buyer)
        new = [m for m in t["messages"] if m["seq"] > self.seen]
        self.seen = t["messages"][-1]["seq"] if t["messages"] else 0
        row = {"n": len(self.frames) + 1, "who": who, "title": title, "stage": t["stage"]["name"], "person": person,
               "messages": [{"seq": m["seq"], "from": m["from"], "kind": m["kind"], "fields": m["fields"]} for m in new]}
        if report is not None:
            row["agent"] = {k: report[k] for k in ("did", "drafts", "needs_you", "needs_owner", "checked") if report.get(k)}
            for d in row["agent"].get("did", []) + row["agent"].get("drafts", []):
                d.pop("fields", None)           # the message itself is shown once, under "messages"
        self.frames.append(row)
        return report

    def buyer_step(self, title: str, want: Optional[str] = None) -> Optional[dict[str, Any]]:
        return self.frame("buyer", title, self.buyer_agent.step(self.deal, PURCHASE_ORDER, "questions_and_counter_offers", want=want))

    def shop_step(self, title: str) -> Optional[dict[str, Any]]:
        return self.frame("shop", title, self.shop_agent.step(self.deal, "answers_and_quotes", store=STORE, slots=SLOTS))


def _open_deal(kit: Toolkit) -> _Recording:
    """Two workspaces, the example shop set up in one of them, and a deal started from the other."""
    shop, buyer = kit.anonymous()["token"], kit.anonymous()["token"]

    def as_shop(method: str, path: str, body: dict[str, Any], purpose: str) -> dict[str, Any]:
        return kit.call(shop, method, path, body, purpose=purpose)

    as_shop("POST", "/quotedesk/pricesheet", SHEET, "save_price_sheet")
    as_shop("POST", "/shopdesk/rules", {"store": STORE, "channel": "counter", "rules": RULES}, "publish_shop_rules")
    as_shop("POST", "/slots/resources", CREW, "set_slot_resource")
    code = as_shop("POST", "/deal/counters/open", {"title": STORE}, "open_counter")["code"]
    deal = kit.call(buyer, "POST", "/deal/start", {"code": code, "subject": "House clean"}, purpose="start_deal")["deal_id"]
    return _Recording(kit, shop, buyer, deal)


def _ask_and_agree(rec: _Recording) -> None:
    """From the buyer's question to the buyer's yes to one exact total."""
    rec.kit.call(rec.buyer, "POST", "/deal/send", {"deal_id": rec.deal, "kind": "ask", "fields": {"text": QUESTION}}, purpose="send_message")
    rec.frame("buyer", "The buyer asks a question", person="typed by the buyer")
    rec.shop_step("The shop's agent answers with an approved sentence")
    rec.buyer_step("The buyer's agent asks for a quote", want=WANT)
    rec.shop_step("The shop's agent reads the request and prices it from the price sheet")
    rec.buyer_step("The buyer's agent checks the quote against the budget")
    rec.shop_step("The shop's agent answers the counter-offer")
    report = rec.buyer_step("The buyer's agent checks the new quote")
    ask = next(n for n in report["needs_you"] if n["what"] == "approve")
    rec.buyer_agent.approve(rec.deal, ask["evaluation_id"], True)
    rec.frame("buyer", "The buyer says yes to this exact total", person=f"approved {ask['total']}" if "total" in ask else "approved by the buyer")


def _book_and_finish(rec: _Recording) -> None:
    """From the confirmed order to the time, the invoice and the request to redo one item."""
    rec.shop_step("The shop's agent confirms the order and offers times")
    report = rec.buyer_step("The buyer's agent shows the times")
    slot = next(n for n in report["needs_you"] if n["what"] == "pick_slot")["slots"][0]
    rec.buyer_agent.pick_slot(rec.deal, slot["slot_ref"])
    rec.frame("buyer", "The buyer picks a time", person="picked by the buyer")
    rec.shop_step("The shop's agent holds the time and confirms it")
    rec.shop_agent.invoice(rec.deal, True)
    rec.frame("shop", "The owner marks the job done and the invoice goes out", person="confirmed by the owner")
    rec.buyer_step("The buyer's agent files the invoice")
    rec.buyer_agent.ask_return(rec.deal, "oven clean", RETURN_REASON)
    rec.frame("buyer", "The buyer asks for the oven to be redone", person="typed by the buyer")
    rec.shop_step("The shop's agent answers and passes it to the owner")
    rec.buyer_step("The buyer's agent reads the answer")


def _written_down(rec: _Recording) -> dict[str, Any]:
    """The whole recording: what the shop was given, every step, and how the deal ended."""
    end, theirs = rec.thread(rec.buyer), rec.thread(rec.shop)
    return {"format": "counter-recording/1", "clock": CLOCK, "store": STORE, "purchase_order": PURCHASE_ORDER, "price_sheet": SHEET,
            "approved_sentences": RULES, "frames": rec.frames, "messages": len(end["messages"]), "chain_ok": end["chain_ok"],
            "stage": end["stage"]["name"], "buyer_checks": len(end["checks"]), "buyer_checks_the_shop_can_see": len(theirs["checks"] if theirs["side"] == "buyer" else [])}


def play(reader: Any) -> dict[str, Any]:
    pin_clock(CLOCK)
    home = tempfile.mkdtemp(prefix="counter-recording-")
    kit = Toolkit(home, model=reader).register_all()
    try:
        rec = _open_deal(kit)
        _ask_and_agree(rec)
        _book_and_finish(rec)
        return _written_down(rec)
    finally:
        pin_clock(None)
        kit.db.close()
        shutil.rmtree(home, ignore_errors=True)


def steady(doc: dict[str, Any]) -> str:
    """The recording as text with every random id replaced, so two plays can be compared."""
    names: dict[str, str] = {}
    return _RANDOM.sub(lambda m: names.setdefault(m.group(0), f"<id {len(names) + 1}>"), json.dumps(doc, indent=1, sort_keys=True))


def _unpack(folder: Path) -> Path:
    """The stored replies, one file each, in a temporary folder for the replaying reader."""
    for name, body in json.loads((OUT / "readings.json").read_text(encoding="utf-8")).items():
        (folder / (name + ".json")).write_text(json.dumps(body), encoding="utf-8")
    return folder


def main(argv: list[str]) -> None:
    work = Path(tempfile.mkdtemp(prefix="counter-readings-"))
    try:
        return _main(argv, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _main(argv: list[str], readings: Path) -> None:
    if "--live" in argv:
        live = LiveReader()
        doc = play(Recorder(live, readings))
        doc["model"] = live.model
        (OUT / "purchase.json").write_text(steady(doc) + "\n", encoding="utf-8")
        packed = {f.stem: json.loads(f.read_text(encoding="utf-8")) for f in sorted(readings.glob("*.json"))}
        (OUT / "readings.json").write_text(json.dumps(packed, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"recorded {len(doc['frames'])} steps, {doc['messages']} messages, stage {doc['stage']}")
        return
    stored = json.loads((OUT / "purchase.json").read_text(encoding="utf-8"))
    reader = Replay(_unpack(readings))
    doc = play(reader)
    doc["model"] = stored["model"]
    if reader.misses:
        sys.exit(f"{len(reader.misses)} reader replies are not in the recording; record again with --live")
    if "--check" in argv:
        if steady(doc) + "\n" != (OUT / "purchase.json").read_text(encoding="utf-8"):
            sys.exit("the stored recording is not what the program does now; run scripts/record_purchase.py and look at the difference")
        print(f"ok: the recorded purchase plays back the same: {len(doc['frames'])} steps, {doc['messages']} messages, chain ok {doc['chain_ok']}")
        return
    (OUT / "purchase.json").write_text(steady(doc) + "\n", encoding="utf-8")
    print(f"rewritten: {len(doc['frames'])} steps")


if __name__ == "__main__":
    main(sys.argv[1:])
