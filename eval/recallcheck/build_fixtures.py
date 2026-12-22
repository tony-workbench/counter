"""Render the fictional notice specs into records shaped like the real API responses.

    python3 eval/recallcheck/build_fixtures.py

Writes eval/recallcheck/fixtures/*.json. Deterministic: running it twice gives byte-identical files. Only the
evaluation and the tests read them; the product ships none.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import fixture_specs as S

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]

ENDPOINTS = {
    "cpsc_recalls": "https://www.saferproducts.gov/RestWebServices/Recall?format=json",
    "nhtsa_recalls": "https://api.nhtsa.gov/recalls/recallsByVehicle",
    "openfda_food_enforcement": "https://api.fda.gov/food/enforcement.json",
    "openfda_drug_enforcement": "https://api.fda.gov/drug/enforcement.json",
}


def _join(values: list) -> str:
    if len(values) == 1:
        return values[0]
    return ", ".join(values[:-1]) + " and " + values[-1]


def lot_phrase(lots: dict, capital: bool = False) -> str:
    k = lots["kind"]
    if k == "range":
        s = f"lot codes {lots['prefix']}{lots['a']} through {lots['prefix']}{lots['b']}"
    elif k == "list":
        s = ("lot code " if len(lots["values"]) == 1 else "lot codes ") + _join(lots["values"])
    elif k == "prefix":
        s = f'lot codes beginning with "{lots["prefix"]}"'
    elif k == "all":
        s = "all lot codes"
    else:
        s = lots["text"]
    return s[0].upper() + s[1:] if capital else s


def _day(iso: str, style: str) -> str:
    d = date.fromisoformat(iso)
    if style == "long":
        return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"
    if style == "us":
        return f"{d.month:02d}/{d.day:02d}/{d.year}"
    return iso


def _month(ym: str) -> str:
    y, m = ym.split("-")
    return f"{m}/{y}"


def date_phrase(dates: dict, form: str = "between") -> str:
    if dates["kind"] == "month":
        return f"manufactured from {_month(dates['a'])} through {_month(dates['b'])}"
    a, b = _day(dates["a"], dates["style"]), _day(dates["b"], dates["style"])
    if dates["style"] == "long" and form == "between":
        return f"manufactured between {a} and {b}"
    if dates["style"] == "long":
        return f"manufactured from {a}, through {b}"
    if dates["style"] == "iso":
        return f"manufactured from {a} to {b}"
    return f"manufactured from {a} through {b}"


def best_by_phrase(bb: dict) -> str:
    a, b = _day(bb["a"], bb["style"]), _day(bb["b"], bb["style"])
    return f"Best By {a}" if a == b else f"Best By dates from {a} through {b}"


def cpsc_description(s: dict) -> str:
    clauses = []
    if s.get("lots"):
        clauses.append("include all lot codes" if s["lots"]["kind"] == "all" else "have " + lot_phrase(s["lots"]))
    if s.get("serials"):
        clauses.append(f"have serial numbers {s['serials']['a']} through {s['serials']['b']}")
    if s.get("dates"):
        clauses.append("were " + date_phrase(s["dates"], "between"))
    text = f"This recall involves {s['product']} (fictional product). Recalled units " + " and ".join(clauses) + "."
    if s.get("separators_allowed"):
        text += " Model numbers may appear with or without the hyphen."
    text += f" The model number and codes are printed {s['where']}."
    return text


def cpsc_record(s: dict, rid: int, last_publish: str | None = None, lots_override: dict | None = None) -> dict:
    s = dict(s, lots=lots_override or s.get("lots"))
    pub = (last_publish or s["recall_date"]) + "T00:00:00"
    return {
        "RecallID": rid, "RecallNumber": s["number"], "RecallDate": s["recall_date"] + "T00:00:00",
        "Description": cpsc_description(s),
        "URL": f"https://recalls.example/cpsc/{s['number']}",
        "Title": f"{s['brand']} (fictional) Recalls {s['ptype']} Due to Hazard",
        "ConsumerContact": f"{s['firm']} at support@{s['brand'].lower().replace(' & ', '').replace(' ', '')}.example",
        "LastPublishDate": pub,
        "Products": [{"Name": s["product"] + " (fictional product)", "Description": s["product"] + " (fictional product)", "Model": ", ".join(s["models"]),
                      "Type": s["ptype"], "CategoryID": "", "NumberOfUnits": s["units"]}],
        "Inconjunctions": [], "Images": [], "Injuries": [{"Name": "None reported (fictional notice)"}],
        "Manufacturers": [{"Name": s["firm"], "CompanyID": ""}], "Retailers": [], "Importers": [], "Distributors": [],
        "ManufacturerCountries": [{"Country": "United States"}], "ProductUPCs": [],
        "Hazards": [{"Name": s["hazard"], "HazardType": "", "HazardTypeID": ""}],
        "Remedies": [{"Name": s["remedy"]}], "RemedyOptions": [{"Option": "See remedy text"}],
    }


def nhtsa_vehicle_records(v: dict) -> list:
    out = []
    for y in v["years"]:
        out.append({"Manufacturer": v["firm"], "NHTSACampaignNumber": v["number"], "parkIt": False, "parkOutSide": False,
                    "overTheAirUpdate": False, "NHTSAActionNumber": "", "ReportReceivedDate": v["received"],
                    "Component": v["component"], "Summary": v["summary"].format(year=y), "Consequence": v["consequence"],
                    "Remedy": v["remedy"], "Notes": "Fictional notice for the evaluation and the tests.", "ModelYear": y,
                    "Make": v["make"], "Model": v["model"]})
    return out


def nhtsa_seat_record(s: dict) -> dict:
    summary = (f"{s['firm']} is recalling certain {s['model'].title()} child seats, model numbers {_join(s['models'])}, "
               f"{date_phrase(s['dates'], 'from')}. {s['defect']}")
    if len(s["models"]) == 1:
        summary = summary.replace("model numbers", "model number")
    return {"Manufacturer": s["firm"], "NHTSACampaignNumber": s["number"], "parkIt": False, "parkOutSide": False,
            "overTheAirUpdate": False, "NHTSAActionNumber": "", "ReportReceivedDate": s["received"],
            "Component": "CHILD SEAT", "Summary": summary, "Consequence": s["consequence"], "Remedy": s["remedy"],
            "Notes": "Fictional notice for the evaluation and the tests.", "ModelYear": s["year"], "Make": s["make"], "Model": s["model"]}


def openfda_record(s: dict, product_type: str, report_date: str | None = None) -> dict:
    desc = f"{s['product']} (fictional product), {s['desc_extra']}" + (f", UPC {s['upc']}" if s.get("upc") else "")
    codes = []
    if s.get("lots"):
        codes.append(lot_phrase(s["lots"], capital=True))
    if s.get("best_by"):
        codes.append(best_by_phrase(s["best_by"]))
    return {"recall_number": s["number"], "reason_for_recall": s["reason"], "status": "Ongoing",
            "distribution_pattern": "Nationwide (fictional)", "product_quantity": "Fictional quantity",
            "recall_initiation_date": s["initiated"], "state": "XX", "event_id": "FICT-" + s["number"][-3:],
            "product_type": product_type, "product_description": desc, "country": "United States", "city": "Exampleville",
            "address_1": "1 Example Way", "address_2": "", "postal_code": "00000", "voluntary_mandated": "Voluntary: Firm initiated",
            "classification": s["classification"], "code_info": "; ".join(codes), "initial_firm_notification": "Press Release",
            "report_date": report_date or s["initiated"], "recalling_firm": s["firm"], "center_classification_date": s["initiated"],
            "termination_date": "", "more_code_info": "", "openfda": {}}


def _wrap(source: str, response: Any, count: int) -> dict:
    return {"_fixture": {"fictional": True, "live": False, "source": source, "shape_of": ENDPOINTS[source],
                         "snapshot_at": S.SNAPSHOT_AT, "version": S.FIXTURE_VERSION, "records": count,
                         "label": "FICTIONAL notices for the evaluation and the tests. Brands, models and notice numbers are invented; "
                                  "the JSON layout follows the real API response so the adapter code is the same."},
            "response": response}


def build() -> dict:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    cpsc = [cpsc_record(s, 900001 + i) for i, s in enumerate(S.CPSC)]
    nhtsa = [r for v in S.NHTSA_VEHICLES for r in nhtsa_vehicle_records(v)] + [nhtsa_seat_record(s) for s in S.NHTSA_SEATS]
    food = [openfda_record(s, "Food") for s in S.OPENFDA_FOOD]
    drug = [openfda_record(s, "Drugs") for s in S.OPENFDA_DRUG]

    def fda(results: list) -> dict:
        return {"meta": {"disclaimer": "Fictional fixture shaped like an openFDA enforcement response; not FDA data.",
                         "terms": "https://open.fda.gov/terms/", "license": "https://open.fda.gov/license/",
                         "last_updated": S.SNAPSHOT_AT[:10], "results": {"skip": 0, "limit": 100, "total": len(results)}},
                "results": results}

    files = {
        "cpsc_recalls.json": _wrap("cpsc_recalls", cpsc, len(cpsc)),
        "nhtsa_recalls.json": _wrap("nhtsa_recalls", {"Count": len(nhtsa), "Message": "Results returned successfully", "results": nhtsa}, len(nhtsa)),
        "openfda_food_enforcement.json": _wrap("openfda_food_enforcement", fda(food), len(food)),
        "openfda_drug_enforcement.json": _wrap("openfda_drug_enforcement", fda(drug), len(drug)),
    }
    for name, obj in files.items():
        (FIXTURES / name).write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {"fixtures": sorted(files)}


def update_record(u: dict) -> tuple[str, dict]:
    """The API-shaped record of an updated notice (fictional)."""
    base = S.spec(u["base"])
    if u["source"] == "cpsc_recalls":
        rid = 900001 + [s["key"] for s in S.CPSC].index(base["key"])
        return u["source"], cpsc_record(base, rid, last_publish=u["last_publish"], lots_override=u.get("lots"))
    return u["source"], openfda_record(base, "Food", report_date=u["last_publish"].replace("-", ""))


if __name__ == "__main__":
    print(json.dumps(build(), indent=1))
