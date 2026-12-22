"""US drug labels: the warning and interaction sentences a medicine answer rests on.

Nothing is looked up by default. The buyer pastes the label's warnings (`from_input`), or, with the environment
variable COUNTER_LIVE_LABELS=1, the label is read from openFDA's public drug-label interface (`lookup`), which gets
the drug's ingredient names and nothing else. Only the parts that matter are kept: names, drug classes, and the
warning and interaction sections. Each request made is reported to `log` (core/weblog.py), so the service can write it
down for the workspace it was made for.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterable, Optional

from .. import config

API = "https://api.fda.gov/drug/label.json"
LIVE_ENV = config.LIVE_LABELS
SECTIONS = ("boxed_warning", "do_not_use", "ask_doctor", "ask_doctor_or_pharmacist", "stop_use", "warnings",
            "warnings_and_cautions", "precautions", "drug_interactions", "contraindications")
ABOUT = ("indications_and_usage", "description", "clinical_pharmacology", "mechanism_of_action", "purpose")
CLASS_KEYS = ("pharm_class_epc", "pharm_class_moa", "pharm_class_cs", "pharm_class_pe")
ORDER = ("drug_interactions", "do_not_use", "ask_doctor_or_pharmacist", "ask_doctor", "contraindications",
         "boxed_warning", "warnings", "warnings_and_cautions", "precautions", "stop_use")
MAX_TEXT = 60000
TRIES = 3
RETRY_WAIT = 2.0
TIMEOUT = 30
OPENER = None          # tests put a stand-in here; None means urllib.request.urlopen


class LabelSourceDown(RuntimeError):
    """The label interface did not answer. The caller says "not sure"."""


def live() -> bool:
    return config.live_labels()


def base(name: Any) -> str:
    """The drug's own name without its salt: 'diphenhydramine hydrochloride' -> 'diphenhydramine'."""
    words = re.findall(r"[a-z0-9\-]+", str(name or "").lower())
    return words[0] if words else ""


def _texts(v: Any) -> list:
    if isinstance(v, str):
        return [v] if v.strip() else []
    return [str(x) for x in v if isinstance(x, str) and x.strip()] if isinstance(v, list) else []


def from_input(given: Any, what: str = "the label text you pasted") -> dict | None:
    """A label the buyer pasted: plain text, or {"text" | "sections", "url", "generic_name", "brand_name", "pharm_class"}.
    None when it holds no words."""
    if isinstance(given, str):
        given = {"text": given}
    if not isinstance(given, dict):
        return None
    sections = {str(k): v for k, v in (given.get("sections") or {}).items() if isinstance(v, str) and v.strip()} \
        if isinstance(given.get("sections"), dict) else {}
    if isinstance(given.get("text"), str) and given["text"].strip():
        sections["label_text"] = given["text"]
    if not sections:
        return None
    url = given.get("url") if isinstance(given.get("url"), str) else None
    return {"origin": "pasted", "described_as": what, "url": url, "set_id": None, "effective_time": None,
            "generic_name": _texts(given.get("generic_name")), "brand_name": _texts(given.get("brand_name")),
            "pharm_class": _texts(given.get("pharm_class")), "sections": sections}


def _get(params: dict, log: Optional[Callable[..., Any]] = None, what_for: str = "the US label of a medicine") -> list:
    """`log`, when given, is called once for every request made: fn(method, url, what_for, answer, started, why)."""
    url = API + "?" + urllib.parse.urlencode(params)
    opener = OPENER or urllib.request.urlopen
    for attempt in range(TRIES):
        started, answer, why = time.monotonic(), None, "no answer"
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "counter-photocheck"})
            with opener(req, timeout=TIMEOUT) as r:
                answer = f"HTTP {getattr(r, 'status', None) or 200}"
                doc = json.loads(r.read(2000000).decode("utf-8", "replace"))
            return doc.get("results", []) if isinstance(doc, dict) else []
        except urllib.error.HTTPError as e:
            answer = f"HTTP {e.code}"
            if e.code == 404:          # the interface answers 404 for "no label matches"
                return []
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            why = f"no answer ({type(e).__name__})" if answer is None else why
        finally:
            if log:
                log("GET", url, what_for, answer, started, why)
        if attempt < TRIES - 1 and RETRY_WAIT:
            time.sleep(RETRY_WAIT * (2 ** attempt))
    raise LabelSourceDown("the drug-label interface did not answer")


def _slim(rec: dict, wanted: Iterable[str]) -> dict:
    o = rec.get("openfda", {})
    return {"set_id": rec.get("set_id"), "effective_time": rec.get("effective_time"),
            "generic_name": o.get("generic_name", []), "brand_name": o.get("brand_name", []),
            "product_type": o.get("product_type", []),
            "pharm_class": sum((o.get(k, []) for k in CLASS_KEYS), []),
            "sections": {s: " ".join(rec[s]) for s in wanted if rec.get(s)},
            "url": f"https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid={rec.get('set_id')}"}


def same_set(rec: dict, ingredients: Iterable[str]) -> bool:
    """The label's generic name lists exactly these drugs (in any order, salts aside)."""
    want = {base(i) for i in ingredients}
    for g in rec.get("openfda", {}).get("generic_name", []):
        got = {base(p) for p in re.split(r",| and ", g.lower()) if p.strip()}
        if got == want:
            return True
    return False


def lookup(ingredients: Iterable[str], about: bool = False, log: Optional[Callable[..., Any]] = None) -> dict | None:
    """The current labels whose active ingredients are exactly these: the newest over-the-counter label and the newest
    prescription label (their warnings differ a lot); drug classes from every matching label. With about=True, the
    sections that say what the drug is. None when there is no such label. Raises LabelSourceDown."""
    ingredients = [i for i in ingredients if base(i)]
    if not ingredients:
        return None
    q = " AND ".join(f'openfda.generic_name:"{base(i)}"' for i in ingredients)
    wanted = ABOUT if about else SECTIONS
    what_for = "what a medicine you take is, from its US label" if about else "the warnings on a medicine's US label"
    recs = [r for r in _get({"search": q, "limit": 50}, log, what_for) if isinstance(r, dict) and same_set(r, ingredients)]
    recs = [r for r in recs if any(r.get(s) for s in wanted)]
    classes = sorted({c for r in recs for k in CLASS_KEYS for c in r.get("openfda", {}).get(k, [])})
    recs.sort(key=lambda r: (r.get("effective_time", ""), sum(len(" ".join(r.get(s, []))) for s in wanted)), reverse=True)
    picked = []
    for kind in ("HUMAN OTC DRUG", "HUMAN PRESCRIPTION DRUG"):
        r = next((r for r in recs if kind in r.get("openfda", {}).get("product_type", [])), None)
        if r:
            picked.append(_slim(r, wanted))
    if not picked and recs:
        picked.append(_slim(recs[0], wanted))
    if not picked:
        return None
    out = {**picked[0], "labels": picked, "origin": "openfda",
           "pharm_class": sorted({c for p in picked for c in p["pharm_class"]} | set(classes)),
           "generic_name": sorted({g for p in picked for g in p["generic_name"]}),
           "brand_name": sorted({b for p in picked for b in p["brand_name"]})}
    out.pop("sections")
    return out


def parts(lab: dict) -> list:
    return lab.get("labels") or [lab]


def text(lab: dict) -> str:
    """All warning text, interactions first (the part most likely to name another medicine)."""
    out = []
    for p in parts(lab):
        secs = p.get("sections", {})
        out += [secs[k] for k in ORDER if k in secs] + [v for k, v in secs.items() if k not in ORDER]
    return " ".join(out)


def about_text(lab: dict) -> str:
    return " ".join(v for p in parts(lab) for v in p.get("sections", {}).values())


def part_with(lab: dict, quote_norm: str, norm: Callable[[Any], str]) -> dict:
    """The label (of the one or two picked) whose text holds the quote."""
    for p in parts(lab):
        if quote_norm in norm(" ".join(p.get("sections", {}).values())):
            return p
    return lab
