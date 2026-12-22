"""Does this food label contain my allergen? Only the FDA's nine major food allergens.

- NO: the copied ingredient list or "Contains" line names one of the person's allergens, either by
  the name the FDA requires on the label (milk, egg, wheat, soy, sesame, peanuts, the twelve tree
  nuts the FDA lists, fish, shellfish), or because the reader marked an ingredient as coming from it.
- NOT SURE: the list is unreadable, not fully visible, not in English or of unstated language; an allergen name
  sits inside a longer word (buttermilk); the person named an allergen outside the nine; the only mention is a
  "may contain" warning; the reader tagged an ingredient that can't be matched to the label; or the Contains line
  names something (such as a fish species) that is not one of the FDA names.
- YES: the whole list was read and none of the above.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from . import lists
from .verdict import NO, NOT_SURE, YES, verdict

NINE = ("milk", "egg", "fish", "shellfish", "tree nuts", "peanuts", "wheat", "soy", "sesame")
SELF = "Check the label yourself."


def label_names(allergen: str) -> list:
    return lists.allergens()["allergens"][allergen]["label_names"]


def canonical(name: Any) -> str:
    """The buyer's word for an allergy as one of the nine when it is that allergen's own FDA name ("peanut", "eggs",
    "soybeans"); a single tree nut, or anything else, stays as typed and is outside the nine."""
    n = re.sub(r"\s+", " ", str(name or "").strip().lower())
    if n in NINE:
        return n
    for a in NINE:
        if a != "tree nuts" and n in label_names(a):
            return a
    return {"tree nut": "tree nuts", "eggs": "egg", "crustacean shellfish": "shellfish"}.get(n, n)


def mentions(text: Any, allergen: str) -> str | None:
    """The first FDA label name of this allergen that appears as a whole word in text, or None."""
    low = str(text or "").lower()
    for name in label_names(allergen):
        if re.search(rf"(?<![a-z]){re.escape(name)}(?![a-z])", low):
            return name
    return None


def inside_word(text: Any, allergen: str) -> str | None:
    """An FDA label name of this allergen found inside a longer word (buttermilk, soymilk), or None."""
    low = str(text or "").lower()
    for name in label_names(allergen):
        if re.search(rf"[a-z]{re.escape(name)}|{re.escape(name)}[a-z]", low):
            return name
    return None


def squash(t: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(t).lower()).strip()


def contains_items(contains: str) -> list:
    body = re.sub(r"(?i)^\s*contains\s*:?", "", contains or "")
    return [c.strip(" .") for c in re.split(r",|;|\band\b|\(|\)", body) if c.strip(" .")]


def _text(fields: dict, key: str) -> str:
    v = fields.get(key)
    return v if isinstance(v, str) else ""


def _named(mine: list[str], text: str, contains: str, ingredients: list[dict], more: dict[str, Any]) -> dict | None:
    """The answer when the label names one of the person's allergens, or an ingredient is said to come from one."""
    for a in mine:
        if a not in NINE:
            continue
        if mentions(contains, a):
            line = contains.strip().rstrip(".")
            return verdict("allergens", NO, f"Contains {a}: the label says \u201c{line}\u201d.", quote=contains.strip(), what=a, **more)
        hit = mentions(text, a)
        if hit:
            where = next((str(i.get("text")).strip() for i in ingredients if mentions(str(i.get("text", "")), a)), hit)
            return verdict("allergens", NO, f"Contains {a}: \u201c{where}\u201d.", quote=where, what=a, **more)
        for ing in ingredients:
            if str(ing.get("allergen") or "").lower() == a and str(ing.get("text", "")).strip():
                if squash(ing["text"]) in squash(text):
                    return verdict("allergens", NO, f"Contains {a}: \u201c{str(ing['text']).strip()}\u201d.", quote=str(ing["text"]).strip(),
                                   what=a, **more)
                return verdict("allergens", NOT_SURE, f"An ingredient may come from {a}, but I can't match it to the label. " + SELF,
                               what=a, **more)
    return None


def _doubt(fields: dict, mine: list[str], text: str, contains: str, ingredients: list[dict], more: dict[str, Any]) -> dict | None:
    """The first reason a label that names none of the person's allergens still cannot be called free of them, or None."""
    tagged = {str(i.get("allergen")).lower() for i in ingredients if i.get("allergen")}
    odd = sorted(t for t in tagged if t not in NINE and t not in ("none", "null", ""))
    if odd:   # the reader tagged an ingredient with an allergen name that is not one of the nine
        return verdict("allergens", NOT_SURE, f"An ingredient may come from {odd[0]}. " + SELF, **more)
    unplaced = [c for c in contains_items(contains) if not any(mentions(c, n) for n in NINE)]
    if unplaced:   # by law the Contains line names major allergens; a species name (cod, shrimp) that can't be placed is doubt
        return verdict("allergens", NOT_SURE, f"The Contains line names {unplaced[0]}, which I can't place. " + SELF, **more)
    if fields.get("complete") is not True:
        return verdict("allergens", NOT_SURE, "Part of the ingredient list is hidden. Check the whole label.")
    for a in mine:
        part = inside_word(text, a) if a in NINE else None
        if part:   # "buttermilk" names milk without the word standing alone
            return verdict("allergens", NOT_SURE, f"An ingredient word contains \u201c{part}\u201d. Check whether it comes from {a}.",
                           what=a, **more)
    may = _text(fields, "may_contain_statement")
    for a in mine:
        if a in NINE and mentions(may, a):
            return verdict("allergens", NOT_SURE, f"The label says it may contain {a}.", quote=may.strip(), what=a, **more)
    species = [a for a in mine if a in ("fish", "shellfish")]
    if species:   # FDA lets a label name only the species (pollock, shrimp) in the ingredient list
        return verdict("allergens", NOT_SURE, f"Labels may name {species[0]} only by species, so I can't rule it out. " + SELF,
                       what=species[0], **more)
    return None


def decide(fields: dict, allergies: Optional[list]) -> dict:
    src = lists.allergens()["url"]
    more = {"source": src, "list": lists.ALLERGEN_SOURCE}
    mine = [canonical(a) for a in (allergies or []) if str(a or "").strip()]
    if not mine:
        return verdict("allergens", NOT_SURE, "Tell me your allergies first.", ask=("allergies", "Which food allergies should I check for?"))
    outside = [a for a in mine if a not in NINE]
    text = _text(fields, "ingredients_text")
    if fields.get("readable") is not True or not text.strip():
        return verdict("allergens", NOT_SURE, "I can't read the ingredient list. " + SELF,
                       ask=("shows", "Type the ingredient list and the Contains line exactly as printed."))
    lang = _text(fields, "language").lower().strip()
    if not (lang.startswith("en") or "english" in lang):
        return verdict("allergens", NOT_SURE, "The label isn't in English, and I only match the FDA's English names. " + SELF, **more)
    contains = _text(fields, "contains_statement")
    ingredients = [i for i in fields.get("ingredients") or [] if isinstance(i, dict)] if isinstance(fields.get("ingredients"), list) else []
    found = _named(mine, text, contains, ingredients, more) or _doubt(fields, mine, text, contains, ingredients, more)
    if found:
        return found
    if outside:
        return verdict("allergens", NOT_SURE, f"I only check the FDA's nine major allergens, not {', '.join(outside)}.", **more)
    return verdict("allergens", YES, f"No {', '.join(mine)} in the ingredients or warnings.", **more)
