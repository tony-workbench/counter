"""Is this plant or food safe for a cat or dog? Only the ASPCA lists answer.

- NO: any match on the ASPCA toxic list for that pet, or on ASPCA's People Foods to Avoid page.
- YES: the plant matches an entry on the ASPCA non-toxic list for that pet (by scientific name, or by a
  common name in the same genus or family), and nothing it could be is on a toxic list or missing from the lists.
- A plant whose species is not listed still counts as non-toxic when ASPCA lists at least two species of its
  genus, all non-toxic for this pet, and no plant of that genus is toxic on the cat or the dog list.
- Look-alikes the photo cannot rule out (could_also_be) are each checked as if they were shown.
- A yes from a photo also needs at least one part that alone tells the plant from toxic look-alikes
  (whole plant, flower, ...) to be in view; a close-up of some other part is not sure. Typed values carry no
  photo, so this one rule has nothing to check there.
- NOT SURE: anything else, including a plant or food that is on no list, and a common name with no scientific
  name beside it (common names are shared between plants).
"""
from __future__ import annotations

import functools
import re
from typing import Any

from . import lists
from .verdict import NO, NOT_SURE, YES, verdict

PETS = ("cat", "dog")
PARTS = ("whole plant", "leaves", "flower", "stem or trunk", "fruit", "bulb or roots")


def norm(s: Any) -> str:
    s = re.sub(r"[^a-z0-9 ]+", " ", str(s or "").lower().replace("&#039;", "'").replace("\u2019", "'").replace("'", ""))
    return re.sub(r"\s+", " ", s).strip()


def binomials(sci: str) -> tuple[set[str], set[str]]:
    """'Dracaena fragrans, D. deremensis' -> {'dracaena fragrans', 'dracaena deremensis'}; 'Alocasia spp.' -> genus."""
    species, genera = set(), set()
    genus = None
    for part in re.split(r"[,;]| and | or ", sci or ""):
        words = re.findall(r"[A-Za-z][A-Za-z\-]*\.?", part)
        if not words or part.strip().isupper():   # 'NONE LISTED'
            continue
        g = words[0]
        if g.endswith(".") and genus:          # 'D. deremensis' reuses the last genus
            g = genus
        elif g[0].isupper():
            genus = g = g.rstrip(".")
        elif len(words) > 1 and words[1][0].islower() and not g.endswith("."):
            genus = g        # an alternate name written in lower case: 'chrysalidocarpus lutescens'
        else:
            continue
        rest = [w for w in words[1:] if w.lower() not in ("x", "var.", "var", "subsp.", "cv.")]
        if not rest or rest[0].lower().rstrip(".") in ("spp", "sp", "species"):
            genera.add(g.lower())
        elif rest[0][0].islower() or (len(words) == 2 and rest[0].isalpha()):   # 'Citrus Aurantium' too
            species.add(f"{g.lower()} {rest[0].lower().rstrip('.')}")
    return species, genera


@functools.lru_cache(maxsize=None)
def index(pet: str) -> tuple[dict[str, list], dict[str, list], dict[str, list], dict[str, list]]:
    rows = lists.plants(pet)["plants"]
    by_species, by_genus, by_common, genus_rows = {}, {}, {}, {}
    for r in rows:
        sp, ge = binomials(r["scientific"])
        for s in sp:
            by_species.setdefault(s, []).append(r)
            genus_rows.setdefault(s.split()[0], []).append(r)
        for g in ge:
            by_genus.setdefault(g, []).append(r)
            genus_rows.setdefault(g, []).append(r)
        for n in [r["name"], *r["other_names"]]:
            if norm(n):
                by_common.setdefault(norm(n), []).append(r)
    return by_species, by_genus, by_common, genus_rows


def _texts(value: Any) -> list:
    return [str(x) for x in value if isinstance(x, str) and x.strip()] if isinstance(value, list) else []


def genus_of(name: Any) -> str:
    return (re.findall(r"[A-Za-z]+", name if isinstance(name, str) else "") or [""])[0].lower()


def _matches(pet: str, subject: dict, scientific: Any) -> tuple[list[dict], list[dict], list[dict]]:
    by_species, by_genus, by_common, genus_rows = index(pet)
    words = re.findall(r"[A-Za-z\-]+", scientific if isinstance(scientific, str) else "")
    genus = words[0].lower() if words else ""
    species = f"{genus} {words[1].lower()}" if len(words) > 1 and words[1][0].islower() and words[1] not in ("spp", "sp") else ""
    sci = list(by_species.get(species, [])) if species else []
    sci += [r for r in by_genus.get(genus, []) if r not in sci] if genus else []
    common = []
    for n in _texts(subject.get("common_names")):
        for r in by_common.get(norm(n), []):
            if r not in common:
                common.append(r)
    return sci, common, list(genus_rows.get(genus, []) if genus else [])


def plant_matches(pet: str, subject: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """(rows matched by scientific name or a synonym, rows matched by a common name, rows of the same genus)."""
    sci, common, genus = _matches(pet, subject, subject.get("scientific"))
    for other in _texts(subject.get("other_scientific")):   # synonyms match species, never a whole genus
        s2, _, _ = _matches(pet, subject, other)
        sci += [r for r in s2 if r not in sci and binomials(r["scientific"])[0]]
    return sci, common, genus


def food_matches(subject: dict) -> list:
    entries = {f["entry"].lower(): f for f in lists.foods()["foods"]}
    names = {norm(n): f for f in lists.foods()["foods"] for n in f["names"]}
    out = []
    for e in _texts(subject.get("food_entries")):
        f = entries.get(e.lower().strip())
        if f and f not in out:
            out.append(f)
    for n in _texts(subject.get("common_names")):
        f = names.get(norm(n))
        if f and f not in out:
            out.append(f)
    return out


def _genera(subject: dict) -> set:
    return {genus_of(x) for x in [subject.get("scientific"), *_texts(subject.get("other_scientific"))] if genus_of(x)}


def best(rows: list[dict], subject: dict) -> dict:
    """The row to cite: its main name is what the reader called it, else same genus, else a shared other name."""
    said = {norm(n) for n in _texts(subject.get("common_names"))}
    genera = _genera(subject)

    def rank(r: dict) -> int:
        if norm(r["name"]) in said:
            return 0
        if genus_of(r["scientific"]) in genera:
            return 1
        return 2 if said & {norm(n) for n in r["other_names"]} else 3
    return min(rows, key=rank)


def listed_as(row: dict, what: str) -> str:
    """' (as Prayer Plant)' when ASPCA lists it under another name; nothing when the names agree."""
    return "" if norm(row["name"]) == norm(what) else f" (as {row['name']})"


def genus_safe(pet: str, subject: dict) -> list:
    """Non-toxic rows of the subject's genus when the genus rule above holds, else []."""
    genus = genus_of(subject.get("scientific"))
    if not genus:
        return []
    rows = {p: index(p)[3].get(genus, []) + [r for r in index(p)[1].get(genus, []) if r not in index(p)[3].get(genus, [])]
            for p in PETS}
    if any(r["toxic"] for p in PETS for r in rows[p]):
        return []
    mine = rows[pet]   # ASPCA's family column has typos and old families, so the genus name alone is used
    species = set()
    for r in mine:
        sp, ge = binomials(r["scientific"])
        species |= {x for x in sp if x.split()[0] == genus} | ({"*"} if genus in ge else set())
    return mine if len(species) >= 2 else []


def parts_missing(subject: dict) -> list:
    """[] when at least one part that alone tells the plant from toxic look-alikes is visible, else the parts to show.
    Only the fixed part names count, so a made-up part cannot pass."""
    def named(key: str) -> list[str]:
        return [norm(x) for x in _texts(subject.get(key)) if norm(x) in PARTS]
    enough, seen = named("parts_enough"), set(named("parts_visible"))
    if not enough:
        return ["parts that identify it"]
    return [] if any(x in seen for x in enough) else enough


def label(subject: dict) -> str:
    names = _texts(subject.get("common_names"))
    sci = subject.get("scientific")
    return (names[0] if names else sci if isinstance(sci, str) else "") or "this"


def _row(r: dict) -> dict:
    return {"name": r["name"], "scientific": r["scientific"], "toxic": r["toxic"], "url": r["url"]}


def _with_look_alikes(given: list[dict]) -> tuple[list[dict], list[dict]] | None:
    """(every thing the photo could show, the things it was read as), or None when a look-alike list cannot be used.
    Every thing it could be is checked, as if it were in the photo."""
    subjects, mains = [], []
    for s in given:
        alike = s.get("could_also_be") or []
        if not isinstance(alike, list) or any(not isinstance(c, dict) for c in alike):
            return None
        mains.append(s)
        subjects.append(s)
        subjects += [{"type": s.get("type"), **c} for c in alike]
    return subjects, mains


def _plant_rows(pet: str, s: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """(toxic rows, non-toxic rows, non-toxic rows matched by a common name only) of one plant on this pet's list."""
    if not (s.get("type") == "plant" or s.get("scientific")):
        return [], [], []
    sci, common, _ = plant_matches(pet, s)
    genera = _genera(s)
    first = norm((_texts(s.get("common_names")) or [""])[0])
    # a common name alone says toxic when it is the main name given, or the genus agrees, or no genus was given
    toxic = [r for r in sci if r["toxic"]] + [
        r for r in common if r["toxic"] and r not in sci and (
            not genera or genus_of(r["scientific"]) in genera
            or first in {norm(n) for n in [r["name"], *r["other_names"]]})]
    family = norm(s.get("family")).split(" ")[0]
    # an exact common name says non-toxic only within the same genus or family
    ok = [r for r in sci if not r["toxic"]] + [
        r for r in common if not r["toxic"] and r not in sci and (
            genus_of(r["scientific"]) in genera or (family and norm(r.get("family")) == family))]
    by_name_only = [r for r in common if not r["toxic"] and r not in ok]
    return toxic, ok, by_name_only


def _placed(pet: str, s: dict, plant_list: str) -> dict | tuple:
    """A no when this subject is on a toxic list or is a food to avoid; otherwise (subject, the non-toxic rows it
    rests on, whether they come from the genus rule, the rows matched by a common name only)."""
    what = label(s)
    toxic, ok, by_name_only = _plant_rows(pet, s)
    if toxic:
        r = best(toxic, s)
        return verdict("pets", NO, f"{what.capitalize()} is on the ASPCA list of plants toxic to {pet}s{listed_as(r, what)}.",
                       source=r["url"], what=what, list=plant_list, entry=_row(r))
    foods = food_matches(s)
    if foods:
        f = foods[0]
        return verdict("pets", NO, f"ASPCA lists {f['entry'].lower()} as a food to keep away from pets.",
                       source=lists.foods()["url"], quote=f["quote"], what=what, list=lists.FOOD_SOURCE, entry={"name": f["entry"]})
    by_genus = [] if ok or s.get("type") == "food" else genus_safe(pet, s)
    return (s, ok or by_genus, bool(by_genus), by_name_only)


def _not_toxic(pet: str, what: str, mains: list[dict], safe: list[tuple], unknown: list[tuple], typed: bool) -> dict:
    """The answer for a clear photo with nothing toxic in it: yes only when everything it shows is listed as non-toxic."""
    plant_list, plant_url = lists.PLANT_SOURCE[pet], lists.plants(pet)["url"]
    gaps = [] if typed else [(s, parts_missing(s)) for s in mains if s.get("type") == "plant" or s.get("scientific")]
    gap_subject, missing = next(((s, m) for s, m in gaps if m), (None, []))
    if unknown:
        named = unknown[0][3]
        if named and not _genera(unknown[0][0]):
            r = best(named, unknown[0][0])
            return verdict("pets", NOT_SURE, f"{what.capitalize()} is the name of an ASPCA non-toxic entry ({r['scientific']}), but plants "
                                             "share common names. Give the scientific name to be sure.",
                           source=plant_url, what=what, list=plant_list,
                           ask=("shows", f"What is the scientific name of this plant? ASPCA lists {r['name']} as {r['scientific']}."))
    elif safe and missing:
        return verdict("pets", NOT_SURE, f"The photo doesn't show the {' or '.join(missing)}, which tells {label(gap_subject)} from toxic "
                                         "look-alikes. Send a photo that shows it.", source=plant_url, what=what, list=plant_list)
    elif safe:
        r = best(safe[0][1], safe[0][0])
        if safe[0][2]:
            g = genus_of(r["scientific"]).capitalize()
            return verdict("pets", YES, f"{what.capitalize()} is a {g}, and every {g} on the ASPCA list is non-toxic to {pet}s.",
                           source=r["url"], what=what, list=plant_list, entry=_row(r))
        return verdict("pets", YES, f"{what.capitalize()} is on the ASPCA list of plants non-toxic to {pet}s{listed_as(r, what)}.",
                       source=r["url"], what=what, list=plant_list, entry=_row(r))
    return verdict("pets", NOT_SURE, f"{what.capitalize()} is not on the ASPCA lists. Ask a vet.",
                   source=plant_url, what=what, list=plant_list)


def decide(fields: dict, pet: str | None, typed: bool = False) -> dict:
    """`typed` is True when the buyer typed what the item is: there is no photo to be unclear or to hide a part."""
    if pet not in PETS:
        return verdict("pets", NOT_SURE, "Tell me if this is for a cat or a dog.", ask=("pets", "Is this for a cat, a dog or both?"))
    plant_list = lists.PLANT_SOURCE[pet]
    given = fields.get("subjects") or []
    if not isinstance(given, list) or any(not isinstance(s, dict) for s in given):
        return verdict("pets", NOT_SURE, "I couldn't use what I read about the photo. Ask a vet.")
    expanded = _with_look_alikes(given)
    if expanded is None:
        return verdict("pets", NOT_SURE, "I couldn't use the look-alikes I read. Ask a vet.")
    subjects, mains = expanded
    if not subjects:
        return verdict("pets", NOT_SURE, "I can't tell what this is. Ask a vet.",
                       ask=("shows", "What is it? Give the plant's or food's name, and the scientific name if you know it."))
    plant_url = lists.plants(pet)["url"]
    safe, unknown = [], []
    for s in subjects:                       # any subject on a toxic list makes the whole photo a no
        placed = _placed(pet, s, plant_list)
        if isinstance(placed, dict):
            return placed
        (safe if placed[1] else unknown).append(placed)
    what = label(subjects[0])
    clear = fields.get("clear") is True or (typed and fields.get("clear") is None)
    if not clear:
        return verdict("pets", NOT_SURE, "I can't tell exactly what this is. Ask a vet.", what=what)
    if unknown and unknown[0][0] is not subjects[0]:
        return verdict("pets", NOT_SURE, f"It could also be {label(unknown[0][0])}, which is not on the ASPCA lists. Ask a vet.",
                       source=plant_url, what=what, list=plant_list)
    return _not_toxic(pet, what, mains, safe, unknown, typed)
