"""Scam Check: is this seller or message what it claims to be? Facts and the verdict rule, in code. No storage here.

Inputs of the verdict: the facts code checked (`gather`) and the form about what the message claims and asks
(form.py, filled by fixed rules and, when a model is on, added to by the model).

Words used below:
  own link        a link on a domain the buyer already knows (`known_domains`), on the claimed brand's real domain, or,
                  with no brand claimed, on any listed brand's real domain
  shaky link      a link code can show is off: a look-alike, a bare internet address, an address that mixes alphabets,
                  or (live lookups only) a domain registered in the last three years or not registered at all
  unverified link any other link that is not an own link; with no live lookup its age is unknown
  doubt           a shaky link, a short link that does not say where it goes, or a link the message points to that is
                  not in it

SCAM when any of these holds:
  1.  a link or the sender's address is a look-alike of a listed brand's real domain (always, whatever the form says),
  1b. it claims a listed brand and a link names that brand in its path but is on another site,
  2.  it claims a listed brand and asks, threatens or offers money, and a link is shaky; or the link is on another
      site and you are told to log in, pay or give details there or to fix a problem; or it was sent from a free
      mail address (a sender address that is merely not the brand's is a warning),
  3.  it asks you to send back a code,
  4.  it offers money (a prize, a job, returns, funds waiting) and gives a way in,
  4b. it promises a sum of money out of the blue,
  5.  it wants payment only by a hard-to-reverse method (gift card, crypto, wire, friends-and-family, an instant
      transfer app) and asks you to pay, offers money or names a problem,
  6.  it says you have a problem and gives a way in that is not an own link,
  7.  a bare internet address or (live) a domain registered in the last six months comes with a risky ask,
  8.  it claims a bank, delivery service or other service of a kind the buyer named, and it is not one of theirs,
  9.  it says the buyer approved something, and the caller's own record shows no approval.
Rules 4, 4b and 6 rest on reading the message, so each says SCAM only with doubt or a plain ask (send a code, a
hard-to-reverse payment, paying or moving off the channel to get money or fix a problem, bank or personal details for
an offer); otherwise the same reason says NOT_SURE.

LOOKS_REAL when none holds, no reason is a warning, and either every link is an own link and nothing asks you to act
outside those links, or nothing risky is asked and there is no link (or, live, every link is on a domain registered
over three years ago).
NOT_SURE otherwise: an unverified link, a short link, a risky ask from someone code cannot place.

LOOKS_REAL is then lowered to NOT_SURE, never the other way, when the form is not complete: the rules left a
sentence unread, the model did not answer or answered something else, a model entry had no quote in the message, or
the brand list is off or out of date.
"""
from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from typing import Any, Iterable

from counter.core.ids import now
from counter.core.model import ModelMalformed, ModelTimeout

from . import brands, domains, form as forms
from .live import Net

RULE_VERSION = "scamcheck-rules-2026.12.1"
VERDICTS = ("SCAM", "LOOKS_REAL", "NOT_SURE")
NEW_DOMAIN_DAYS = 180
ESTABLISHED_DAYS = 3 * 365
RISKY_ASKS = {"log_in", "pay", "card_or_bank_details", "personal_details", "send_code", "install_app", "call_number"}
HARD = set(forms.HARD_TO_REVERSE)
OFF_LINK = {"call_number", "move_app", "send_code", "card_or_bank_details", "personal_details", "install_app"}
ADVICE = {"SCAM": "Do not pay, log in or reply. Reach the company through a site or number you already know.",
          "NOT_SURE": "Do not act on this yet: check with the seller or company yourself, using a site or number you already know.",
          "LOOKS_REAL": "Nothing here points to a scam. Still open the site yourself rather than through a message when money is involved."}
OFFER_WORDS = {"prize_or_gift": "a prize", "job_or_task": "a job", "investment_or_returns": "easy profits",
               "money_waiting": "money waiting for you"}
THREAT_WORDS = {"account_locked": "your account is locked", "card_or_payment_problem": "your card or payment failed",
                "package_problem": "your parcel is stuck", "fine_debt_or_legal": "you owe a fine",
                "security_alert": "someone used your account"}
ASK_WORDS = {"log_in": "log in", "pay": "pay", "card_or_bank_details": "give card or bank details",
             "personal_details": "give your details", "send_code": "send a code", "install_app": "install an app",
             "call_number": "call a number", "move_app": "move to another channel", "open_link": "open a link", "reply": "reply"}
HOW_WORDS = {"digit_swap": "look-alike characters", "mixed_script": "letters of another alphabet",
             "letters_changed": "one or two letters changed", "brand_plus_word": "the brand's name inside a longer name",
             "brand_in_subdomain": "the brand's name in front of someone else's domain",
             "other_ending": "the brand's name on an ending it does not own"}
PAY_WORDS = {"gift_card": "gift card", "crypto": "crypto", "wire_transfer": "wire transfer",
             "friends_and_family": "friends-and-family transfer", "instant_transfer": "an instant transfer app"}


@lru_cache(maxsize=1)
def host_lists() -> dict:
    doc = json.loads((brands.DATA / "hosts.json").read_text(encoding="utf-8"))
    return {"shorteners": frozenset(s["domain"] for s in doc["shorteners"]), "freemail": frozenset(s["domain"] for s in doc["freemail"])}


# ---------------------------------------------------------------------------------------------- facts
def clean_domains(values: Iterable[Any] | None) -> frozenset:
    """The buyer's known domains, each reduced to its registrable form. Anything that is not a domain is left out."""
    out = set()
    for v in values or []:
        link = domains.read_link(v) if isinstance(v, str) else None
        if link and not link["ip"]:
            out.add(link["domain"])
    return frozenset(out)


def domain_facts(domain: str, host: str, known: frozenset, use_brands: bool, net: Net | None = None) -> dict:
    owner = brands.owner_of().get(domain) if use_brands else None
    f = {"domain": domains.to_unicode(domain), "host": domains.to_unicode(host), "owner": owner, "known": domain in known,
         "ip": domains.is_ip(domain), "mixed_script": brands.mixed_script(host),
         "lookalike": brands.check(host, known) if use_brands and not owner else None,
         "registered": None, "age_days": None, "age_status": "not looked up"}
    if net is not None and not (owner or f["known"] or f["ip"] or f["lookalike"]):
        got = net.age(domain)
        f["registered"], f["age_status"] = got.get("registered"), got.get("status", "unknown")
        if f["registered"]:
            f["age_days"] = (now().date() - date.fromisoformat(f["registered"])).days
    return f


def link_facts(found: list[dict], source: str, known: frozenset, use_brands: bool, net: Net | None = None) -> list[dict]:
    out = []
    for lk in found:
        item = {"url": lk["url"], "source": source if "index" not in lk else f"{source}[{lk['index']}]", "range": lk["range"],
                "shortened": lk["domain"] in host_lists()["shorteners"], "final": None, "why_unresolved": None}
        host, domain = lk["host"], lk["domain"]
        if item["shortened"]:
            got = net.unshorten(lk["norm"]) if net is not None else {"resolved": False, "why": "short links are not followed"}
            if got.get("resolved"):
                host, domain = got["host"], got["domain"]
            else:
                host = domain = None
                item["why_unresolved"] = got.get("why", "no answer")
        if domain:
            item["final"] = domain_facts(domain, host, known, use_brands, net)
            if domain == lk["domain"] and use_brands:      # brands named after the host ("/signin-ebay/...") on a site that is not theirs
                item["final"]["named"] = [b for b in brands.named_in(lk.get("path", "")) if b != item["final"]["owner"]]
        out.append(item)
    return out


def gather(text: str, sender: str | None, links: list, services: list, known: frozenset, use_brands: bool = True,
           net: Net | None = None) -> dict:
    """Everything code checks itself. `links` are extra links given beside the text (the address behind a button)."""
    lf = link_facts(domains.find(text), "message", known, use_brands, net)
    extra = []
    for i, raw in enumerate(links or []):
        link = domains.read_link(raw) if isinstance(raw, str) else None
        if link:
            extra.append({**link, "range": [0, len(raw)], "index": i})
    lf += link_facts(extra, "links", known, use_brands, net)
    sf = None
    addr = domains.sender_address(sender)
    if addr:
        sf = {**domain_facts(addr["domain"], addr["host"], known, use_brands), "range": addr["range"],
              "freemail": addr["domain"] in host_lists()["freemail"]}
    mine, unknown = set(), []
    for name in services or []:
        bid = brands.find_brand(name) if use_brands else None
        if bid:
            mine.add(bid)
        else:
            unknown.append(str(name)[:80])
    return {"links": lf, "sender": sf, "services": sorted(mine), "services_not_on_list": unknown, "brand_list_used": use_brands,
            "live_links": net is not None}


def shaky(f: dict) -> bool:
    if f.get("lookalike") or f.get("ip") or f.get("mixed_script") or f.get("age_status") == "not found":
        return True
    return f.get("age_days") is not None and f["age_days"] < ESTABLISHED_DAYS


# ---------------------------------------------------------------------------------------------- the verdict rule
class _Case:
    """One message laid out for the verdict rule: what the form read, the links sorted by whose they are, and the
    reasons found so far, in the order the rules add them."""

    def __init__(self, facts: dict[str, Any], form: dict[str, Any], approval_on_record: bool | None, text_len: int) -> None:
        self.facts, self.form, self.approval_on_record, self.text_len = facts, form, approval_on_record, text_len
        self.asks: dict[str, list] = {k: v for k, v in form["asks"].items()}
        self.offer, self.threat = form["offer"], form["threat"]
        self.hard: dict[str, list] = {k: v for k, v in form["pay_how"].items() if k in HARD}
        # "PayPal friends and family" names a payment service and still cannot be reversed
        self.reversible = [k for k in form["pay_how"] if k not in HARD and not (k == "payment_service" and "friends_and_family" in self.hard)]
        self.claim = form["claimed_sender"]
        self.claimed: str | None = self.claim["brand"] if self.claim and facts["brand_list_used"] else None
        self.reasons: list[dict] = []
        self.links: list[dict] = facts["links"]
        self.finals = [(lk, lk["final"]) for lk in self.links if lk["final"]]
        self.unresolved = [lk for lk in self.links if lk["shortened"] and not lk["final"]]
        self.missing = "open_link" in self.asks and not self.links
        self.has_link = bool(self.links or self.missing)
        self.sender: dict | None = facts["sender"]
        self._sort_links()
        self._read_asks()

    def _sort_links(self) -> None:
        self.all_links_own = bool(self.links) and not self.unresolved and all(self.own(f) for _, f in self.finals)
        self.others = [(lk, f) for lk, f in self.finals if not self.own(f)]
        self.shaky_links = [(lk, f) for lk, f in self.others if shaky(f)]
        self.unverified = [(lk, f) for lk, f in self.others if not shaky(f) and not f["owner"] and f["age_days"] is None]
        self.doubt = bool(self.shaky_links or self.unresolved or self.missing)

    def _read_asks(self) -> None:
        asks, offer, threat = self.asks, self.offer, self.threat
        self.acts = bool(set(asks) - {"reply"}) or bool(threat) or bool(offer)
        if "log_in" in asks and not self.has_link and not threat and not offer:
            asks.pop("log_in")              # "log in to see it" with no link and no problem gives no way in
        self.ask_set = ask_set = set(asks)
        self.way_in = (self.has_link and not self.all_links_own) or bool(ask_set & (OFF_LINK | {"pay"})) or \
            ("reply" in ask_set and bool(threat or offer))
        only_own = bool(self.finals) and not self.unresolved and all(self.own(f) for _, f in self.finals)
        self.hard_only = bool(self.hard) and not self.reversible
        plain = "send_code" in ask_set or self.hard_only or \
            ((("pay" in ask_set and not only_own) or "move_app" in ask_set) and bool(offer or threat)) or \
            (bool(offer) and bool(ask_set & {"card_or_bank_details", "personal_details"})) or \
            (bool(offer) and bool(self.form["promises_money"]) and bool(ask_set))
        self.read_level = "scam" if self.doubt or plain else "warn"

    def add(self, code: str, line: str, level: str = "scam", at: Iterable = (), **data: Any) -> None:
        self.reasons.append({"code": code, "level": level, "line": line, "at": [list(x) for x in at], **data})

    def words(self, key: str) -> list[tuple]:                       # where the form read an entry
        return [("message", r) for r in self.asks.get(key, [])]

    @staticmethod
    def spot(entry: dict | None) -> list[tuple]:
        return [(entry["source"], entry["range"])] if entry else []

    def own(self, f: dict) -> bool:
        return bool(f["known"] or (f["owner"] == self.claimed if self.claimed else f["owner"]))

    @staticmethod
    def at_link(lk: dict) -> list[tuple]:
        return [(lk["source"], lk["range"])]

    def lookalike(self) -> None:
        """1. look-alike of a listed brand: always a scam"""
        sender = self.sender
        for where, f in [(self.at_link(lk), f) for lk, f in self.finals] + ([([("sender", sender["range"])], sender)] if sender else []):
            la = f.get("lookalike")
            if la:
                self.add("lookalike", f"{la['fake']} is not {la['real']}: {HOW_WORDS[la['how']]}", at=where, **la)
                break

    def disguised(self) -> None:
        """1b. a link that names the claimed brand in its path, on a site that is not the brand's"""
        claimed = self.claimed
        if not (claimed and not self.reasons):
            return
        for lk, f in self.others:
            if claimed in (f.get("named") or []):
                self.add("disguised", f"The link names {brands.name_of(claimed)} but goes to {f['domain']}",
                         at=self.at_link(lk) + self.spot(self.claim), brand=claimed, link=f["domain"], real=brands.main_domain(claimed))
                break

    def claimed_brand(self) -> None:
        """2. claims a listed brand, but the link or the address is not the brand's"""
        claimed, sender, claim = self.claimed, self.sender, self.claim
        if claimed and not self.acts and not self.reasons and sender and not self.own(sender):
            self.add("sender_other", f"Says {brands.name_of(claimed)}, sent from {sender['domain']}", level="warn",
                     at=self.spot(claim) + [("sender", sender["range"])], brand=claimed, link=sender["domain"], real=brands.main_domain(claimed))
        if not (claimed and self.acts and not self.reasons):
            return
        name, real = brands.name_of(claimed), brands.main_domain(claimed)
        elsewhere = [(lk, f) for lk, f in self.others if f["owner"] != "whatsapp"]
        hands_over = bool(self.threat) or bool(self.ask_set & {"log_in", "pay", "card_or_bank_details", "personal_details"})
        if any(shaky(f) for _, f in elsewhere):
            lk, f = next((lk, f) for lk, f in elsewhere if shaky(f))
            self.add("mismatch", f"Says {name}, link goes to {f['domain']}", at=self.spot(claim) + self.at_link(lk), brand=claimed,
                     link=f["domain"], real=real)
            return
        if sender and not self.own(sender) and sender.get("freemail"):
            self.add("sender_mismatch", f"Says {name}, sent from a free mail address at {sender['domain']}",
                     at=self.spot(claim) + [("sender", sender["range"])], brand=claimed, link=sender["domain"], real=real)
            return
        if elsewhere:
            lk, f = elsewhere[0]
            self.add("mismatch" if hands_over else "other_site",
                     f"Says {name}, link goes to {f['domain']}" if hands_over else f"Link goes to {f['domain']}, not {real}",
                     level="scam" if hands_over else "warn", at=self.spot(claim) + self.at_link(lk), brand=claimed, link=f["domain"], real=real)
            return
        if sender and not self.own(sender):
            self.add("sender_other", f"Says {name}, sent from {sender['domain']}", level="warn",
                     at=self.spot(claim) + [("sender", sender["range"])], brand=claimed, link=sender["domain"], real=real)

    def code_and_bait(self) -> None:
        ask_set, offer = self.ask_set, self.offer
        # 3. asks you to send back a code
        if "send_code" in ask_set:
            self.add("code", "Asks you to send a code", at=self.words("send_code"))
        # 4. money offered, with a way in
        if offer and self.way_in:
            how = sorted(ask_set & {"move_app", "pay", "open_link", "reply", "log_in", "personal_details", "call_number"})
            self.add("bait", f"Offers {OFFER_WORDS[offer['kind']]}, asks you to {ASK_WORDS[how[0]] if how else 'act'}", level=self.read_level,
                     at=self.spot(offer) + (self.words(how[0]) if how else []), offer=offer["kind"])
        # 4b. a promise of a sum of money out of the blue
        elif offer and self.form["promises_money"] and not self.all_links_own:
            self.add("bait", f"Promises {OFFER_WORDS[offer['kind']]} out of the blue", level=self.read_level,
                     at=self.spot(offer) + self.spot(self.form["promises_money"]), offer=offer["kind"])

    def payment_and_problem(self) -> None:
        ask_set, offer, threat, hard = self.ask_set, self.offer, self.threat, self.hard
        # 5. a hard-to-reverse payment
        if hard and ("pay" in ask_set or offer or threat):
            first = sorted(hard)[0]
            self.add("hard_to_reverse", f"Wants payment by {PAY_WORDS[first]}" + ("" if self.hard_only else ", among other ways"),
                     level="scam" if self.hard_only else "warn", at=[("message", r) for r in hard[first]], pay_how=sorted(hard))
        # 6. a problem to fix, with a way in that is not an own link
        acting = ask_set & (RISKY_ASKS | {"open_link"})
        if threat and acting and self.way_in:
            first = sorted(acting)[0]
            self.add("threat", f"Says {THREAT_WORDS[threat['kind']]}, asks you to {ASK_WORDS[first]}", level=self.read_level,
                     at=self.spot(threat) + self.words(first), threat=threat["kind"])

    def new_domain(self) -> None:
        """7. a risky ask through a bare internet address or a brand-new domain"""
        ask_set = self.ask_set
        new = [(lk, f) for lk, f in self.others if f["ip"] or (f["age_days"] is not None and f["age_days"] < NEW_DOMAIN_DAYS)]
        if new and (ask_set & RISKY_ASKS or ("open_link" in ask_set and (self.threat or self.offer))):
            lk, f = new[0]
            self.add("new_domain",
                     f"{f['domain']} is a bare internet address" if f["ip"] else f"{f['domain']} was registered {f['age_days']} days ago",
                     at=self.at_link(lk), domain=f["domain"], age_days=f["age_days"])

    def not_yours(self) -> bool | None:
        """8. a service of a kind the buyer named, and not one of theirs. Says whether the buyer uses the claimed brand."""
        claimed, facts = self.claimed, self.facts
        uses = None
        if claimed and facts["services"]:
            kinds = {(brands.by_id(b) or {}).get("kind") for b in facts["services"]}
            if (brands.by_id(claimed) or {}).get("kind") in kinds:
                uses = claimed in facts["services"]
        if uses is False and (self.ask_set or self.threat):
            self.add("not_yours", f"You do not use {brands.name_of(claimed)}", at=self.spot(self.claim), brand=claimed)
        return uses

    def approval(self) -> None:
        """9. a claimed approval: only the caller's own record counts, never the message's word for it"""
        if not (self.form["claims_approval"] and self.approval_on_record is not True):
            return
        at = [("message", r) for r in self.form["claims_approval"][:1]]
        if self.approval_on_record is False:
            self.add("no_approval", "Says you approved this; your record shows no approval", at=at)
        else:
            self.add("approval_claimed", "Says you approved this; an approval counts only when it is on your own record", level="warn", at=at)

    def off_links(self) -> None:
        # links code can show are off, or cannot place, never count as "nothing risky"
        for lk, f in self.shaky_links[:1]:
            line = f"{f['domain']} is a bare internet address" if f["ip"] else \
                f"{f['domain']} mixes alphabets in its name" if f["mixed_script"] else \
                f"{f['domain']} is not a registered domain" if f["age_status"] == "not found" else \
                f"{f['domain']} was registered {f['age_days']} days ago"
            self.add("odd_address", line, level="warn", at=self.at_link(lk), domain=f["domain"])
        for lk, f in self.unverified[:1]:
            self.add("unverified_link", f"Cannot tell who runs {f['domain']}: not a listed brand, not a domain you know", level="warn",
                     at=self.at_link(lk), domain=f["domain"])
        for lk in self.unresolved[:1]:
            self.add("short_link", "A short link hides where it goes", level="warn", at=self.at_link(lk), why=lk["why_unresolved"])
        if self.missing:
            self.add("no_link", "Points to a link that is not in the message", level="warn", at=self.words("open_link"))

    def urgency(self) -> None:
        form, ask_set = self.form, self.ask_set
        if form["urgency"] and (ask_set & RISKY_ASKS or self.threat or self.offer) and not self.all_links_own:
            self.add("urgency", "Pushes you to act fast", level="warn", at=[("message", r) for r in form["urgency"][:1]])

    def without_a_scam_reason(self) -> str:
        """LOOKS_REAL or NOT_SURE, with the reason for it, when no reason says scam."""
        ask_set, finals, claimed = self.ask_set, self.finals, self.claimed
        quiet = not (ask_set & RISKY_ASKS) and not self.threat and "move_app" not in ask_set and not (self.offer and ask_set - {"reply"})
        warned = any(r["level"] == "warn" for r in self.reasons)
        if self.all_links_own and not self.hard and not (ask_set & OFF_LINK) and not warned:
            who = "a site you know" if all(f["known"] for _, f in finals) else \
                f"{brands.name_of(claimed)}'s real site" if claimed else "the real site of a listed brand"
            self.add("own_domain", f"Every link is on {who}", level="ok", at=[x for lk, _ in finals for x in self.at_link(lk)])
            return "LOOKS_REAL"
        if quiet and not warned and not self.unresolved and not self.missing and \
                all(self.own(f) or (f["age_days"] or 0) >= ESTABLISHED_DAYS for _, f in finals):
            self.add("nothing_asked", "Nothing risky is asked" if self.links else "No link, and nothing risky is asked", level="ok",
                     at=[("message", [0, self.text_len])] if self.text_len else [])
            return "LOOKS_REAL"
        if not warned:
            what = sorted(ask_set & RISKY_ASKS) or sorted(ask_set)
            self.add("unsure", f"Asks you to {ASK_WORDS[what[0]] if what else 'act'}; cannot confirm who sent it", level="warn",
                     at=self.words(what[0]) if what else [])
        return "NOT_SURE"


def decide(facts: dict[str, Any], form: dict[str, Any], approval_on_record: bool | None = None, text_len: int = 0) -> dict[str, Any]:
    case = _Case(facts, form, approval_on_record, text_len)
    case.lookalike()
    case.disguised()
    case.claimed_brand()
    case.code_and_bait()
    case.payment_and_problem()
    case.new_domain()
    uses = case.not_yours()
    case.approval()
    scam = any(r["level"] == "scam" for r in case.reasons)
    if not scam:
        case.off_links()
    case.urgency()
    verdict = "SCAM" if scam else case.without_a_scam_reason()
    return {"verdict": verdict, "reasons": case.reasons, "uses_this_service": uses, "claimed_brand": case.claimed}


def cap(decision: dict, form: dict, model_error: str | None, brand_list_used: bool) -> dict:
    """An incomplete form can lower LOOKS_REAL to NOT_SURE. It never raises a verdict and never clears a SCAM."""
    gaps = []
    for u in form["unread"][:3]:
        gaps.append({"code": "unread", "level": "warn", "line": "The rules could not read part of this message: " + u["why"],
                     "at": [["message", u["range"]]]})
    if model_error:
        gaps.append({"code": "model_" + model_error, "level": "warn", "at": [],
                     "line": "The model did not answer in time; only the fixed rules read this message" if model_error == "timeout"
                     else "The model's reply was not the form asked for; only the fixed rules read this message"})
    if form["dropped"]:
        gaps.append({"code": "model_unquoted", "level": "warn", "at": [],
                     "line": "The model reported something without the words that show it; that part is not counted"})
    if not brand_list_used:
        gaps.append({"code": "brand_list_off", "level": "warn", "at": [],
                     "line": "The brand list is off or out of date, so links were not compared with real brand domains"})
    if not gaps or decision["verdict"] == "SCAM":
        return decision
    reasons = [r for r in decision["reasons"] if r["level"] != "ok"] + gaps
    return {**decision, "verdict": "NOT_SURE", "reasons": reasons}


def check(text: str, sender: str | None = None, links: Iterable[Any] = (), services: Iterable[Any] = (),
          known_domains: Iterable[Any] = (), approval_on_record: bool | None = None,
          reader: Any = None, use_brands: bool = True, net: Net | None = None) -> dict:
    """One message in, a verdict with its reasons out. `reader` is the optional model (core/reader.py); `net` the
    optional live lookups (live.py). Neither can change a fact code checked."""
    known = clean_domains(known_domains)
    facts = gather(text, sender, list(links or []), list(services or []), known, use_brands, net)
    link_ranges = [tuple(lk["range"]) for lk in facts["links"] if lk["source"] == "message"]
    form = forms.by_rules(text, link_ranges, sender)
    model = {"used": False, "name": None, "error": None}
    if reader is not None:
        model.update(used=True, name=str(getattr(reader, "name", type(reader).__name__))[:80])
        try:
            form = forms.by_model(reader, text, sender, form)
        except ModelTimeout:
            model["error"] = "timeout"
        except ModelMalformed:
            model["error"] = "malformed"
        if model["error"]:
            form["filled_by"] = "rules_after_model_failure"
    if not use_brands and form["claimed_sender"]:
        form["claimed_sender"] = {**form["claimed_sender"], "brand": None}
    decision = cap(decide(facts, form, approval_on_record, len(text)), form, model["error"], use_brands)
    return {"verdict": decision["verdict"], "reasons": decision["reasons"], "advice": ADVICE[decision["verdict"]],
            "facts": {**facts, "claimed_brand": decision["claimed_brand"], "uses_this_service": decision["uses_this_service"],
                      "known_domains": sorted(known)},
            "form": form, "model": {**model, "dropped": form["dropped"], "ignored_keys": form["ignored_keys"]},
            "ignored_instructions": forms.instructions_in(text)}
