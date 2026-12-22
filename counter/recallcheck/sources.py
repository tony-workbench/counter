"""Official recall sources: what each one covers, the layout of its notices, and the optional live adapters.

By default Recall Check compares a label with the notices the buyer entered (notices.py); no request leaves the
machine. `normalize` turns a record in the layout of the CPSC, NHTSA or openFDA interface into the one notice shape
engine.py reads, for entered notices and for live answers alike.

COUNTER_LIVE_RECALLS=1 turns on the live adapters, which query the official interfaces instead. A live source whose terms
nobody reviewed (LIVE_REVIEWS) is labelled "unreviewed source" and sends no alert. Each request made is reported to
`log` (core/weblog.py), so the service can write it down for the workspace it was made for.

Consumer products belong to CPSC; vehicles to NHTSA by make, model and year (model level only; a specific vehicle's
open recalls are in NHTSA's official VIN lookup); child car seats to NHTSA by their own product identifier; food and
drugs to the openFDA enforcement interfaces, which are background only and never used for alerts.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

from .. import config
from ..core.ids import digest, now, now_iso

SEAT_YEARS_BACK = 6   # model years searched for a child seat whose manufacture date is missing or unreadable

TIMEOUT_S = 15
MAX_ANSWER_BYTES = 5_000_000    # the most that is read of one answer; a longer one counts as no answer
OPENER = None          # tests put a stand-in here; None means urllib.request.urlopen

# "role": a primary source can raise an alert for a saved item; a background source never does.
REGISTRY = {
    "cpsc_recalls": {
        "title": "CPSC Recalls REST service (consumer products)",
        "endpoint": "https://www.saferproducts.gov/RestWebServices/Recall",
        "official_portal": "https://www.cpsc.gov/Recalls",
        "coverage": "US consumer products under CPSC jurisdiction, including children's products; not vehicles, food, drugs, cosmetics, medical devices, boats or firearms",
        "permitted_use": "official_notice", "max_age_days": 30, "role": "primary",
    },
    "nhtsa_recalls": {
        "title": "NHTSA recalls by vehicle (make, model, model year), including child seats",
        "endpoint": "https://api.nhtsa.gov/recalls/recallsByVehicle",
        "official_portal": "https://www.nhtsa.gov/recalls",
        "coverage": "US vehicle and child-seat recall campaigns at make, model and model-year level; never a specific vehicle (VIN)",
        "permitted_use": "official_notice", "max_age_days": 30, "role": "primary",
    },
    "openfda_food_enforcement": {
        "title": "openFDA food enforcement reports",
        "endpoint": "https://api.fda.gov/food/enforcement.json",
        "official_portal": "https://www.fda.gov/safety/recalls-market-withdrawals-safety-alerts",
        "coverage": "FDA-regulated food enforcement reports (not USDA-FSIS meat, poultry and egg products)",
        "permitted_use": "public_record", "max_age_days": 30, "role": "background",
    },
    "openfda_drug_enforcement": {
        "title": "openFDA drug enforcement reports",
        "endpoint": "https://api.fda.gov/drug/enforcement.json",
        "official_portal": "https://www.fda.gov/drugs/drug-safety-and-availability/drug-recalls",
        "coverage": "FDA drug enforcement reports",
        "permitted_use": "public_record", "max_age_days": 30, "role": "background",
    },
}

REFERRALS = {
    "vin_lookup": {"name": "NHTSA's recall search", "title": "NHTSA official VIN lookup (a specific vehicle's open recalls)", "url": "https://www.nhtsa.gov/recalls"},
    "fda_recalls": {"name": "FDA's recall page", "title": "FDA recalls, market withdrawals and safety alerts (official public channel)",
                    "url": "https://www.fda.gov/safety/recalls-market-withdrawals-safety-alerts"},
    "fsis_recalls": {"name": "USDA's recall page", "title": "USDA FSIS recalls (meat, poultry and egg products)", "url": "https://www.fsis.usda.gov/recalls"},
    "nhtsa_car_seats": {"name": "NHTSA's recall search", "title": "NHTSA recalls search (car seats by brand, model and manufacture date)", "url": "https://www.nhtsa.gov/recalls"},
    "cpsc_recalls_page": {"name": "CPSC's recall page", "title": "CPSC recalls (official notice pages)", "url": "https://www.cpsc.gov/Recalls"},
    "fda_drug_recalls": {"name": "FDA's drug recall page", "title": "FDA drug recalls", "url": "https://www.fda.gov/drugs/drug-safety-and-availability/drug-recalls"},
}

# Reviews of the live sources' terms (license, coverage, update and retraction processes). A live source may raise
# alerts only once an operator records a review here, for example:
#   "cpsc_recalls": {"reviewed_by": "...", "reviewed_on": "YYYY-MM-DD", "license": True, "coverage": True,
#                    "updates": True, "retractions": True, "note": "..."}
# Without a review a live source's results are labelled "unreviewed source" and no alert is sent from it.
LIVE_REVIEWS: dict = {}
REVIEW_CHECKS = ("license", "coverage", "updates", "retractions")
UNREVIEWED_LABEL = "unreviewed source"
ENTERED_COVERAGE = "only the notices entered in your workspace"
BACKGROUND_NOTE = "Background search only: enforcement reports are never used for alerts or recall lifecycle tracking."


class SourceUnavailable(RuntimeError):
    """The source could not answer (network, HTTP error, bad JSON, injected failure, or a query it cannot run)."""


def live_enabled() -> bool:
    return config.live_recalls()


def injected_failures() -> set:
    """COUNTER_RECALL_FAIL=cpsc_recalls,nhtsa_recalls simulates a dead source."""
    return config.recall_failures()


# ---------------------------------------------------------------- URL builders (the real query parameters)

def cpsc_url(params: dict) -> str:
    """CPSC Recalls REST: format=json plus any of RecallNumber, RecallDateStart, RecallDateEnd, LastPublishDateStart,
    LastPublishDateEnd, RecallTitle, ProductName, ProductType, ProductModel, Manufacturer, UPC, Hazard, Remedy..."""
    q = {"format": "json"}
    q.update({k: v for k, v in params.items() if v})
    return REGISTRY["cpsc_recalls"]["endpoint"] + "?" + urllib.parse.urlencode(q)


def nhtsa_url(make: str, model: str, model_year: str) -> str:
    return REGISTRY["nhtsa_recalls"]["endpoint"] + "?" + urllib.parse.urlencode({"make": make, "model": model, "modelYear": model_year})


def openfda_url(source: str, terms: dict, limit: int = 100) -> str:
    """openFDA search syntax: search=field:"value"+AND+field:"value"&limit=N."""
    parts = [f'{k}:"{v}"' for k, v in terms.items() if v]
    query = "search=" + "+AND+".join(urllib.parse.quote(p, safe=':"') for p in parts) + f"&limit={limit}"
    return REGISTRY[source]["endpoint"] + "?" + query


def _http_json(url: str) -> Any:
    """Live fetch. Only reached when COUNTER_LIVE_RECALLS=1."""
    if not live_enabled():
        raise SourceUnavailable("live access is off (set COUNTER_LIVE_RECALLS=1)")
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "counter-recallcheck/0.1"})
    try:
        with (OPENER or urllib.request.urlopen)(req, timeout=TIMEOUT_S) as resp:
            raw = resp.read(MAX_ANSWER_BYTES + 1)
            if len(raw) > MAX_ANSWER_BYTES:
                raise SourceUnavailable(f"an answer over {MAX_ANSWER_BYTES // 1_000_000} MB reaching {urllib.parse.urlparse(url).netloc}")
            return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:   # openFDA answers 404 when nothing matches
            return None
        raise SourceUnavailable(f"HTTP {exc.code} from {urllib.parse.urlparse(url).netloc}") from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        raise SourceUnavailable(f"{type(exc).__name__} reaching {urllib.parse.urlparse(url).netloc}") from None


def _asked(url: str, log: Optional[Callable[..., None]], what_for: str) -> Any:
    """One live request, reported to `log` (fn(method, url, what_for, answer, started, why)) whether or not it was
    answered. Nothing is reported when live access is off, because then nothing is requested."""
    if log is None or not live_enabled():
        return _http_json(url)
    started = time.monotonic()
    try:
        body = _http_json(url)
    except SourceUnavailable as exc:
        said = str(exc)
        status = said.split(" ")[1] if said.startswith("HTTP ") else None
        log("GET", url, what_for, f"HTTP {status}" if status else None, started, f"no answer ({said.split(' reaching ')[0]})")
        raise
    log("GET", url, what_for, "HTTP 404" if body is None else "HTTP 200", started)
    return body


# ---------------------------------------------------------------- queries per source

def query_cpsc(label: dict, log: Optional[Callable[..., None]] = None) -> dict:
    """ProductModel queries with the model, a one-character stem and a look-alike folded form; Manufacturer with the brand."""
    from .engine import fold_lookalike
    model, brand = label.get("model", ""), label.get("brand", "")
    queries = []
    if model:
        queries.append({"ProductModel": model})
        if len(model) > 4:
            queries.append({"ProductModel": model[:-1]})
        folded = fold_lookalike(model)
        if folded != model.upper():
            queries.append({"ProductModel": folded})
    if brand:
        queries.append({"Manufacturer": brand})
    if not queries:
        raise SourceUnavailable("CPSC query needs a model or a brand")
    urls = [cpsc_url(q) for q in queries]
    seen, records = set(), []
    for u in urls:
        for r in _asked(u, log, "consumer product recalls at CPSC") or []:
            if r.get("RecallID") not in seen:
                seen.add(r.get("RecallID"))
                records.append(r)
    return {"records": records, "queries": urls, "mode": "live"}


def query_nhtsa(make: str, model: str, years: list, log: Optional[Callable[..., None]] = None) -> dict:
    if not make or not model or not years:
        raise SourceUnavailable("NHTSA recallsByVehicle needs make, model and model year")
    urls = [nhtsa_url(make, model, y) for y in years]
    records = []
    for u in urls:
        body = _asked(u, log, "vehicle and child-seat recalls at NHTSA") or {}
        records += body.get("results", [])
    return {"records": records, "queries": urls, "mode": "live"}


def query_openfda(source: str, label: dict, log: Optional[Callable[..., None]] = None) -> dict:
    brand = label.get("brand", "")
    if not brand:
        raise SourceUnavailable("openFDA query needs a brand or firm name")
    terms = {"recalling_firm": brand}
    urls = [openfda_url(source, terms), openfda_url(source, {"product_description": brand})]
    seen, records = set(), []
    for u in urls:
        what_for = ("food" if "food" in source else "drug") + " enforcement reports at openFDA"
        for r in (_asked(u, log, what_for) or {}).get("results", []):
            if r.get("recall_number") not in seen:
                seen.add(r.get("recall_number"))
                records.append(r)
    return {"records": records, "queries": urls, "mode": "live"}


def check_up(source: str) -> None:
    """Raise SourceUnavailable for a source an operator marked as down (COUNTER_RECALL_FAIL)."""
    if source in injected_failures():
        raise SourceUnavailable(f"{source} did not answer (simulated failure: COUNTER_RECALL_FAIL)")


def fetch(source: str, label: dict, category: str, log: Optional[Callable[..., None]] = None) -> dict:
    """Run the source's live query for this label. Raises SourceUnavailable on any failure. `log` hears of every
    request made."""
    check_up(source)
    if source == "cpsc_recalls":
        res = query_cpsc(label, log)
    elif source == "nhtsa_recalls":
        if category == "child_car_seat":
            from .engine import parse_date
            iv = parse_date(label.get("production_date", ""))
            # a seat's listed model year can trail or lead its manufacture date by a year
            if iv:
                years = sorted({str(y) for y in range(iv[0].year - 1, iv[1].year + 2)})
            else:   # no readable manufacture date: search recent model years so the result can say what is missing
                this_year = now().year
                years = [str(y) for y in range(this_year - SEAT_YEARS_BACK, this_year + 2)]
            res = query_nhtsa(label.get("brand", ""), label.get("product_name", ""), years, log)
        else:
            res = query_nhtsa(label.get("make", ""), label.get("model", ""), [label.get("model_year", "")] if label.get("model_year") else [], log)
    elif source in ("openfda_food_enforcement", "openfda_drug_enforcement"):
        res = query_openfda(source, label, log)
    else:
        raise SourceUnavailable(f"unknown source {source}")
    res["fetched_at"] = now_iso()
    res["notices"] = [normalize(source, r, category) for r in res["records"]]
    return res


# ---------------------------------------------------------------- normalization to one notice shape

def web_link(value: Any) -> str:
    """A link out of a record, kept only when it is an http or https address; anything else ("javascript:", a file, a
    bare path) is dropped. A record comes from an official interface or from what a person entered, and its link ends
    up as something to click."""
    if not isinstance(value, str) or len(value) > 500:
        return ""
    u = urllib.parse.urlparse(value.strip())
    return value.strip() if u.scheme in ("http", "https") and u.netloc else ""


def normalize(source: str, r: dict, category: str = "") -> dict:
    """One notice shape for the engine. Field texts are kept verbatim so quotes can be checked by character range."""
    if source == "cpsc_recalls":
        fields = {"Description": r.get("Description", ""), "Remedies[0].Name": (r.get("Remedies") or [{}])[0].get("Name", ""),
                  "Manufacturers[0].Name": (r.get("Manufacturers") or [{}])[0].get("Name", ""), "Title": r.get("Title", "")}
        model_fields = []
        for i, p in enumerate(r.get("Products", [])):
            fields[f"Products[{i}].Model"] = p.get("Model", "")
            fields[f"Products[{i}].Name"] = p.get("Name", "")
            model_fields.append(f"Products[{i}].Model")
        return {"source": source, "notice_number": r.get("RecallNumber", ""), "title": r.get("Title", ""),
                "version": r.get("LastPublishDate", ""), "published": r.get("RecallDate", ""), "notice_url": web_link(r.get("URL", "")),
                "kind": "product", "fields": fields, "model_fields": model_fields, "condition_fields": ["Description"],
                "brand_fields": ["Manufacturers[0].Name", "Title"], "product_fields": [], "remedy_field": "Remedies[0].Name",
                "digest": digest(r)}
    if source == "nhtsa_recalls":
        seat = (r.get("Component", "").upper() == "CHILD SEAT")
        fields = {k: str(r.get(k, "")) for k in ("Make", "Model", "ModelYear", "Summary", "Remedy", "Consequence", "Component", "Manufacturer")}
        return {"source": source, "notice_number": r.get("NHTSACampaignNumber", ""),
                "title": f"{r.get('ModelYear', '')} {r.get('Make', '')} {r.get('Model', '')}: {r.get('Component', '')}",
                "version": r.get("ReportReceivedDate", "") + "/" + digest(r)[7:19], "published": r.get("ReportReceivedDate", ""),
                "notice_url": "", "kind": "seat" if seat else "vehicle", "fields": fields,
                "model_fields": [], "condition_fields": ["Summary"] if seat else [], "brand_fields": ["Make", "Manufacturer"],
                "product_fields": ["Model"] if seat else [], "remedy_field": "Remedy", "digest": digest(r)}
    fields = {"product_description": r.get("product_description", ""), "code_info": r.get("code_info", ""),
              "recalling_firm": r.get("recalling_firm", ""), "reason_for_recall": r.get("reason_for_recall", "")}
    return {"source": source, "notice_number": r.get("recall_number", ""),
            "title": f"{r.get('recalling_firm', '')}: {r.get('reason_for_recall', '')}",
            "version": r.get("report_date", "") + "/" + digest(r)[7:19], "published": r.get("recall_initiation_date", ""),
            "notice_url": "", "kind": "food" if "food" in source else "drug", "fields": fields, "model_fields": [],
            "condition_fields": ["code_info"], "brand_fields": ["recalling_firm", "product_description"],
            "product_fields": ["product_description"], "upc_field": "product_description", "remedy_field": "", "digest": digest(r)}


def registration_rows() -> list:
    """What service.setup registers with core.controls.register_source. The notices a buyer entered do not expire by
    themselves; each result says how many there were and when it was checked."""
    live = live_enabled()
    return [{"source": name, "version": "live" if live else "entered-by-you", "snapshot_at": now_iso(),
             "max_age_days": reg["max_age_days"] if live else 36500, "coverage": reg["coverage"] if live else ENTERED_COVERAGE,
             "permitted_use": reg["permitted_use"] if live else "user_private"} for name, reg in REGISTRY.items()]


def live_review(source: str) -> dict:
    """The recorded review of a real source's terms, or an all-False 'not reviewed' record."""
    rec = LIVE_REVIEWS.get(source) or {}
    checks = {k: bool(rec.get(k)) for k in REVIEW_CHECKS}
    return {"reviewed": bool(rec) and all(checks.values()), "checks": checks, "reviewed_by": rec.get("reviewed_by"),
            "reviewed_on": rec.get("reviewed_on"), "note": rec.get("note", "not reviewed")}


def describe(source: str) -> dict:
    """Source status. With the buyer's own notices a primary source may raise alerts for their saved items. Live, that
    also needs a recorded review (LIVE_REVIEWS); until then results are labelled "unreviewed source"."""
    reg, live = REGISTRY[source], live_enabled()
    out = {"source": source, "title": reg["title"], "endpoint": reg["endpoint"], "official_portal": reg["official_portal"], "role": reg["role"],
           "coverage": reg["coverage"], "mode": "live" if live else "entered", "unreviewed": False}
    if reg["role"] == "background":
        note = BACKGROUND_NOTE
    else:
        note = "Alerts come from the notices you enter."
    if live:
        rev = live_review(source)
        out.update(checks=rev["checks"], review="reviewed" if rev["reviewed"] else UNREVIEWED_LABEL, unreviewed=not rev["reviewed"])
        if reg["role"] != "background":
            note = ("Live source reviewed: " + str(rev["note"])) if rev["reviewed"] else (
                "Unreviewed source: license, coverage, update and retraction checks of this interface have no recorded review; "
                "results are labelled 'unreviewed source' and no alerts are sent.")
    else:
        out["review"] = "entered by you"
    return {**out, "publishable": reg["role"] == "primary" and not out["unreviewed"], "publish_note": note}
