"""The official lists every answer comes from, shipped inside the package and loaded once.

Each file names its source, the page it was copied from and the day of the copy (`snapshot`). `registration_rows()`
gives the rows for core/controls.register_source, so a list can be switched off or go stale on its own.
"""
from __future__ import annotations

import functools
import json
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
MAX_AGE_DAYS = 365
# registered source name -> file
FILES = {
    "aspca_plants_cat": "aspca_plants_cat.json",
    "aspca_plants_dog": "aspca_plants_dog.json",
    "aspca_pet_foods": "aspca_pet_foods.json",
    "fda_major_allergens": "fda_major_allergens.json",
}
PLANT_SOURCE = {"cat": "aspca_plants_cat", "dog": "aspca_plants_dog"}
FOOD_SOURCE = "aspca_pet_foods"
ALLERGEN_SOURCE = "fda_major_allergens"
LABEL_SOURCE = "openfda_drug_labels"      # never shipped: pasted by the buyer or looked up live (labels.py)


@functools.lru_cache(maxsize=None)
def load(source: str) -> dict:
    with open(DATA / FILES[source], encoding="utf-8") as f:
        return json.load(f)


def plants(pet: str) -> dict:
    return load(PLANT_SOURCE[pet])


def foods() -> dict:
    return load(FOOD_SOURCE)


def allergens() -> dict:
    return load(ALLERGEN_SOURCE)


def version(source: str) -> str:
    return "snapshot-" + load(source)["snapshot"]


def describe() -> list:
    out = []
    for source in FILES:
        d = load(source)
        entries = d.get("plants") or d.get("foods") or d.get("allergens") or []
        out.append({"source": source, "title": d["source"], "url": d["url"], "snapshot": d["snapshot"], "entries": len(entries),
                    "file": FILES[source]})
    return out


def registration_rows() -> list:
    rows = [{"source": s["source"], "version": "snapshot-" + s["snapshot"], "snapshot_at": s["snapshot"] + "T00:00:00Z",
             "max_age_days": MAX_AGE_DAYS, "coverage": f"{s['title']} ({s['entries']} entries), copied from {s['url']}",
             "permitted_use": "public_record"} for s in describe()]
    return rows
