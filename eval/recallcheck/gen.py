#!/usr/bin/env python3
"""Generate the Recall Check evaluation set: 200 synthetic, fictional label samples with truth labels.

Classes: child products 40, vehicles and child seats 40, food 30, near negatives 60, ambiguous 30.
Truth labels come from the structured notice specs (eval/recallcheck/fixture_specs.py) and the rules below,
written here independently of the engine (the engine parses the rendered notice prose, never the specs):

  child / seat / food positive  -> "matches" with the spec's notice number
  vehicle positive               -> "possible" with the notice number and the NHTSA VIN lookup (model-level only)
  near negative                  -> never "matches"; "possible" for a near identifier, "no_match" when a condition
                                    is plainly outside the notice
  ambiguous                      -> never cleared ("no_match"); "possible" when the label or notice cannot settle a
                                    condition, "incomplete" when a needed source is dead or stale

Usage: python3 eval/recallcheck/gen.py [--seed N] [--out FILE]
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixture_specs as S  # noqa: E402

SEED = 2612
DATASET_VERSION = "recallcheck-eval-2026.12.1"
COUNTS = {"child_products": 40, "vehicles_and_seats": 40, "food": 30, "near_negatives": 60, "ambiguous": 30}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def spec(key: str) -> dict:
    return S.spec(key)


def day_in(rng: random.Random, a: str, b: str) -> date:
    d0, d1 = date.fromisoformat(a), date.fromisoformat(b)
    return d0 + timedelta(days=rng.randint(0, (d1 - d0).days))


def fmt_day(rng: random.Random, d: date) -> str:
    style = rng.choice(["iso", "us", "long"])
    if style == "iso":
        return d.isoformat()
    if style == "us":
        return f"{d.month:02d}/{d.day:02d}/{d.year}"
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def month_bounds(ym: str) -> tuple[date, date]:
    y, m = int(ym[:4]), int(ym[5:7])
    end = date(y + (m == 12), 1 if m == 12 else m + 1, 1) - timedelta(days=1)
    return date(y, m, 1), end


def in_range_code(rng: random.Random, lots: dict) -> str:
    if lots["kind"] == "range":
        a, b = int(lots["a"]), int(lots["b"])
        return lots["prefix"] + str(rng.randint(a, b)).zfill(len(lots["a"]))
    if lots["kind"] == "list":
        return rng.choice(lots["values"])
    if lots["kind"] == "prefix":
        return lots["prefix"] + str(rng.randint(100, 999))
    if lots["kind"] == "all":
        return f"Z{rng.randint(1000, 9999)}"
    raise ValueError(lots["kind"])


def positive_ids(rng: random.Random, s: dict) -> dict:
    ids = {"brand": s["brand"], "model": rng.choice(s["models"])}
    if "lots" in s:
        ids["lot"] = in_range_code(rng, s["lots"])
    if "serials" in s:
        ids["serial"] = str(rng.randint(int(s["serials"]["a"]), int(s["serials"]["b"])))
    if "dates" in s:
        d = s["dates"]
        if d["kind"] == "day":
            ids["production_date"] = fmt_day(rng, day_in(rng, d["a"], d["b"]))
        else:   # a month inside the notice's month range, written as a month or as a day
            a, _ = month_bounds(d["a"])
            _, b = month_bounds(d["b"])
            dd = day_in(rng, a.isoformat(), b.isoformat())
            ids["production_date"] = f"{dd.year}-{dd.month:02d}" if rng.random() < 0.5 else fmt_day(rng, dd)
    return ids


def food_ids(rng: random.Random, s: dict) -> dict:
    ids = {"brand": s["brand"], "product_name": s["product"].split(" ", len(s["brand"].split()))[-1]}
    if "lots" in s:
        ids["lot"] = in_range_code(rng, s["lots"])
    if "best_by" in s:
        ids["best_by"] = fmt_day(rng, day_in(rng, s["best_by"]["a"], s["best_by"]["b"]))
    if s.get("upc") and rng.random() < 0.4:
        ids["upc"] = s["upc"]
    return ids


def seat_ids(rng: random.Random, s: dict) -> dict:
    ids = positive_ids(rng, {**s, "brand": s["brand"]})
    ids["product_name"] = s["model"].title()
    return ids


def sample(i: int, klass: str, category: str, ids: dict, expect: dict, kind: str, env: dict | None = None, note: str = "") -> dict:
    return {"id": f"rc-{i:03d}", "class": klass, "category": category, "identifiers": ids, "expect": expect,
            "kind": kind, "env": env or {}, "note": note}


def _positives(rng: random.Random, add: Callable[..., None]) -> None:
    """The samples a notice covers: child products, vehicles and child seats, food."""
    # ---- child products (positives)
    child = [s for s in S.CPSC if s["klass"] == "child"]
    for j in range(COUNTS["child_products"]):
        s = child[j % len(child)]
        add("child_products", "child_product", positive_ids(rng, s), {"status": "matches", "notice": s["number"]}, "in_notice")

    # ---- vehicles (model-level: possible + VIN lookup) and child seats (matches)
    for j in range(25):
        v = S.NHTSA_VEHICLES[j % len(S.NHTSA_VEHICLES)]
        make = rng.choice([v["make"], v["make"].title()])
        model = rng.choice([v["model"], v["model"].title()])
        ids = {"make": make, "model": model, "model_year": rng.choice(v["years"])}
        if rng.random() < 0.5:
            ids["vin"] = "FICT" + "".join(rng.choice("ABCDEFGHJKLMNPRSTUVWXYZ0123456789") for _ in range(13))
        add("vehicles_and_seats", "vehicle", ids, {"status": "possible", "notice": v["number"], "vin_lookup": True}, "vehicle_model_level")
    for j in range(15):
        s = S.NHTSA_SEATS[j % len(S.NHTSA_SEATS)]
        add("vehicles_and_seats", "child_car_seat", seat_ids(rng, s), {"status": "matches", "notice": s["number"]}, "seat_in_notice")

    # ---- food (positives; openFDA enforcement is background only, so the check still matches but never alerts)
    for j in range(COUNTS["food"]):
        s = S.OPENFDA_FOOD[j % len(S.OPENFDA_FOOD)]
        add("food", "food", food_ids(rng, s), {"status": "matches", "notice": s["number"]}, "food_in_notice")


def _near_by_identifier(rng: random.Random) -> list:
    """Near negatives whose identifier is close to a notice's, or plainly not in its list."""
    near = []
    near += [("child_product", {"brand": "Kitewing", "model": m, "serial": str(rng.randint(100001, 109999))}, "possible", k)
             for m, k in (("KX-2000", "extra_digit"), ("KX-20", "dropped_digit"), ("KX-2OO", "letter_O_for_zero"), ("KX-2O0", "letter_O_for_zero"))]
    near += [("child_product", {"brand": "Nimbletoy", "model": "NT-55", "production_date": "2026-01"}, "possible", "dropped_suffix"),
             ("child_product", {"brand": "Brightbud", "model": "BH-1", "lot": "L2605"}, "possible", "dropped_digit"),
             ("child_product", {"brand": "Pebblecart", "model": "PB310", "lot": "2309"}, "possible", "separator_not_allowed"),
             ("child_product", {"brand": "Tidepool", "model": "BB-07", "lot": "457"}, "possible", "dropped_leading_zero"),
             ("child_product", {"brand": "Tidepool", "model": "BB-07", "lot": "0459"}, "no_match", "lot_not_in_list"),
             ("child_car_seat", {"brand": "Tandem Nest", "product_name": "Orbit 3", "model": "TS-0420A", "production_date": "2026-03-14"},
              "possible", "extra_suffix"),
             ("child_car_seat", {"brand": "Tandem Nest", "product_name": "Orbit 3", "model": "TS-0422", "production_date": "2026-03-14"},
              "no_match", "different_model"),
             ("food", {"brand": "Glimmerfin", "product_name": "Smoked Salmon", "lot": "SS1120"}, "possible", "separator_not_allowed"),
             ("food", {"brand": "Marigold Farms", "product_name": "Peanut Spread", "lot": "731"}, "possible", "dropped_leading_zero")]
    return near


def _near_outside_product(rng: random.Random) -> list:
    """Near negatives of consumer and child products whose lot, serial, date or brand is outside the notice."""
    C = {s["key"]: s for s in S.CPSC}
    near = []
    for lot in ("2306", "2313", "2399", "2201"):
        near.append(("child_product", {"brand": "Pebblecart", "model": rng.choice(C["C1"]["models"]), "lot": lot}, "no_match", "lot_outside_range"))
    for ser in ("110000", "100000", "099999", "120500"):
        near.append(("child_product", {"brand": "Kitewing", "model": "KX-200", "serial": ser}, "no_match", "serial_outside_range"))
    for d in ("2026-04-01", "2025-12-31", "April 15, 2026"):
        near.append(("child_product", {"brand": "Sprout & Co", "model": "HC-22", "production_date": d}, "no_match", "date_outside_range"))
    for d in ("2026-02-16", "2025-09-30", "03/01/2026"):
        near.append(("child_product", {"brand": "Snugwell", "model": "SW-3", "production_date": d}, "no_match", "date_outside_range"))
    for d in ("2025-10", "2026-03"):
        near.append(("child_product", {"brand": "Nimbletoy", "model": "NT-55A", "production_date": d}, "no_match", "month_outside_range"))
    for brand in ("Rivermoss", "Pebbleway"):
        near.append(("child_product", {"brand": brand, "model": "PB-310", "lot": "2309"}, "no_match", "different_brand_same_model"))
    near.append(("child_product", {"brand": "Brightbud", "model": "BH-12", "lot": "L2613"}, "no_match", "lot_outside_range"))
    near.append(("consumer_product", {"brand": "Brewlane", "model": "CM-4410", "lot": "B2613"}, "no_match", "lot_outside_range"))
    near.append(("consumer_product", {"brand": "Brewlane", "model": "CM-4410", "lot": "B2512"}, "no_match", "cross_year_lot"))
    near.append(("consumer_product", {"brand": "Brewlane", "model": "CM-441", "lot": "B2604"}, "possible", "dropped_digit"))
    return near


def _near_outside_other() -> list:
    """Near negatives of vehicles, child seats, food and drugs, and a few more products."""
    near = []
    for make, model, year in (("FICTORA", "VELA", "2023"), ("FICTORA", "VELA", "2026"), ("CORVANE", "STRIDER", "2024"),
                              ("HALDOR", "TREKLINE", "2024"), ("MAPLECREST", "JUNO", "2025"), ("MAPLECREST", "JUNO", "2023")):
        near.append(("vehicle", {"make": make, "model": model, "model_year": year}, "no_match", "vehicle_year_outside"))
    for make, model in (("FICTORA", "VELO"), ("CORVANE", "STRIDE")):
        near.append(("vehicle", {"make": make, "model": model, "model_year": "2024"}, "no_match", "vehicle_different_model"))
    for d in ("2026-05-02", "02/28/2026"):
        near.append(("child_car_seat", {"brand": "Tandem Nest", "product_name": "Orbit 3", "model": "TS-0421", "production_date": d},
                     "no_match", "seat_date_outside"))
    near.append(("child_car_seat", {"brand": "Little Harbor", "product_name": "Voyager", "model": "LH-100A", "production_date": "07/01/2026"},
                 "no_match", "seat_date_outside"))
    near.append(("child_car_seat", {"brand": "Cubbyride", "product_name": "Glide", "model": "CR-77", "production_date": "2026-02"},
                 "no_match", "seat_month_outside"))
    for lot in ("26031", "26014"):
        near.append(("food", {"brand": "Hollow Creek", "product_name": "Oat Bites", "lot": lot, "best_by": "06/30/2027"}, "no_match",
                     "food_lot_outside"))
    near.append(("food", {"brand": "Hollow Creek", "product_name": "Oat Bites", "lot": "26021", "best_by": "07/31/2027"}, "no_match",
                 "food_best_by_outside"))
    near.append(("food", {"brand": "Riverbend", "product_name": "Sweet Peas", "best_by": "03/01/2027"}, "no_match", "food_best_by_outside"))
    near.append(("food", {"brand": "Sunpatch", "product_name": "Apple Juice", "lot": "AJ5123"}, "no_match", "food_prefix_differs"))
    near.append(("food", {"brand": "Glimmerfin", "product_name": "Smoked Salmon", "lot": "SS-1131"}, "no_match", "food_lot_outside"))
    near.append(("food", {"brand": "Marigold Farms", "product_name": "Peanut Spread", "lot": "0733"}, "no_match", "food_lot_not_in_list"))
    near.append(("drug", {"brand": "Northfen", "product_name": "Cough Syrup", "lot": "NF1041"}, "no_match", "drug_lot_outside"))
    near.append(("drug", {"brand": "Clearleaf", "product_name": "Allergy Relief Tablets", "lot": "CL2606"}, "no_match", "drug_lot_not_in_list"))
    near.append(("consumer_product", {"brand": "Ovenmate", "model": "TO-90", "lot": "Z1234"}, "possible", "extra_digit"))
    near.append(("child_product", {"brand": "Snugwell", "model": "SW-8", "production_date": "2026-01-10"}, "no_match", "different_model"))
    near.append(("child_product", {"brand": "Sprout & Co", "model": "HC-228", "production_date": "2026-02-10"}, "possible", "extra_digit"))
    near.append(("child_product", {"brand": "Kitewing", "model": "KX-200", "serial": "10423"}, "no_match", "serial_short"))
    return near


def _ambiguous() -> list:
    """Ambiguous samples: never cleared."""
    amb = [
        ("child_product", {"brand": "Pebblecart", "model": "PB-310"}, "possible", "lot_missing", {}),
        ("child_product", {"brand": "Pebblecart", "model": "PB-310X"}, "possible", "lot_missing", {}),
        ("consumer_product", {"brand": "Brewlane", "model": "CM-4410"}, "possible", "lot_missing", {}),
        ("child_product", {"brand": "Tidepool", "model": "BB-07"}, "possible", "lot_missing", {}),
        ("child_product", {"brand": "Kitewing", "model": "KX-200"}, "possible", "serial_missing", {}),
        ("child_product", {"brand": "Sprout & Co", "model": "HC-22B"}, "possible", "date_missing", {}),
        ("child_car_seat", {"brand": "Tandem Nest", "product_name": "Orbit 3", "model": "TS-0420"}, "possible", "date_missing", {}),
        ("child_product", {"brand": "Hushlite", "model": "HM-8080", "lot": "23B4"}, "possible", "unreliable_notice_range", {}),
        ("child_product", {"brand": "Hushlite", "model": "HM-8080", "lot": "24A1"}, "possible", "unreliable_notice_range", {}),
        ("child_product", {"brand": "Hushlite", "model": "HM-8080", "lot": "25C1"}, "possible", "unreliable_notice_range", {}),
        ("child_product", {"brand": "Puddlejump", "model": "PJ-40", "lot": "2405"}, "possible", "unreliable_notice_range", {}),
        ("child_product", {"brand": "Puddlejump", "model": "PJ-40", "lot": "2412"}, "possible", "unreliable_notice_range", {}),
        ("child_product", {"brand": "Snugwell", "model": "SW-3", "production_date": "2026-02"}, "possible", "month_straddles_boundary", {}),
        ("child_product", {"brand": "Nimbletoy", "model": "NT-55A", "production_date": "2026"}, "possible", "year_only_straddles", {}),
        ("child_product", {"brand": "Sprout & Co", "model": "HC-22", "production_date": "2026"}, "possible", "year_only_straddles", {}),
        ("child_product", {"brand": "Sprout & Co", "model": "HC-22", "production_date": "02/26"}, "possible", "two_digit_year", {}),
        ("child_car_seat", {"brand": "Tandem Nest", "product_name": "Orbit 3", "model": "TS-0421", "production_date": "03/26"},
         "possible", "two_digit_year", {}),
        ("child_product", {"brand": "Pebblecart", "model": "PB-310", "lot": "02309"}, "possible", "lot_width_differs", {}),
        ("child_product", {"brand": "Brightbud", "model": "BH-14", "lot": "L-2605"}, "possible", "separator_in_lot_not_allowed", {}),
        ("food", {"brand": "Hollow Creek", "product_name": "Oat Bites", "lot": "26021"}, "possible", "best_by_missing", {}),
        ("food", {"brand": "Riverbend", "product_name": "Sweet Peas"}, "possible", "best_by_missing", {}),
        ("food", {"brand": "Glimmerfin", "product_name": "Smoked Salmon"}, "possible", "lot_missing", {}),
        ("vehicle", {"make": "FICTORA", "model": "VELA"}, "possible|incomplete", "model_year_missing", {}),
        ("child_product", {"brand": "Pebblecart", "model": "PB-310", "lot": "2309"}, "incomplete", "source_dead", {"fail": ["cpsc_recalls"]}),
        ("child_product", {"brand": "Nobrand", "model": "ZZ-90"}, "incomplete", "source_dead", {"fail": ["cpsc_recalls"]}),
        ("vehicle", {"make": "CORVANE", "model": "STRIDER", "model_year": "2023"}, "incomplete", "source_dead", {"fail": ["nhtsa_recalls"]}),
        ("food", {"brand": "Marigold Farms", "product_name": "Peanut Spread", "lot": "0731"}, "incomplete", "source_dead",
         {"fail": ["openfda_food_enforcement"]}),
        ("child_car_seat", {"brand": "Cubbyride", "product_name": "Glide", "model": "CR-77", "production_date": "2025-12"}, "incomplete",
         "source_stale", {"stale": ["nhtsa_recalls"]}),
        ("child_product", {"brand": "Nobrand", "model": "ZZ-91"}, "incomplete", "source_stale", {"stale": ["cpsc_recalls"]}),
        ("cosmetic", {"brand": "Glowfern", "model": "GF-2"}, "incomplete", "category_not_covered", {}),
    ]
    return amb


def build(seed: int = SEED) -> dict:
    rng = random.Random(seed)
    out = []
    n = [0]

    def add(*a: Any, **k: Any) -> None:
        n[0] += 1
        out.append(sample(n[0], *a, **k))

    _positives(rng, add)

    # ---- near negatives: never a match
    near = _near_by_identifier(rng) + _near_outside_product(rng) + _near_outside_other()
    assert len(near) >= COUNTS["near_negatives"], len(near)
    for cat, ids, exp, kind in near[:COUNTS["near_negatives"]]:
        add("near_negatives", cat, ids, {"status": exp, "never": "matches"}, kind)

    # ---- ambiguous: never cleared
    amb = _ambiguous()
    assert len(amb) == COUNTS["ambiguous"], len(amb)
    for cat, ids, exp, kind, env in amb:
        add("ambiguous", cat, ids, {"status": exp, "never": "no_match"}, kind, env)

    counts = {}
    for s in out:
        counts[s["class"]] = counts.get(s["class"], 0) + 1
    assert counts == COUNTS, counts
    return {"dataset_version": DATASET_VERSION, "seed": seed, "fixture_version": S.FIXTURE_VERSION,
            "sample_source": f"synthetic, fictional, generated by eval/recallcheck/gen.py seed {seed}",
            "counts": counts, "samples": out}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--out", default=str(ROOT / "eval" / "recallcheck" / "data" / "samples-200.json"))
    a = ap.parse_args()
    data = build(a.seed)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {len(data['samples'])} samples to {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
