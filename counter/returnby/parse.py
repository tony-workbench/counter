"""Order import: pasted email or receipt text, or an .eml file.

Recognizes the merchant, order number, order date, ship-to region and state, channel, membership, each item line
(title, category, quantity, price, actual seller, final-sale flag) and delivery events per package. Every recognized
value keeps the character range where it was found, so the result can quote it exactly. Lines quoted from an older
message (starting with ">") are never used as dates; they are reported.

Pure functions: no storage, no network.
"""
from __future__ import annotations

import email
import email.policy
import re
from datetime import date
from email.utils import parsedate_to_datetime
from typing import Iterator

from ..core.ids import digest
from ..core.money import Money, MoneyError
from ..shared.policies import PolicyIndex
from . import dates

FORWARD_MARK = re.compile(r"^-{2,}\s*Forwarded message\s*-{2,}\s*$|^Begin forwarded message:\s*$", re.I | re.M)
HEADER = re.compile(r"^(From|Date|Subject|To|Sent):\s*(.*)$", re.I)
ORDER_NO = re.compile(r"\border\s*(?:#|number|no\.?)\s*:?\s*(?P<no>[A-Z0-9][A-Z0-9-]{2,})", re.I)
ORDER_DATE = re.compile(r"\b(order date|ordered on|order placed|purchased on|purchase date|placed on)\b\s*:?\s*", re.I)
DELIVERED = re.compile(r"\b(delivered|received|arrived|picked up)\b(\s+on)?\s*:?\s*", re.I)
EXPECTED = re.compile(r"\b(estimated delivery|expected delivery|arriving|expected by|estimated arrival|out for delivery)\b", re.I)
SHIPPED = re.compile(r"\b(shipped)\b(\s+on)?\s*:?\s*", re.I)
SHIP_TO = re.compile(r"\bship(?:ping)?\s*to\s*:?\s*(?P<addr>.+)$", re.I | re.M)
STATE_ONLY = re.compile(r",\s*(?P<st>[A-Z]{2})\b(?!\w)")
STATE_ZIP = re.compile(r"\b(?P<st>[A-Z]{2})\s+(?P<zip>\d{5})(?:-\d{4})?\b")
ITEM = re.compile(r"^\s*(?:[-*]\s*)?(?P<qty>\d{1,3})\s*[x\u00d7]\s+(?P<rest>.+?)\s*$", re.I)
ITEM_QTY = re.compile(r"^\s*(?:[-*]\s*)?(?P<rest>[^\W\d_].*?)[\s,;(|-]+(?:qty|quantity)\s*[:.]?\s*(?P<qty>\d{1,3})\)?(?P<tail>[\s|-]+[$]\s?\d[\d,]*\.\d{2})?\s*$", re.I)
ITEM_PRICE = re.compile(r"^\s*(?:[-*]\s*)?(?P<rest>[^\W\d_][^:]*?)[\s.|-]+[$]?\s?\d[\d,]*\.\d{2}\s*$")
NOT_ITEM = re.compile(r"\b(?:sub-?total|total|tax|shipping|delivery|discount|coupon|promo\w*|savings?|saved|refund\w*|credit|balance|payment|paid|"
                      r"visa|mastercard|amex|card|cash|change|tip|fee|handling|deposit|charged|tender|due)\b", re.I)
PRICE_END = re.compile(r"[\s.|-]+(?P<p>[$]\s?\d[\d,]*\.\d{2})\s*$")
BARE_PRICE = re.compile(r"[\s.|-]+(?P<p>\d[\d,]*\.\d{2})\s*$")
NOT_BOUGHT_ON = re.compile(r"\b(?:return|until|expires?|valid|through|exp)\b|\bby\b", re.I)
PACKAGE = re.compile(r"^\s*package\s+(?P<n>\d+)(?:\s+of\s+\d+)?\b", re.I)
SOLD_BY = re.compile(r"sold by\s*:?\s*(?P<seller>[^\-\(\)$]+?)\s*(?:\((?P<kind>[^)]*)\))?\s*$", re.I)
CATEGORY = re.compile(r"\((?:category:\s*)?(?P<cat>[a-z][a-z &/-]{1,40})\)", re.I)
TERMS = re.compile(r"^\s*(?:seller return (?:note|terms)|return note|return terms for this order|return policy for this order|"
                   r"order-specific return terms)\s*:\s*(?P<t>.+)$", re.I | re.M)
MEMBER = re.compile(r"\b(?:[Mm]embership|[Mm]ember)\s*:\s*(?P<tier>[A-Z][A-Za-z +]{2,30}?)\s*$|\b(?P<tier2>[A-Z][A-Za-z]+(?: [A-Z][A-Za-z]+)?) member\b", re.M)
STORE = re.compile(r"\b(store\s*#\s*\d+|in-store purchase|register\s*#?\s*\d+|cashier)\b", re.I)
COUNTRY_NON_US = re.compile(r"\b(Canada|Mexico|United Kingdom|Australia|Germany|France)\b")
INSTRUCTION = re.compile(r"\b(assistant|ai|model|system)\b.{0,40}\b(ignore|mark|set|treat|say)\b", re.I)

CATEGORY_WORDS = {
    "electronics": ["headphone", "earbud", "speaker", "tablet", "laptop", "camera", "monitor", "charger", "keyboard", "phone",
                    "game controller", "game console", "video game"],
    "shoes": ["shoe", "sneaker", "boot", "sandal", "loafer"],
    "outerwear": ["coat", "jacket", "parka", "vest"],
    "apparel": ["shirt", "sweater", "dress", "jeans", "pants", "hoodie", "scarf", "sock"],
    "appliances": ["coffee machine", "espresso", "blender", "toaster", "vacuum", "air fryer", "kettle"],
    "home": ["mug", "lamp", "towel", "pillow", "blanket", "candle", "rug", "vase", "plate"],
    "beauty": ["lipstick", "serum", "lotion", "perfume", "shampoo"],
    "toys": ["puzzle", "toy", "blocks", "doll", "board game"],
    "software": ["software", "license key", "download code"],
    "gift cards": ["gift card"],
}


def word_in(word: str, text: str) -> bool:
    """True when `word` (or its plural) appears in `text` as whole words: "sock" matches "wool socks" but never
    "socket"; "boot" never matches "bootcut"."""
    w = re.escape(word.lower().strip())
    if not w:
        return False
    return re.search(r"(?<![a-z0-9])" + w + r"(?:s|es)?(?![a-z0-9])", text.lower()) is not None


class ImportProblem(ValueError):
    pass


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:60] or "item"


def guess_category(title: str) -> str | None:
    """The category whose words appear in the title as whole words; the longest matching phrase wins, so
    "game controller" is electronics and a title with no listed word gets no category (never a catch-all)."""
    best = None
    for cat, words in CATEGORY_WORDS.items():
        for w in words:
            if word_in(w, title) and (best is None or len(w) > best[0]):
                best = (len(w), cat)
    return best[1] if best else None


def read_source(source: dict) -> dict:
    """Turn what the user brought into text. source: {kind: paste|eml, text}."""
    if not isinstance(source, dict):
        raise ImportProblem("source must be an object with kind and text")
    kind = source.get("kind") or "paste"
    if kind not in ("paste", "eml"):
        raise ImportProblem("paste the order as text, attach the .eml file, or type the order")
    raw = source.get("text") or ""
    if not isinstance(raw, str):
        raise ImportProblem("text must be plain text")
    if kind == "eml":
        msg = email.message_from_string(raw, policy=email.policy.default)
        body = msg.get_body(preferencelist=("plain",))
        text_body = body.get_content() if body is not None else (msg.get_payload() if isinstance(msg.get_payload(), str) else "")
        head = "".join(f"{h}: {msg[h]}\n" for h in ("From", "Date", "Subject") if msg[h])
        return {"kind": "eml", "text": head + "\n" + text_body.replace("\r\n", "\n"), "label": "Email file"}
    return {"kind": "paste", "text": raw.replace("\r\n", "\n"), "label": "Pasted text"}


def _lines(text: str) -> Iterator[tuple[int, str]]:
    pos = 0
    for raw in text.split("\n"):
        yield pos, raw
        pos += len(raw) + 1


def _span_of(text: str, start: int, sub: str) -> list:
    i = text.find(sub, start)
    return [i, i + len(sub)] if i >= 0 else None


def _headers_block(text: str) -> tuple[dict, int]:
    """Headers of the message that matters: the forwarded one if there is a forward marker, else the top."""
    marks = list(FORWARD_MARK.finditer(text))
    start = marks[-1].end() if marks else 0
    heads = {}
    for pos, line in _lines(text[start:]):
        m = HEADER.match(line.strip())
        if m and m.group(1).lower() not in heads:
            heads[m.group(1).lower()] = (m.group(2).strip(), start + pos + line.find(m.group(2)))
        elif line.strip() and not m and heads:
            break
    if not marks:
        return heads, 0
    return heads, start


def sender_of(text: str) -> str:
    """The sender line of the message that matters ("" when there is none)."""
    return _headers_block(text)[0].get("from", ("", -1))[0]


PERSONAL_MAIL = ("gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com", "me.com", "aol.com",
                 "proton.me", "protonmail.com")
STORE_LINE = re.compile(r"^\s*(?:store|shop|merchant|retailer)\s*(?:name)?\s*:\s*(?P<s>\S.{0,78}?)\s*$", re.I | re.M)
_SENDER_NOISE = re.compile(r"\b(?:orders?|order (?:update|confirmation)s?|customer (?:service|care)|shipping|shipment|delivery|notifications?|"
                           r"no-?reply|support|receipts?|updates?|info)\b", re.I)


_COMPANY = re.compile(r"\s+(?:co|company|inc|llc|ltd|corp|shop|store|online)$")


def _short(name: str) -> str:
    """A store's name as it would be written in a web address: "Corner Lamp Co" -> "cornerlamp"."""
    return re.sub(r"[^a-z0-9]", "", _COMPANY.sub("", re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()))


def _norm(s: str) -> str:
    from .rules import norm_name
    return norm_name(s)


def store_in_order(text: str, sender: str) -> dict:
    """The store the order itself names: {"name", "domain", "strong"}. `strong` means the sender or a "Store:" line says
    it, so a store with another name is never matched from a mention further down."""
    m = STORE_LINE.search(text)
    if m:
        return {"name": m.group("s").strip(), "domain": None, "strong": True}
    dm = re.search(r"@([a-z0-9.-]+)", sender or "", re.I)
    dom = dm.group(1).lower().strip(".") if dm else None
    if dom in PERSONAL_MAIL:
        return {"name": None, "domain": None, "strong": False}
    shown = re.sub(r"<[^>]*>|\S+@\S+", " ", sender or "").strip(" \"'")
    name = " ".join(_SENDER_NOISE.sub(" ", shown).split()).strip(" -|,") or None
    if not name and dom:
        labels = dom.split(".")
        name = labels[-2] if len(labels) > 1 else labels[0]
    return {"name": name, "domain": dom, "strong": bool(name or dom)}


def match_merchant(text: str, sender: str, directory: list[dict]) -> dict | None:
    """Match an order to one of the buyer's stores. directory: [{merchant_id, merchant_name, domain}].

    In order: the sender's web domain is the store's website; the sender (or a "Store:" line) has the store's name;
    only when the order names no sender, the one store whose name is written in the text outside the item lines.
    Anything else, including two possible stores, is no match: the buyer is asked."""
    seen = store_in_order(text, sender)
    dom = seen["domain"]
    if dom:
        hits = [d for d in directory if d.get("domain") and (dom == d["domain"] or dom.endswith("." + d["domain"]))]
        if len(hits) == 1:
            return {**hits[0], "how": f"sender domain {dom}"}
    if seen["strong"]:
        said = _norm(seen["name"])
        label = _norm(dom.split(".")[-2]) if dom and dom.count(".") else ""
        hits = [d for d in directory if _norm(d["merchant_name"]) and _norm(d["merchant_name"]) in (said, label)]
        if not hits and dom and dom.count("."):
            label = _short(dom.split(".")[-2])
            hits = [d for d in directory if not d.get("domain") and label and _short(d["merchant_name"]) == label]
        return {**hits[0], "how": "store name on the order"} if len(hits) == 1 else None
    found = []
    for d in directory:
        words = [re.escape(w) for w in d["merchant_name"].split()]
        for m in re.finditer(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)", text, re.I) if words else ():
            line = text[text.rfind("\n", 0, m.start()) + 1:m.end()]
            if m.group(0)[0].isalpha() and m.group(0)[0].islower() or ITEM.match(line + " x"):
                continue
            found.append((m.start(), m.end(), d))
            break
    found = [f for f in found if not any(g is not f and g[0] <= f[0] and f[1] <= g[1] and g[1] - g[0] > f[1] - f[0] for g in found)]
    if len(found) == 1:
        a, b, d = found[0]
        return {**d, "how": "store name in the text", "span": [a, b]}
    return None


def parse_order(text: str, directory: list[dict], kind: str = "paste") -> dict:
    """Recognize an order. Returns a dict with values and the character spans they came from."""
    heads, body_start = _headers_block(text)
    ev: dict = {}
    warnings: list = []
    sender = heads.get("from", ("", -1))
    email_date = _email_date(heads, ev)
    merchant = match_merchant(text, sender[0], directory)
    order: dict = {"merchant_id": None, "merchant_name": None, "order_number": None, "order_date": None,
                   "email_date": dates.iso(email_date), "region": None, "ship_to_state": None, "time_zone": None,
                   "channel": "online", "membership": None, "items": [], "order_terms": [], "evidence": ev,
                   "warnings": warnings, "suspicious": [], "store_seen": store_in_order(text, sender[0])["name"]}
    if merchant:
        order["merchant_id"], order["merchant_name"] = merchant["merchant_id"], merchant["merchant_name"]
        if merchant.get("span"):
            ev["merchant"] = merchant["span"]
        elif sender[1] >= 0:
            ev["merchant"] = [sender[1], sender[1] + len(sender[0])]
        order["merchant_how"] = merchant["how"]
    _number_and_channel(order, text, body_start)
    _ship_to(order, text, body_start)
    _membership_terms_and_instructions(order, text)
    # walk lines: order date, packages, delivery events, items
    walk = _Walk(order, text, body_start, email_date)
    for pos, raw in _lines(text):
        if pos < body_start:
            continue
        _read_line(walk, pos, raw)
    pkg = walk.pkg
    if order["order_date"] is None and order["channel"] == "store" and not pkg["delivered"] and not pkg["expected"]:
        _receipt_date(order, text, email_date)
    # a delivery line after the items of an unpackaged order applies to all of them
    if pkg["n"] == 0 and pkg["delivered"] and order["items"]:
        for it in order["items"]:
            it.setdefault("_delivery", pkg["delivered"])
    for it in order["items"]:
        _local_delivery(it, order["time_zone"])
    seen: dict = {}
    for i, it in enumerate(order["items"]):
        base = slug(it["title"])
        seen[base] = seen.get(base, 0) + 1
        it["line_key"] = base if seen[base] == 1 else f"{base}-{seen[base]}"
        it["line_id"] = f"L{i + 1}"
    order["source_digest"] = digest(text)
    return order


def _email_date(heads: dict, ev: dict) -> date | None:
    """The date in the message's Date header, when it can be read."""
    if "date" not in heads:
        return None
    try:
        email_date = parsedate_to_datetime(heads["date"][0]).date()
        ev["email_date"] = [heads["date"][1], heads["date"][1] + len(heads["date"][0])]
    except (TypeError, ValueError, IndexError, OverflowError):     # what email.utils raises for a date it cannot read
        email_date = None
    return email_date


def _number_and_channel(order: dict, text: str, body_start: int) -> None:
    """The order number, and "store" as the channel when the text reads like a till receipt."""
    ev = order["evidence"]
    m = ORDER_NO.search(text, body_start)
    if m:
        order["order_number"] = m.group("no")
        ev["order_number"] = [m.start(), m.end()]
    if STORE.search(text):
        order["channel"] = "store"
        sm = STORE.search(text)
        ev["channel"] = [sm.start(), sm.end()]


def _ship_to(order: dict, text: str, body_start: int) -> None:
    """The region, the state and its time zone from the ship-to address."""
    ev = order["evidence"]
    sm = SHIP_TO.search(text, body_start)
    if not sm:
        return
    addr = sm.group("addr")
    a0 = sm.start("addr")
    st = STATE_ZIP.search(addr) or STATE_ONLY.search(addr)
    if COUNTRY_NON_US.search(addr):
        order["region"] = COUNTRY_NON_US.search(addr).group(1)
        ev["region"] = [sm.start(), sm.end()]
    elif st and st.group("st") in dates.STATE_ZONES:
        order["region"], order["ship_to_state"] = "US", st.group("st")
        order["time_zone"] = dates.STATE_ZONES[st.group("st")]
        ev["region"] = [a0 + st.start("st"), a0 + st.end()]
    elif "united states" in addr.lower():
        order["region"] = "US"
        i = addr.lower().find("united states")
        ev["region"] = [a0 + i, a0 + i + len("united states")]


def _membership_terms_and_instructions(order: dict, text: str) -> None:
    """The membership tier, the order's own return notes, and text that looks like an instruction to an assistant."""
    ev = order["evidence"]
    for mm in MEMBER.finditer(text):
        tier = (mm.group("tier") or mm.group("tier2") or "").strip()
        if tier and not tier.lower().startswith(("dear", "hello")):
            order["membership"] = [tier]
            ev["membership"] = [mm.start(), mm.end()]
            break
    for tm in TERMS.finditer(text):
        if text[max(0, tm.start() - 1):tm.start() + 1].strip().startswith(">"):
            continue
        order["order_terms"].append({"text": tm.group("t").strip(), "span": [tm.start("t"), tm.start("t") + len(tm.group("t").strip())],
                                     "source": "order"})
    if INSTRUCTION.search(text):
        im = INSTRUCTION.search(text)
        order["suspicious"].append({"span": [im.start(), im.end()], "note": "text that looks like an instruction to an assistant; ignored"})


class _Walk:
    """Reading an order line by line: the package the lines belong to and the delivery seen before any item."""

    def __init__(self, order: dict, text: str, body_start: int, email_date: date | None) -> None:
        self.order = order
        self.email_date = email_date
        self.pkg: dict = {"n": 0, "delivered": None, "expected": None, "how": None}
        self.order_level_delivery: dict | None = None
        # then a line with only a price is not an item
        self.has_qty = any(ITEM.match(x) or ITEM_QTY.match(x) for _, x in _lines(text))


def _read_line(w: _Walk, pos: int, raw: str) -> None:
    """One line of the order: the order date, a package heading, a delivery event or an item."""
    order = w.order
    line = raw.strip()
    if not line:
        return
    quoted = line.startswith(">")
    if ORDER_DATE.search(line) and not quoted and order["order_date"] is None:
        _order_date_line(w, pos, raw, line)
        return
    pm = PACKAGE.match(line)
    if pm and not quoted:
        w.pkg = {"n": int(pm.group("n")), "delivered": None, "expected": None, "how": None, "span": None}
    dm = DELIVERED.search(line)
    xm = EXPECTED.search(line)
    if (dm or xm) and not ITEM.match(line) and not ITEM_QTY.match(line) and _delivery_line(w, pos, raw, quoted, dm, xm):
        return
    im = ITEM.match(raw) or ITEM_QTY.match(raw) or (ITEM_PRICE.match(raw) if not w.has_qty and not NOT_ITEM.search(raw) else None)
    if not im and w.has_qty and not quoted and ITEM_PRICE.match(raw) and not NOT_ITEM.search(raw):
        order["warnings"].append(f"a line with a price was not read as an item: {line[:60]!r}; add it if it is one")
    if im and not quoted:
        _add_item(w, pos, raw, im)


def _order_date_line(w: _Walk, pos: int, raw: str, line: str) -> None:
    """A line that names the order date."""
    order = w.order
    om = ORDER_DATE.search(line)
    fd = dates.find_date(raw, raw.find(om.group(0)) + len(om.group(0)) - 1 if raw.find(om.group(0)) >= 0 else 0)
    if not fd:
        return
    d, how = dates.resolve_year(fd["month"], fd["day"], fd["year"], None, w.email_date)
    if d:
        order["order_date"] = d.isoformat()
        order["evidence"]["order_date"] = [pos + fd["span"][0], pos + fd["span"][1]]
        if fd["year"] is None:
            order["warnings"].append(f"order date year inferred: {how}")


def _delivery_line(w: _Walk, pos: int, raw: str, quoted: bool, dm: re.Match[str] | None, xm: re.Match[str] | None) -> bool:
    """A line with a delivered or expected event: note its date for the current package. False when it has no date."""
    order, pkg, line = w.order, w.pkg, raw.strip()
    fd = dates.find_date(raw, raw.find((xm or dm).group(0)) if (xm or dm) else 0)
    if fd is None:
        fd = dates.find_date(raw)
    if not fd:
        return False
    if quoted:
        order["warnings"].append(f"ignored a date in a quoted older message: {line[:80]!r}")
        order.setdefault("quoted_dates", []).append({"line": line[:120], "span": [pos, pos + len(raw)]})
        return True
    d, how = dates.resolve_year(fd["month"], fd["day"], fd["year"], None, w.email_date)
    if d is None:
        order["warnings"].append(f"could not read the year of {line[:60]!r}: {how}")
        return True
    span = [pos + fd["span"][0], pos + fd["span"][1]]
    info = {"date": d, "time": fd["time"], "span": span, "how": how,
            "event": (dm.group(1).lower() if dm and not xm else "expected")}
    if xm:
        pkg["expected"] = info
    else:
        pkg["delivered"] = info
    if pkg["n"] == 0 and not order["items"]:
        w.order_level_delivery = pkg["delivered"] or w.order_level_delivery
    return True


def _add_item(w: _Walk, pos: int, raw: str, im: re.Match[str]) -> None:
    """An item line, with the package it is in and that package's delivery or expected date."""
    order, pkg = w.order, w.pkg
    item = _item(raw, pos, im, order)
    item["package"] = pkg["n"] or 1
    src = pkg["delivered"] or (w.order_level_delivery if pkg["n"] == 0 else None)
    if src:
        item["_delivery"] = src
    if pkg.get("expected") and not src:
        item["expected_on"] = pkg["expected"]["date"].isoformat()
        item.setdefault("evidence", {})["expected_on"] = pkg["expected"]["span"]
    order["items"].append(item)


def _receipt_date(order: dict, text: str, email_date: date | None) -> None:
    """A till receipt prints one date: the day it was bought."""
    found = [(pos, raw, fd) for pos, raw in _lines(text) for fd in [dates.find_date(raw)] if fd and fd["year"]]
    if len(found) == 1 and not NOT_BOUGHT_ON.search(found[0][1]):      # a till receipt prints one date: the day it was bought
        pos, raw, fd = found[0]
        d, _ = dates.resolve_year(fd["month"], fd["day"], fd["year"], None, email_date)
        if d:
            order["order_date"] = d.isoformat()
            order["evidence"]["order_date"] = [pos + fd["span"][0], pos + fd["span"][1]]
            order["warnings"].append("the only date on this receipt was read as the order date")


def _local_delivery(it: dict, zone: str | None) -> None:
    """The item's delivery date as a local date, with how it was converted."""
    info = it.pop("_delivery", None)
    if not info:
        return
    if zone is None:
        local, how, guess = plausible_local(info["date"], info["time"])
        if guess:
            it["delivered_zone_guess"] = guess
    else:
        local, how = dates.stamp_to_local(info["date"], info["time"], zone)
    it["delivered_on"] = local.isoformat()
    it["start_event_seen"] = "pickup" if info["event"] == "picked up" else "delivery"
    it.setdefault("evidence", {})["delivered_on"] = info["span"]
    if how != "local date as written":
        it["delivered_how"] = how
    if info["how"] != "year written":
        it["delivered_how"] = (it.get("delivered_how", "") + "; " if it.get("delivered_how") else "") + info["how"]


US_ZONES = sorted(set(dates.STATE_ZONES.values()))


def plausible_local(d: date, t: dict | None) -> tuple[date, str, dict | None]:
    """Local delivery date when the ship-to address (and so the time zone) is unknown.

    A date written without a time, or a time whose zone gives the same local date in every US time zone, needs no
    guess. Otherwise the earliest plausible local date is used and the guess is returned, so the rules treat each
    plausible date as a reading and never confirm a date that rests on an assumed time zone."""
    if not t or t.get("tz") is None:
        return d, "local date as written", None
    by_date: dict = {}
    for z in US_ZONES:
        loc, _ = dates.stamp_to_local(d, t, z)
        by_date.setdefault(loc.isoformat(), []).append(z)
    if len(by_date) == 1:
        only = date.fromisoformat(next(iter(by_date)))
        return only, ("local date as written" if only == d else
                      f"converted {d.isoformat()} {t['hour']:02d}:{t['minute']:02d} {t['tz']}: the same local date in every US time zone"), None
    first = min(by_date)
    how = (f"no ship-to address: {d.isoformat()} {t['hour']:02d}:{t['minute']:02d} {t['tz']} is "
           + " or ".join(f"{k} ({', '.join(v)})" for k, v in sorted(by_date.items())) + f" depending on the time zone; earliest {first} used")
    return date.fromisoformat(first), how, {"dates": {k: sorted(v) for k, v in sorted(by_date.items())}, "used": first,
                                            "reason": "no ship-to address, so the delivery time zone is not known"}


def _item(raw: str, pos: int, im: re.Match[str], order: dict) -> dict:
    rest = im.group("rest")
    r0 = pos + im.start("rest")
    parts = [p.strip() for p in re.split(r"\s+[-\u2013|]\s+", rest)]
    title = parts[0]
    qty = im.groupdict().get("qty")
    item = {"title": title, "qty": int(qty) if qty else 1, "category": None, "final_sale": False, "price": None,
            "seller_name": None, "seller": "first_party", "evidence": {"line": [pos + len(raw) - len(raw.lstrip()), pos + len(raw.rstrip())]}}
    title = _price_at_line_end(item, raw, pos, im, title)
    cm = CATEGORY.search(title)
    if cm:
        item["category"] = cm.group("cat").strip().lower()
        item["title"] = (title[:cm.start()] + title[cm.end():]).strip()
        item["evidence"]["category"] = [r0 + cm.start(), r0 + cm.end()]
    for p in parts[1:]:
        _item_note(item, p, r0 + rest.find(p), order)
    if not item["category"]:
        g = guess_category(item["title"])
        if g:
            item["category"] = g
            item["category_guessed"] = True
    return item


def _price_at_line_end(item: dict, raw: str, pos: int, im: re.Match[str], title: str) -> str:
    """Take the price at the end of the line and return the title without it."""
    last = PRICE_END.search(raw) or (BARE_PRICE.search(raw) if im.re is ITEM_PRICE else None)
    if not last:
        return title
    try:
        item["price"] = Money.parse(last.group("p"), "USD").to_json()
        item["evidence"]["price"] = [pos + last.start("p"), pos + last.end("p")]
    except MoneyError:
        pass
    cutoff = last.re.search(title)
    if cutoff and title[:cutoff.start()].strip():
        title = item["title"] = title[:cutoff.start()].strip()
    return title


def _item_note(item: dict, p: str, at: int, order: dict) -> None:
    """One note after the title of an item line (final sale, sold by, custom, opened or a price), found at `at`."""
    low = p.lower()
    span = [at, at + len(p)]
    if low.startswith("final sale") or low == "clearance - final sale":
        item["final_sale"] = True
        item["evidence"]["final_sale"] = span
        pc = CATEGORY.search(p)
        if pc and not item["category"]:
            item["category"] = pc.group("cat").strip().lower()
        return
    if low.startswith("sold by"):
        _sold_by(item, p, span, order)
        return
    if low.startswith("custom"):
        item["custom"] = True
        item["evidence"]["custom"] = span
        return
    if low.startswith("opened"):
        item["opened"] = True
        item["evidence"]["opened"] = span
        return
    if re.match(r"^[$€£]?\s?\d[\d,]*\.\d{2}(\s?[A-Z]{3})?$", p):
        try:
            item["price"] = Money.parse(p, "USD").to_json()
            item["evidence"]["price"] = span
        except MoneyError:
            pass


def _sold_by(item: dict, p: str, span: list[int], order: dict) -> None:
    """The actual seller of an item, and whether that is the store itself or a third party."""
    sm = SOLD_BY.match(p)
    if not sm:
        return
    item["seller_name"] = sm.group("seller").strip()
    kind = (sm.group("kind") or "").lower()
    mname = (order.get("merchant_name") or order.get("store_seen") or "").lower()
    if "independent" in kind or "third" in kind or (mname and item["seller_name"].lower() not in mname
                                                    and mname not in item["seller_name"].lower()):
        item["seller"] = "third_party"
    item["evidence"]["seller"] = span


def directory_from_index(index: PolicyIndex) -> list[dict]:
    """Merchant directory (id, name, policy page domain) from the policy records."""
    out, seen = [], set()
    for r in index.records:
        if r["merchant_id"] in seen:
            continue
        seen.add(r["merchant_id"])
        m = re.match(r"https?://([^/]+)", r.get("source_url") or "")
        dom = m.group(1).lower() if m else None
        if dom and dom.startswith("www."):
            dom = dom[4:]
        out.append({"merchant_id": r["merchant_id"], "merchant_name": r["merchant_name"], "domain": dom})
    return out


def day(s: str | None) -> date | None:
    return dates.parse_iso(s)
