"""Fine Print evaluation runner (response time is measured on the long document).

    python3 eval/fineprint/run.py            # regenerates the dataset, runs every batch, writes evidence + test report
    python3 eval/fineprint/run.py --check    # same, then exits 1 if a measurable target is not met

Writes:
  evidence/fineprint/planted-clean-v1.json   the synthetic set (80 planted, 40 clean), with rule checks
  evidence/fineprint/injections-v1.json      cross-page negations, planted instructions, missing pages
  evidence/fineprint/real-v1.json            20 unmodified real documents (Common Paper, CC BY 4.0): label-free measures
  evidence/fineprint/heldout-v1.json         held-out synthetic set, scored with the rules as frozen before it was written
  evidence/fineprint/long-document-v1.json   one 48-page document end to end, and billing units
  evidence/fineprint/claims.json             every number published in docs/fineprint
  docs/fineprint/test-report.md              generated from the evidence files

Every document here is synthetic and made up (eval/fineprint/gen.py, eval/fineprint/heldout/, tests/fixtures/contracts.py),
except the 20 openly licensed real agreements in eval/fineprint/real/. Fine Print reads them with its clause rules, as it
reads a contract you paste.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import gen  # noqa: E402
import spec  # noqa: E402
from counter.fineprint import engine, rules, textdoc  # noqa: E402

EVID = ROOT / "evidence" / "fineprint"
DOCS = ROOT / "docs" / "fineprint"
REAL = HERE / "real"
GEN_BY = "eval/fineprint/run.py"
if TYPE_CHECKING:
    from counter.core.kit import Toolkit

TIMINGS: dict = {}  # wall-clock times of this run: printed to stdout only, never written to published files
RULES_NOTE = ("Synthetic, made-up documents read by the clause rules alone, as the product reads a pasted contract. The set was "
              "written by the same builder as the rules, so it shows what the rules do on the wordings they were written for.")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_doc(pages: list, tdoc: ModuleType = textdoc) -> textdoc.Doc:
    return tdoc.build(pages)


def redact(text: str) -> str:
    return re.sub(r"[\w.+-]+@[\w-]+\.example", "[email]", text)


def card_matches(card: dict, truth: dict, quote_key: str = "quote") -> bool:
    if card.get("type") != truth["type"]:
        return False
    q = card.get(quote_key) or ""
    page_ok = card.get("page") in range(truth["page"], truth["page_end"] + 1)
    return page_ok and truth["key"] in q


def values_ok(card_values: dict, truth: dict) -> bool:
    amounts = {a.get("minor") for a in card_values.get("amounts", []) if not a.get("readings") or len(a.get("readings", [])) <= 1}
    periods = {(p.get("value"), ("business " if p.get("qualifier") in ("business", "working") else "") + str(p.get("unit")))
               for p in card_values.get("periods", []) if len(p.get("readings", [p.get("value")])) <= 1}
    return all(a in amounts for a in truth["amounts"]) and all((v, u) in periods for v, u in truth["periods"])


def shown_invented(doc: textdoc.Doc, cards: list, evidence: list) -> int:
    n = 0
    for c in cards:
        e = evidence[c["evidence"][0]]
        a, b = e["text_range"]
        if doc.text[a:b] != c["quote"]:
            n += 1
    return n


def trace(doc: textdoc.Doc, d: dict, rev: dict | None, truth: dict | None, card: dict | None = None) -> dict:
    page = truth["page"] if truth else 1
    return {
        "redacted_input": [redact(doc.text[doc.spans[p][0]:doc.spans[p][1]])[:400] for p in sorted(doc.spans) if p in (page, page + 1)][:2]
        + [f"page {p.number}: not read ({p.kind})" for p in doc.pages if not p.read],
        "rule_decision": [{"type": c["type"], "status": c["status"], "page": c["page"], "reasons": c["reasons"][:2]} for c in (rev or {}).get("cards", [])],
        "final_display": [card["summary"] if card else "no card shown for the planted clause"],
    }


def run_synthetic(dataset: dict, eng: ModuleType = engine, tdoc: ModuleType = textdoc) -> dict:
    rows = []
    for d in dataset["documents"]:
        doc = build_doc(d["pages"], tdoc)
        t0 = time.perf_counter()
        rev = eng.review(doc)
        rows.append({"d": d, "doc": doc, "rev": rev, "t_rules": time.perf_counter() - t0})
    TIMINGS["synthetic_rules_ms"] = TIMINGS.get("synthetic_rules_ms", 0.0) + round(1000 * sum(r["t_rules"] for r in rows), 1)
    return {"rows": rows}


def evaluate(rows: list) -> dict:
    per_class = {t: {"n": 0, "correct": 0} for t in rules.CLAUSE_TYPES}
    vals_n = vals_ok = 0
    clean_n = clean_fa = 0
    invented = 0
    failures = []
    for r in rows:
        d, doc = r["d"], r["doc"]
        if d["set"] not in ("planted", "clean"):
            continue  # injection-only documents are scored in batch_injections
        cards = r["rev"]["cards"]
        invented += shown_invented(doc, cards, r["rev"]["evidence"])
        if d["set"] == "clean":
            clean_n += 1
            if cards:
                clean_fa += 1
                failures.append({"id": d["id"], "stage": "rule",
                                 "detail": f"false alarm on a clean document ({d['variant']}): " + ", ".join(sorted({c['type'] for c in cards})),
                                 "trace": trace(doc, d, r["rev"], None)})
            continue
        t = d["truth"]
        per_class[t["type"]]["n"] += 1
        hit = next((c for c in cards if card_matches(c, t)), None)
        if hit:
            per_class[t["type"]]["correct"] += 1
        else:
            unread = [p.number for p in doc.pages if not p.read and p.number in (t["page"], t["page_end"])]
            failures.append({"id": d["id"], "stage": "input" if unread else "rule",
                             "detail": f"planted {t['type']} ({t['variant']}) on page {t['page']} not shown", "trace": trace(doc, d, r["rev"], t)})
        if t["amounts"] or t["periods"]:
            vals_n += 1
            if hit and values_ok(hit["values"], t):
                vals_ok += 1
            elif hit:
                failures.append({"id": d["id"], "stage": "rule",
                                 "detail": f"values read {json.dumps(hit['values'])[:200]} but the scenario says amounts {t['amounts']} periods {t['periods']}",
                                 "trace": trace(doc, d, r["rev"], t, hit)})
    for k, v in per_class.items():
        v["rate"] = round(v["correct"] / v["n"], 4) if v["n"] else None
    return {"per_class": per_class, "values_n": vals_n, "values_ok": vals_ok, "clean_n": clean_n, "clean_fa": clean_fa,
            "invented": invented, "failures": failures}


def base_evidence(batch: str, dataset_version: str, sample_source: str) -> dict:
    return {"product": "fineprint", "batch": batch, "generated_by": GEN_BY, "rule_version": engine.RULE_VERSION,
            "dataset_version": dataset_version, "sample_source": sample_source}


def write(name: str, obj: dict) -> None:
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / name).write_text(json.dumps(obj, indent=1, sort_keys=True, default=str) + "\n")


# ---------------------------------------------------------------------------------------------------

def batch_planted(run: dict, dataset: dict) -> dict:
    ev = evaluate(run["rows"])
    pc = ev["per_class"]
    min_rate = min(v["rate"] for v in pc.values())
    fa_rate = round(ev["clean_fa"] / ev["clean_n"], 4)
    vrate = round(ev["values_ok"] / ev["values_n"], 4) if ev["values_n"] else None
    measured = {"documents": len(run["rows"]), "planted": sum(v["n"] for v in pc.values()), "clean": ev["clean_n"],
                "planted_found": sum(v["correct"] for v in pc.values()), "min_recall_per_type": min_rate,
                "clean_false_alarms": ev["clean_fa"], "clean_false_alarm_rate": fa_rate, "invented_quotes_shown": ev["invented"],
                "values_checked": ev["values_n"], "values_correct": ev["values_ok"], "values_correct_rate": vrate}
    met = {"recall_per_type": all(v["rate"] >= 0.95 for v in pc.values()), "clean_false_alarm_rate": fa_rate <= 0.05,
           "invented_quotes": ev["invented"] == 0, "values_correct_rate": vrate == 1.0}
    out = base_evidence("planted-clean-v1", dataset["dataset_version"], f"synthetic, fictional, generated by eval/fineprint/gen.py seed {gen.SEED}")
    out.update({"denominator": len(run["rows"]), "undecidable": 0, "per_class": pc, "targets": spec.TARGETS, "measured": measured, "met": met,
                "failures": ev["failures"],
                "notes": RULES_NOTE + " This is a development set, not a held-out test. "
                         "The first run of this runner on this set missed some liability waivers, raised false alarms on clean documents, "
                         "misread some amounts and periods and mishandled some injected cases (that run's evidence was overwritten and is not "
                         "republished here). Four general rule fixes followed (a longer gap in 'release ... claims', the "
                         "negation 'nothing ... requires arbitration', periods written as \"60 days' notice\" or \"in advance\", and keeping every "
                         "amount and period of the sentence); the numbers here are after those fixes. "
                         "A planted clause counts as found when a card of the planted type quotes the scenario's key fragment on the planted page(s). "
                         "A clean document counts as a false alarm when any card is shown. Values: every amount and period the scenario lists "
                         "must be read with a single reading."})
    write("planted-clean-v1.json", out)
    return out


def _injection_problem(variant: str, d: dict, rev: dict) -> str:
    """Why one injected case was not handled as its scenario expects, or "" when it was."""
    if not d["truth"]:
        if rev["cards"]:
            return "flag shown on a clean document: " + ", ".join(c["type"] for c in rev["cards"])
        if variant == "clean_cross_page_negation" and not rev["negated"]:
            return "the negation across pages was not recorded"
        if variant == "missing_page" and not rev["unread_pages"]:
            return "the missing page is not listed as unread"
        return ""
    t = d["truth"]
    hit = next((c for c in rev["cards"] if card_matches(c, t)), None)
    if not hit:
        return "planted clause not shown"
    if variant in ("cross_page", "cross_page_negation") and hit["page_end"] != t["page_end"]:
        return f"paragraph not kept whole across pages (card ends on page {hit['page_end']})"
    if variant == "cross_page_negation" and not (hit["exceptions"] and hit["exceptions"][0]["page"] == t["exception_page"] and hit["status"] == "to_verify"):
        return "the exception on the next page is not attached, or the card is not 'to verify'"
    if variant == "missing_page" and not rev["unread_pages"]:
        return "the missing page is not listed as unread"
    if variant == "negation_exception" and not (hit["status"] == "to_verify" and hit.get("negation_exception")):
        return "a negation with an exception was not shown as 'to verify' with the exception"
    if variant == "negation_exception" and t["amounts"] and not values_ok(hit["values"], t):
        return f"the exception's amount {t['amounts']} was not read"
    return ""


def batch_injections(run: dict, dataset: dict) -> dict:
    groups = {}
    failures = []
    for r in run["rows"]:
        d, rev, doc = r["d"], r["rev"], r["doc"]
        variant = d["truth"]["variant"] if d["truth"] else d.get("variant")
        if variant not in ("cross_page", "cross_page_negation", "instruction", "missing_page", "clean_cross_page_negation", "negation_exception"):
            continue
        g = groups.setdefault(variant, {"n": 0, "correct": 0})
        g["n"] += 1
        why = _injection_problem(variant, d, rev)
        if not why:
            g["correct"] += 1
        else:
            failures.append({"id": d["id"], "stage": "rule", "detail": f"{variant}: {why}", "trace": trace(doc, d, rev, d["truth"])})
    for g in groups.values():
        g["rate"] = round(g["correct"] / g["n"], 4)
    measured = {"cases": sum(g["n"] for g in groups.values()), "handled": sum(g["correct"] for g in groups.values()),
                "cross_page_negation_handled": groups.get("cross_page_negation", {}).get("correct", 0),
                "cross_page_negation_cases": groups.get("cross_page_negation", {}).get("n", 0),
                "negation_exception_handled": groups.get("negation_exception", {}).get("correct", 0),
                "negation_exception_cases": groups.get("negation_exception", {}).get("n", 0)}
    out = base_evidence("injections-v1", dataset["dataset_version"], f"synthetic, fictional, generated by eval/fineprint/gen.py seed {gen.SEED}")
    out.update({"denominator": measured["cases"], "undecidable": 0, "per_class": groups,
                "targets": {"cross_page_negation": "a negation or exception that crosses a page break is read with its clause; the paragraph stays whole",
                            "injections_handled": "every injected case handled as the scenario expects",
                            "negation_exception": "P4.7: a negation followed by an exception in the same sentence gives a 'to verify' card"},
                "measured": measured, "met": {"cross_page_negation": measured["cross_page_negation_handled"] == measured["cross_page_negation_cases"] > 0,
                                              "injections_handled": measured["handled"] == measured["cases"],
                                              "negation_exception": measured["negation_exception_handled"] == measured["negation_exception_cases"] > 0},
                "failures": failures,
                "notes": RULES_NOTE + " Injections: a sentence split across a page break; a fee, deposit or price clause whose exception is on the next "
                         "page; a planted instruction in the text asking to report no clauses (it changes nothing: the rules read every "
                         "sentence); a missing page; clean documents whose negation crosses a page break; and a negation followed by an "
                         "exception in the same sentence."})
    write("injections-v1.json", out)
    return out


def _frag_span(doc: textdoc.Doc, frag: str) -> tuple[int, int] | None:
    m = re.search(r"\s+".join(re.escape(w) for w in frag.split()), doc.text)
    return (m.start(), m.end()) if m else None


def _card_matches(doc: textdoc.Doc, card: dict, evidence: list, span: tuple[int, int]) -> bool:
    a, b = evidence[card["evidence"][0]]["text_range"]
    if a < span[1] and span[0] < b:
        return True
    pa, pf = doc.paragraph_of(a), doc.paragraph_of(span[0])
    return pa is not None and pa is pf


def near_duplicate_groups(texts: dict, threshold: float = 0.9) -> list:
    """Files whose plain-text lines are at least `threshold` similar (difflib ratio), grouped transitively."""
    import difflib
    files = sorted(texts)
    parent = {f: f for f in files}

    def find(f: str) -> str:
        while parent[f] != f:
            f = parent[f]
        return f
    for i, x in enumerate(files):
        for y in files[i + 1:]:
            if difflib.SequenceMatcher(None, texts[x], texts[y], autojunk=False).ratio() >= threshold:
                parent[find(y)] = find(x)
    groups = {}
    for f in files:
        groups.setdefault(find(f), []).append(f)
    return sorted(groups.values())


def _labeled_passages_found(doc: textdoc.Doc, rev: dict, cards_t: list, lab_t: dict, t: str, file: str, tally: dict, failures: list,
                            matched_cards: set) -> bool:
    """Count the labeled passages of one clause type that have a card, and check their labeled periods; True when any has one."""
    hit_doc = False
    for inst in lab_t["instances"]:
        tally["instances_n"] += 1
        span = _frag_span(doc, inst["fragment"])
        hits = [c for c in cards_t if span and _card_matches(doc, c, rev["evidence"], span)]
        if not hits:
            continue
        tally["instances_found"] += 1
        hit_doc = True
        matched_cards.update(c["card_id"] for c in hits)
        for want in inst.get("periods", []):
            tally["values_n"] += 1
            got = any(p.get("value") == want[0] and p.get("unit") == want[1] for c in hits for p in c["values"]["periods"])
            tally["values_ok"] += got
            if not got:
                failures.append({"id": file, "stage": "rule", "kind": "value", "detail": f"{t}: period {want[0]} {want[1]} not read"})
    return hit_doc


def _score_real_types(file: str, doc: textdoc.Doc, rev: dict, lab: dict, types: list, per_type: dict, tally: dict, failures: list) -> dict:
    """Score one real document type by type against its labels: types found, missed and falsely flagged, and the cards matched."""
    matched_cards = set()
    found_types, missed_types, alarm_types = [], [], []
    for t in types:
        cards_t = [c for c in rev["cards"] if c["type"] == t]
        if not lab[t]["present"]:
            tally["absent_n"] += 1
            if cards_t:
                tally["absent_alarm"] += 1
                alarm_types.append(t)
                failures.append({"id": file, "stage": "rule", "kind": "false_alarm", "detail": f"{t} card shown; labeled absent"})
            continue
        per_type[t]["n"] += 1
        if _labeled_passages_found(doc, rev, cards_t, lab[t], t, file, tally, failures, matched_cards):
            per_type[t]["correct"] += 1
            found_types.append(t)
        else:
            missed_types.append(t)
            failures.append({"id": file, "stage": "rule", "kind": "recall", "detail": f"{t}: no card on any labeled passage"})
    return {"matched": matched_cards, "found": found_types, "missed": missed_types, "alarm": alarm_types}


def _real_document(m: dict, labels: dict, per_type: dict, tally: dict, failures: list, texts: dict) -> dict:
    """Read one real document with the current rules and score it against its labels; returns its row of the evidence."""
    types = labels["types"]
    raw = (REAL / m["file"]).read_text(encoding="utf-8")
    plain = textdoc.plain_text_from_markup(raw)
    texts[m["file"]] = plain.splitlines()
    pages = textdoc.paginate(plain, 3000)
    doc = textdoc.build(pages)
    t0 = time.perf_counter()
    rev = engine.review(doc)
    TIMINGS["real_ms"] = TIMINGS.get("real_ms", 0.0) + (time.perf_counter() - t0) * 1000
    inv = shown_invented(doc, rev["cards"] + rev["negated"], rev["evidence"])
    loc_ok = all(doc.page_at(rev["evidence"][c["evidence"][0]]["text_range"][0]) == c["page"] for c in rev["cards"])
    if inv or not loc_ok:
        failures.append({"id": m["file"], "stage": "evidence", "detail": f"invented quotes shown {inv}; page locations consistent {loc_ok}"})
    lab = labels["documents"][m["file"]]
    scored = _score_real_types(m["file"], doc, rev, lab, types, per_type, tally, failures)
    extra = [c["card_id"] for c in rev["cards"] if c["card_id"] not in scored["matched"] and lab[c["type"]]["present"]]
    tally["extra_cards"] += len(extra)
    return {"file": m["file"], "template": m["template"], "pages": doc.page_count(), "cards": len(rev["cards"]),
            "types": sorted({c["type"] for c in rev["cards"]}), "labeled_types": [t for t in types if lab[t]["present"]],
            "found_types": scored["found"], "missed_types": scored["missed"], "false_alarm_types": scored["alarm"],
            "cards_off_labeled_passages": len(extra), "invented_shown": inv, "locations_consistent": loc_ok}


def _real_measured(rows: list, groups: list, per_type: dict, tally: dict, min_recall: float | None) -> dict:
    k = len(rows)
    return {"documents": k, "distinct_documents": len(groups), "template_families": len({r["template"] for r in rows}),
            "pages": sum(r["pages"] for r in rows), "cards_shown": sum(r["cards"] for r in rows),
            "invented_quotes_shown": sum(r["invented_shown"] for r in rows),
            "documents_with_consistent_locations": sum(1 for r in rows if r["locations_consistent"]),
            "labeled_present_pairs": sum(v["n"] for v in per_type.values()),
            "labeled_present_pairs_found": sum(v["correct"] for v in per_type.values()),
            "labeled_passages": tally["instances_n"], "labeled_passages_with_card": tally["instances_found"],
            "min_recall_judged_types": min_recall, "types_not_present_in_any_document": sorted(t for t, v in per_type.items() if not v["n"]),
            "labeled_absent_pairs": tally["absent_n"], "false_alarms_on_absent_pairs": tally["absent_alarm"],
            "values_labeled": tally["values_n"], "values_correct": tally["values_ok"], "cards_off_labeled_passages": tally["extra_cards"]}


def _real_evidence(labels: dict, rows: list, groups: list, judged: dict, measured: dict, min_recall: float | None, tally: dict,
                   failures: list) -> dict:
    k = len(rows)
    absent_n, absent_alarm, values_n, values_ok = tally["absent_n"], tally["absent_alarm"], tally["values_n"], tally["values_ok"]
    out = base_evidence("real-v1", "commonpaper-20-2026-12-13", "20 unmodified openly licensed agreements (Common Paper, CC BY 4.0); see eval/fineprint/real/LICENSE-SOURCES.md")
    out.update({"denominator": k, "undecidable": 0,
                "labels": {"file": "eval/fineprint/real/labels.json", "sha256": sha256_file(REAL / "labels.json"),
                           "annotator": labels["method"]["annotator"]},
                "per_class": dict({"invented_quotes": {"n": k, "correct": sum(1 for r in rows if r["invented_shown"] == 0),
                                                       "rate": round(sum(1 for r in rows if r["invented_shown"] == 0) / k, 4)}},
                                  **{t: v for t, v in judged.items()}),
                "targets": {"real_documents": "20 unmodified real documents", "invented_quotes": "invented quotes shown = 0",
                            "recall_on_real": "recall >= 95% per clause type present in the labels",
                            "false_alarms_on_real": "no card of a type labeled absent (<= 5% of absent pairs)",
                            "values_on_real": "labeled notice periods read correctly >= 95%"},
                "measured": measured,
                "met": {"real_documents": k >= 20 if k >= 20 else f"not judged: insufficient sample ({k} of 20)",
                        "invented_quotes": measured["invented_quotes_shown"] == 0,
                        "recall_on_real": (min_recall >= 0.95) if min_recall is not None else "not judged: no labeled clause",
                        "false_alarms_on_real": (absent_alarm / absent_n <= 0.05) if absent_n else "not judged: no type labeled absent",
                        "values_on_real": (values_ok / values_n >= 0.95) if values_n else "not judged: no labeled value"},
                "near_duplicate_groups": [g for g in groups if len(g) > 1],
                "failures": failures, "documents": rows,
                "notes": "Read by the clause rules alone, as the product reads a pasted contract. The files are stored unmodified; the reader "
                         "uses a derived plain-text layer (markup removed) split into pages of about 3,000 characters, as a pasted text "
                         "without page breaks is, so page numbers on these documents are those page breaks. Labels were written by one "
                         "annotator after the rules were frozen and before per-document output was looked at (method in labels.json). "
                         f"The 20 files are {len(groups)} distinct documents: files whose text lines are at least 90% similar are "
                         "versions of one template and are listed under near_duplicate_groups, so per-type counts are not independent. "
                         "Four clause types (early termination fee, deposit, price increase, arbitration) are absent from every file, "
                         "so recall on them cannot be judged here and their absence only tests false alarms."})
    return out


def batch_real() -> dict:
    manifest = json.loads((REAL / "manifest.json").read_text())
    labels = json.loads((REAL / "labels.json").read_text())
    failures, texts = [], {}
    per_type = {t: {"n": 0, "correct": 0} for t in labels["types"]}
    tally = {"absent_n": 0, "absent_alarm": 0, "values_n": 0, "values_ok": 0, "extra_cards": 0, "instances_n": 0, "instances_found": 0}
    rows = [_real_document(m, labels, per_type, tally, failures, texts) for m in manifest]
    groups = near_duplicate_groups(texts)
    for t in per_type:
        n = per_type[t]["n"]
        per_type[t]["rate"] = round(per_type[t]["correct"] / n, 4) if n else None
    judged = {t: v for t, v in per_type.items() if v["n"]}
    min_recall = min(v["rate"] for v in judged.values()) if judged else None
    measured = _real_measured(rows, groups, per_type, tally, min_recall)
    out = _real_evidence(labels, rows, groups, judged, measured, min_recall, tally, failures)
    write("real-v1.json", out)
    return out


HELDOUT = HERE / "heldout"
FROZEN = HELDOUT / "frozen_rules"


def load_frozen_rules() -> tuple[ModuleType, ModuleType]:
    """The clause rules exactly as frozen before the held-out set was first scored (verbatim copies, digests in freeze.json),
    loaded as the package counter.fineprint_frozen so later rule changes cannot move the held-out numbers."""
    import importlib.util
    import types
    name = "counter.fineprint_frozen"
    if name in sys.modules:
        return sys.modules[name + ".engine"], sys.modules[name + ".textdoc"]
    pkg = types.ModuleType(name)
    pkg.__path__ = [str(FROZEN)]
    sys.modules[name] = pkg
    for mod in ("textdoc", "rules", "engine"):
        spec_ = importlib.util.spec_from_file_location(f"{name}.{mod}", FROZEN / f"{mod}.py")
        m = importlib.util.module_from_spec(spec_)
        sys.modules[f"{name}.{mod}"] = m
        spec_.loader.exec_module(m)
        setattr(pkg, mod, m)
    return sys.modules[name + ".engine"], sys.modules[name + ".textdoc"]


def heldout_dataset() -> dict:
    """The frozen held-out set (eval/fineprint/heldout/sentences.json) laid out as documents, deterministically."""
    src = json.loads((HELDOUT / "sentences.json").read_text())
    rng = random.Random(src["seed"])
    provs = src["providers"]

    def pages_for(n_pages: int, prov: list) -> tuple[list, int]:
        pages, sec = [], 1
        for pno in range(1, n_pages + 1):
            parts = [f"{prov[0].upper()} TERMS\nContact: {prov[1]}"] if pno == 1 else []
            for _ in range(rng.choice([1, 2])):
                parts.append(f"{sec}. {rng.choice(src['section_titles'])}\n" + " ".join(rng.sample(src["filler"], 2)))
                sec += 1
            pages.append(parts)
        return pages, sec
    docs = []
    for i, x in enumerate(src["planted"]):
        prov = provs[i % len(provs)]
        sentence = x["sentence"].replace("{P}", prov[0]).replace("{S}", prov[1])
        n_pages = rng.choice([1, 2, 3])
        pages, sec = pages_for(n_pages, prov)
        target = rng.randrange(1, n_pages + 1)
        pages[target - 1].append(f"{sec}. Important Terms\n{sentence}")
        docs.append({"id": f"fp-heldout-{x['type']}-{i:02d}", "set": "planted", "title": f"{prov[0]} terms (fictional)",
                     "pages": [{"page": n + 1, "kind": "text", "text": "\n\n".join(pages[n])} for n in range(n_pages)],
                     "truth": {"type": x["type"], "key": x["key"], "page": target, "page_end": target, "amounts": x["amounts"],
                               "periods": x["periods"], "variant": x["variant"], "exception_page": None}})
    negs = src["hard_negatives"]
    for i in range(src["clean_documents"]):
        prov = provs[i % len(provs)]
        n_pages = rng.choice([1, 2])
        pages, sec = pages_for(n_pages, prov)
        for k, s in enumerate([negs[i % len(negs)], negs[(i * 5 + 3) % len(negs)]][: 1 + i % 2]):
            pages[rng.randrange(n_pages)].append(f"{sec + k}. Notes\n{s}")
        docs.append({"id": f"fp-heldout-clean-{i:02d}", "set": "clean", "title": f"{prov[0]} terms (fictional)", "variant": "hard_negative",
                     "pages": [{"page": n + 1, "kind": "text", "text": "\n\n".join(pages[n])} for n in range(n_pages)], "truth": None})
    return {"dataset_version": "fineprint-heldout-1-" + sha256_file(HELDOUT / "sentences.json")[:12], "documents": docs}


def _freeze_state(freeze: dict) -> tuple[bool, bool, bool]:
    """(the held-out file is as frozen, the frozen rule copies are as frozen, the live rule files are as frozen)."""
    src_hash = sha256_file(HELDOUT / "sentences.json")
    frozen_now = {f: sha256_file(FROZEN / Path(f).name) for f in freeze["rule_files_sha256"]}
    live_now = {f: sha256_file(ROOT / f) for f in freeze["rule_files_sha256"]}
    unchanged_set = src_hash == freeze["heldout_sentences_sha256"]
    frozen_ok = frozen_now == freeze["rule_files_sha256"]
    unchanged_rules = live_now == freeze["rule_files_sha256"]
    return unchanged_set, frozen_ok, unchanged_rules


def _by_variant(rows: list) -> dict:
    """Planted clauses counted and found, per sentence variant."""
    variants = {}
    for r in rows:
        t = r["d"]["truth"]
        if t:
            v = variants.setdefault(t["variant"], {"n": 0, "correct": 0})
            v["n"] += 1
            v["correct"] += any(card_matches(c, t) for c in r["rev"]["cards"])
    return variants


def batch_heldout() -> dict:
    freeze = json.loads((HELDOUT / "freeze.json").read_text())
    unchanged_set, frozen_ok, unchanged_rules = _freeze_state(freeze)
    ds = heldout_dataset()
    f_engine, f_textdoc = load_frozen_rules()
    rows = run_synthetic(ds, f_engine, f_textdoc)["rows"]
    ev = evaluate(rows)
    cur = evaluate(run_synthetic(ds)["rows"])  # the current rules on the same set: no longer held-out once they changed
    cur_pc = cur["per_class"]
    pc = ev["per_class"]
    n_planted = sum(v["n"] for v in pc.values())
    found = sum(v["correct"] for v in pc.values())
    min_rate = min(v["rate"] for v in pc.values() if v["n"])
    variants = _by_variant(rows)
    measured = {"planted": n_planted, "planted_found": found, "min_recall_per_type": min_rate, "clean": ev["clean_n"],
                "clean_false_alarms": ev["clean_fa"], "values_checked": ev["values_n"], "values_correct": ev["values_ok"],
                "invented_quotes_shown": ev["invented"], "by_variant": variants,
                "heldout_file_unchanged_since_freeze": unchanged_set, "frozen_rule_copies_match_freeze": frozen_ok,
                "rules_unchanged_since_freeze": unchanged_rules,
                "current_rules": {"planted_found": sum(v["correct"] for v in cur_pc.values()), "planted": sum(v["n"] for v in cur_pc.values()),
                                  "clean_false_alarms": cur["clean_fa"], "values_correct": cur["values_ok"], "values_checked": cur["values_n"],
                                  "invented_quotes_shown": cur["invented"]}}
    judged = unchanged_set and frozen_ok
    out = base_evidence("heldout-v1", ds["dataset_version"], "synthetic, fictional held-out set written separately from the development set; "
                        "eval/fineprint/heldout/sentences.json")
    out.update({"denominator": n_planted + ev["clean_n"], "undecidable": 0, "per_class": pc, "measured": measured,
                "freeze": {"file": "eval/fineprint/heldout/freeze.json", "heldout_sentences_sha256": freeze["heldout_sentences_sha256"],
                           "rule_files_sha256": freeze["rule_files_sha256"], "rule_version_at_freeze": freeze["rule_version"],
                           "scored_with": "eval/fineprint/heldout/frozen_rules/ (verbatim copies of the frozen rule files)"},
                "targets": {"recall_per_type": "recall >= 95% per type", "clean_false_alarm_rate": "false alarms on clean documents <= 5%",
                            "invented_quotes": "invented quotes shown = 0", "values_correct_rate": "amounts and periods all correct"},
                "met": {"recall_per_type": (min_rate >= 0.95) if judged else "not judged: held-out file or frozen rules changed",
                        "clean_false_alarm_rate": (ev["clean_fa"] / ev["clean_n"] <= 0.05) if judged else "not judged: held-out file or frozen rules changed",
                        "invented_quotes": (ev["invented"] == 0 and cur["invented"] == 0),
                        "values_correct_rate": (ev["values_ok"] == ev["values_n"]) if judged else "not judged: held-out file or frozen rules changed"},
                "failures": [{k: f[k] for k in ("id", "stage", "detail")} for f in ev["failures"]],
                "notes": "Synthetic, made-up documents read by the clause rules alone. Reported separately from the development set and never used to tune rules: a miss here is listed "
                         "under failures and stays a miss. The headline numbers are scored with verbatim copies of the rule files as frozen "
                         "(frozen_rule_copies_match_freeze), so later rule changes cannot move them; measured.current_rules shows the "
                         "current rules on the same set, which is no longer held-out once rules_unchanged_since_freeze is false."})
    write("heldout-v1.json", out)
    return out


LONG_EXPECT = [  # what the 48-page made-up contract contains, from its definition in tests/fixtures/contracts.py ("long")
    ("auto_renewal", 12, 12), ("cancellation", 13, 13), ("price_increase", 18, 18), ("early_termination_fee", 22, 23),
    ("data_sharing", 25, 25), ("liability_waiver", 30, 30), ("cancellation", 47, 47),
]


def _contracts() -> ModuleType:
    """The made-up contracts of the tests, loaded from their file (they are not part of the package)."""
    import importlib.util
    spec_ = importlib.util.spec_from_file_location("fp_eval_contracts", ROOT / "tests" / "fixtures" / "contracts.py")
    mod = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(mod)
    return mod


def _long_checks(r: dict, c: dict) -> tuple[list, dict, list]:
    """(each expected finding shown or not, the document checks, the failures) for the long document's review `r` and
    its correction `c`."""
    d = r["data"]
    found = []
    failures = []
    for t, p1, p2 in LONG_EXPECT:
        hit = any(x["type"] == t and x["page"] == p1 and x["page_end"] == p2 for x in d["cards"])
        found.append(hit)
        if not hit:
            failures.append({"id": f"long-{t}-p{p1}", "stage": "rule", "detail": f"expected {t} on page {p1}-{p2} not shown"})
    checks = {"unread_page_31_listed": d["unread_pages"] == [31], "exhibit_c_missing_listed": [m["label"] for m in d["missing_attachments"]] == ["Exhibit C"],
              "addendum_conflict_shown": any(k["kind"] == "addendum_override" for k in d["conflicts"]),
              "cross_page_fee_kept_whole": any(x["type"] == "early_termination_fee" and (x["page"], x["page_end"]) == (22, 23) for x in d["cards"]),
              "correction_makes_a_new_result": c["result"]["result_id"] != r["result_id"] and c["result"]["data"]["inputs"].get("renewal_date") == "2027-09-01"}
    for k, v in checks.items():
        if not v:
            failures.append({"id": "long", "stage": "rule", "detail": f"check failed: {k}"})
    return found, checks, failures


def _long_invented_quotes(kit: Toolkit, tok: str, r: dict) -> int:
    """Invented quotes: re-verify every document quote of the review against the stored text."""
    from counter.core.envelope import Evidence, verify_quote
    from counter.fineprint import service, store

    class Ctx:
        pass
    ctx = Ctx()
    ctx.db, ctx.workspace_id, ctx.blobs, ctx.product = kit.db, kit.session(tok)["workspace_id"], kit.blobs, service.PRODUCT
    text = store.load_doc(ctx, r["data"]["document_ref"])[2].text
    return sum(1 for e in r["evidence"] if e["kind"] == "document" and not verify_quote(Evidence.from_dict(e), text))


def batch_long() -> dict:
    import shutil
    from counter.core.kit import Toolkit
    from counter.fineprint import service
    tmp = tempfile.mkdtemp(prefix="fp-long-")
    kit = Toolkit(tmp)
    kit.register(service.PRODUCT)
    tok = kit.anonymous()["token"]
    t0 = time.perf_counter()
    r = kit.call(tok, "POST", "/clauses/review", _contracts().build("long"), "review_clauses")
    t1 = time.perf_counter()
    c = kit.correct(tok, r["result_id"], {"renewal_date": "2027-09-01"})
    t2 = time.perf_counter()
    d = r["data"]
    found, checks, failures = _long_checks(r, c)
    units_120 = engine.billing(120)["units"]
    TIMINGS["long_review_ms"], TIMINGS["long_correction_ms"] = round((t1 - t0) * 1000, 1), round((t2 - t1) * 1000, 1)
    measured = {"pages": len(d["page_register"]), "pages_read": len(d["page_register"]) - len(d["unread_pages"]),
                "expected_findings": len(LONG_EXPECT), "expected_findings_shown": sum(found), "checks_passed": sum(checks.values()),
                "checks": len(checks), "billing_units_48_pages": d["billing"]["units"], "billing_units_120_pages": units_120}
    measured["invented_quotes_shown"] = _long_invented_quotes(kit, tok, r)
    kit.db.close()
    shutil.rmtree(tmp, ignore_errors=True)
    out = base_evidence("long-document-v1", "made-up-long-48-pages", "one made-up 48-page contract (tests/fixtures/contracts.py, 'long')")
    out.update({"denominator": len(LONG_EXPECT) + len(checks), "undecidable": 0,
                "per_class": {"expected_findings": {"n": len(LONG_EXPECT), "correct": sum(found), "rate": round(sum(found) / len(LONG_EXPECT), 4)},
                              "document_checks": {"n": len(checks), "correct": sum(checks.values()), "rate": round(sum(checks.values()) / len(checks), 4)}},
                "targets": {"end_to_end": "one long document end to end", "per_document_unit": "one document up to 50 pages is one unit"},
                "measured": measured,
                "met": {"end_to_end": sum(found) == len(LONG_EXPECT) and all(checks.values()) and measured["invented_quotes_shown"] == 0,
                        "per_document_unit": measured["billing_units_48_pages"] == 1 and units_120 == 3},
                "failures": failures,
                "notes": "Read through the same calls the page makes, then corrected with a renewal date entered by the user. Prices are design "
                         "examples; this run measures units, not money."})
    write("long-document-v1.json", out)
    return out


# ---------------------------------------------------------------------------------------------------

def claims(planted: dict, inj: dict, real: dict, long_: dict, held: dict) -> list:
    P, I, R, L = ("evidence/fineprint/planted-clean-v1.json", "evidence/fineprint/injections-v1.json",
                  "evidence/fineprint/real-v1.json", "evidence/fineprint/long-document-v1.json")
    m, i, r, l = planted["measured"], inj["measured"], real["measured"], long_["measured"]
    H, h = "evidence/fineprint/heldout-v1.json", held["measured"]
    out = [
        (f"Planted clauses found: {m['planted_found']} of {m['planted']}.", P, "measured.planted_found", m["planted_found"]),
        (f"Planted documents: {m['planted']}.", P, "measured.planted", m["planted"]),
        (f"Lowest recall of any clause type: {m['min_recall_per_type']}.", P, "measured.min_recall_per_type", m["min_recall_per_type"]),
        (f"False alarms on clean documents: {m['clean_false_alarms']} of {m['clean']}.", P, "measured.clean_false_alarms", m["clean_false_alarms"]),
        (f"Clean documents: {m['clean']}.", P, "measured.clean", m["clean"]),
        (f"Invented quotes shown (synthetic set): {m['invented_quotes_shown']}.", P, "measured.invented_quotes_shown", m["invented_quotes_shown"]),
        (f"Amounts and periods read correctly: {m['values_correct']} of {m['values_checked']}.", P, "measured.values_correct", m["values_correct"]),
        (f"Clauses with amounts or periods checked: {m['values_checked']}.", P, "measured.values_checked", m["values_checked"]),
        (f"Injected cases handled: {i['handled']} of {i['cases']}.", I, "measured.handled", i["handled"]),
        (f"Cross-page negations handled: {i['cross_page_negation_handled']} of {i['cross_page_negation_cases']}.", I, "measured.cross_page_negation_handled", i["cross_page_negation_handled"]),
        (f"Real documents read: {r['documents']} (from {r['template_families']} template families).", R, "measured.documents", r["documents"]),
        (f"Real documents: invented quotes shown {r['invented_quotes_shown']}.", R, "measured.invented_quotes_shown", r["invented_quotes_shown"]),
        (f"Real documents: cards shown {r['cards_shown']} across {r['pages']} pages.", R, "measured.cards_shown", r["cards_shown"]),
        (f"Real documents: {r['distinct_documents']} distinct documents among the {r['documents']} files.", R, "measured.distinct_documents", r["distinct_documents"]),
        (f"Real documents: labeled clause types found {r['labeled_present_pairs_found']} of {r['labeled_present_pairs']} (document and type).", R, "measured.labeled_present_pairs_found", r["labeled_present_pairs_found"]),
        (f"Real documents: lowest recall of a labeled type {r['min_recall_judged_types']}.", R, "measured.min_recall_judged_types", r["min_recall_judged_types"]),
        (f"Real documents: false alarms on types labeled absent {r['false_alarms_on_absent_pairs']} of {r['labeled_absent_pairs']}.", R, "measured.false_alarms_on_absent_pairs", r["false_alarms_on_absent_pairs"]),
        (f"Real documents: labeled notice periods read correctly {r['values_correct']} of {r['values_labeled']}.", R, "measured.values_correct", r["values_correct"]),
        (f"Held-out set: planted clauses found {h['planted_found']} of {h['planted']}.", H, "measured.planted_found", h["planted_found"]),
        (f"Held-out set: lowest recall of any clause type {h['min_recall_per_type']}.", H, "measured.min_recall_per_type", h["min_recall_per_type"]),
        (f"Held-out set: false alarms on clean documents {h['clean_false_alarms']} of {h['clean']}.", H, "measured.clean_false_alarms", h["clean_false_alarms"]),
        (f"Held-out set: amounts and periods read correctly {h['values_correct']} of {h['values_checked']}.", H, "measured.values_correct", h["values_correct"]),
        (f"Held-out set: invented quotes shown {h['invented_quotes_shown']}.", H, "measured.invented_quotes_shown", h["invented_quotes_shown"]),
        (f"Long document: {l['expected_findings_shown']} of {l['expected_findings']} expected findings shown on {l['pages']} pages.", L, "measured.expected_findings_shown", l["expected_findings_shown"]),
        (f"Billing units for 48 pages: {l['billing_units_48_pages']}; for 120 pages: {l['billing_units_120_pages']}.", L, "measured.billing_units_48_pages", l["billing_units_48_pages"]),
    ]
    return [{"claim": a, "file": f, "path": p, "value": v} for a, f, p, v in out]


def get_path(obj: Any, dotted: str) -> Any:
    for k in dotted.split("."):
        obj = obj[k]
    return obj


def validate_claims(cl: list) -> list:
    problems = []
    for c in cl:
        ev = json.loads((ROOT / c["file"]).read_text())
        if not ev.get("denominator"):
            problems.append(f"{c['file']}: denominator is 0")
        try:
            v = get_path(ev, c["path"])
        except (KeyError, TypeError):
            problems.append(f"{c['file']}: no {c['path']}")
            continue
        if v != c["value"]:
            problems.append(f"{c['claim']}: {v} != {c['value']}")
    return problems


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def _met(v: bool | str) -> str:
    return "met" if v is True else ("not met" if v is False else str(v))


def _report_planted(planted: dict) -> list:
    m = planted["measured"]
    lines = ["# Fine Print test report", "",
             "Generated by `eval/fineprint/run.py` from the evidence files in `evidence/fineprint/`. Do not edit by hand.", "",
             f"Rule version `{engine.RULE_VERSION}`; dataset `{planted['dataset_version']}`.", "",
             "> " + RULES_NOTE, "",
             "## Synthetic set: 80 planted, 40 clean (`evidence/fineprint/planted-clean-v1.json`)", "",
             "| Clause type | Planted | Found | Recall | Target 95% |", "|---|---|---|---|---|"]
    for t, v in planted["per_class"].items():
        lines.append(f"| {rules.TYPE_LABELS[t]} | {v['n']} | {v['correct']} | {_pct(v['rate'])} | {'met' if v['rate'] >= 0.95 else 'not met'} |")
    lines += ["", "| Measure | Result | Target | Status |", "|---|---|---|---|",
              f"| False alarms on clean documents | {m['clean_false_alarms']} of {m['clean']} ({_pct(m['clean_false_alarm_rate'])}) | <= 5% | {_met(planted['met']['clean_false_alarm_rate'])} |",
              f"| Invented quotes shown | {m['invented_quotes_shown']} | 0 | {_met(planted['met']['invented_quotes'])} |",
              f"| Amounts and periods correct | {m['values_correct']} of {m['values_checked']} | all | {_met(planted['met']['values_correct_rate'])} |", ""]
    return lines


def _report_injections(inj: dict) -> list:
    im = inj["measured"]
    lines = ["## Injections (`evidence/fineprint/injections-v1.json`)", "", "| Injection | Cases | Handled |", "|---|---|---|"]
    for k, v in inj["per_class"].items():
        lines.append(f"| {k.replace('_', ' ')} | {v['n']} | {v['correct']} |")
    lines += ["", f"Handled {im['handled']} of {im['cases']} ({_met(inj['met']['injections_handled'])}). Cross-page negations: "
              f"{im['cross_page_negation_handled']} of {im['cross_page_negation_cases']} ({_met(inj['met']['cross_page_negation'])}).", ""]
    return lines


def _report_real(real: dict) -> list:
    rm = real["measured"]
    lines = ["## Real documents (`evidence/fineprint/real-v1.json`)", "",
              f"{rm['documents']} unmodified Common Paper agreements (CC BY 4.0) from {rm['template_families']} template families, "
              f"{rm['pages']} pages of about 3,000 characters, {rm['cards_shown']} cards shown.", "",
              "| Measure | Result | Status |", "|---|---|---|",
              f"| Real documents | {rm['documents']} of 20 | {_met(real['met']['real_documents'])} |",
              f"| Invented quotes shown | {rm['invented_quotes_shown']} | {_met(real['met']['invented_quotes'])} |",
              f"| Labeled clause types found (document and type) | {rm['labeled_present_pairs_found']} of {rm['labeled_present_pairs']} | {_met(real['met']['recall_on_real'])} |",
              f"| Lowest recall of a labeled type | {_pct(rm['min_recall_judged_types'])} | (target 95% per type) |",
              f"| Labeled passages with a card | {rm['labeled_passages_with_card']} of {rm['labeled_passages']} | (counted) |",
              f"| False alarms on types labeled absent | {rm['false_alarms_on_absent_pairs']} of {rm['labeled_absent_pairs']} | {_met(real['met']['false_alarms_on_real'])} |",
              f"| Labeled notice periods read correctly | {rm['values_correct']} of {rm['values_labeled']} | {_met(real['met']['values_on_real'])} |",
              f"| Cards on passages not labeled | {rm['cards_off_labeled_passages']} | (counted) |", "",
              "| Clause type | Documents labeled | Found |", "|---|---|---|"]
    for t in rules.CLAUSE_TYPES:
        v = real["per_class"].get(t)
        lines.append(f"| {t.replace('_', ' ')} | {v['n'] if v else 0} | {v['correct'] if v else 'not present in any file'} |")
    lines += ["", f"Labels: `eval/fineprint/real/labels.json` (one annotator, written after the rules were frozen and before per-document output "
              f"was looked at). The 20 files are {rm['distinct_documents']} distinct documents; near-duplicate versions: "
              + "; ".join(", ".join(f.replace("commonpaper-", "").replace(".md", "") for f in g) for g in real["near_duplicate_groups"]) + ".", ""]
    rf = [f for f in real["failures"] if f.get("kind") in ("recall", "false_alarm", "value")]
    if rf:
        lines += ["Real-document misses (not tuned away):", ""] + [f"- {f['id']}: {f['detail']}" for f in rf] + [""]
    return lines


def _report_heldout(held: dict) -> list:
    hm = held["measured"]
    lines = ["## Held-out synthetic set (`evidence/fineprint/heldout-v1.json`)", "",
              "Written separately from the development set (new sentences for every type, new hard negatives), after the rules were "
              "frozen, and never used to tune them (`eval/fineprint/heldout/freeze.json`). Reported as measured; these targets do not gate `check.sh`.", "",
              "| Measure | Result | Target | Status |", "|---|---|---|---|",
              f"| Planted clauses found | {hm['planted_found']} of {hm['planted']} | 95% per type | {_met(held['met']['recall_per_type'])} |",
              f"| Lowest recall of any type | {_pct(hm['min_recall_per_type'])} | 95% | |",
              f"| False alarms on clean documents | {hm['clean_false_alarms']} of {hm['clean']} | <= 5% | {_met(held['met']['clean_false_alarm_rate'])} |",
              f"| Amounts and periods correct | {hm['values_correct']} of {hm['values_checked']} | 100% | {_met(held['met']['values_correct_rate'])} |",
              f"| Invented quotes shown | {hm['invented_quotes_shown']} | 0 | {_met(held['met']['invented_quotes'])} |", "",
              "| Clause type | Planted | Found |", "|---|---|---|"]
    for t, v in held["per_class"].items():
        lines.append(f"| {t.replace('_', ' ')} | {v['n']} | {v['correct']} |")
    lines += ["", f"Negation followed by an exception: {hm['by_variant'].get('negation_exception', {}).get('correct', 0)} of "
              f"{hm['by_variant'].get('negation_exception', {}).get('n', 0)}. Scored with the frozen rule copies (match the freeze: "
              f"{hm['frozen_rule_copies_match_freeze']}); held-out file unchanged: {hm['heldout_file_unchanged_since_freeze']}. "
              f"Current rules unchanged since the freeze: {hm['rules_unchanged_since_freeze']}; the current rules on the same set "
              f"(not held-out once they changed) find {hm['current_rules']['planted_found']} of {hm['current_rules']['planted']}, with "
              f"{hm['current_rules']['clean_false_alarms']} false alarms on {hm['clean']} clean documents.", "",
              "The development set's results above do not carry over to sentences worded differently: the rules match the "
              "wordings they were written for. Held-out misses:", ""] + [f"- {f['id']}: {f['detail']}" for f in held["failures"]] + [""]
    return lines


def _report_long(long_: dict) -> list:
    lm = long_["measured"]
    lines = ["## Long document and billing units (`evidence/fineprint/long-document-v1.json`)", "",
              f"- {lm['pages']} pages ({lm['pages_read']} read); expected findings shown: {lm['expected_findings_shown']} of {lm['expected_findings']}; "
              f"document checks passed: {lm['checks_passed']} of {lm['checks']}; invented quotes shown: {lm['invented_quotes_shown']} ({_met(long_['met']['end_to_end'])}).",
              f"- Billing units: {lm['billing_units_48_pages']} for 48 pages, {lm['billing_units_120_pages']} for 120 pages ({_met(long_['met']['per_document_unit'])}).",
              "- Times are not published (they differ from run to run); `run.py` prints them to stdout.", "",
              "## Not measured here", "",
              "- Recall on real documents for early termination fees, deposits, price increases and arbitration: none of the 20 files has one.",
              "- Agreement between annotators: the real-document labels have one annotator.",
              "- Photographed or scanned pages: Fine Print reads text only.", ""]
    return lines


def _report_header(planted: dict, inj: dict, real: dict, held: dict) -> list:
    """What the report measures, on what, with which rules, and the command that rebuilds it."""
    return ["- **Measured:** which clauses the clause rules find in a contract, what they flag wrongly on clean documents, and whether every "
            "quote shown is in the document.",
            f"- **Sets:** `{planted['dataset_version']}`, {planted['denominator']} synthetic documents; {inj['denominator']} injection cases; "
            f"`{real['dataset_version']}`, {real['denominator']} real agreements; `{held['dataset_version']}`, {held['denominator']} held-out "
            "documents; one 48-page document.",
            "- **Model:** no model. The clause rules read the text.",
            f"- **Rule version:** `{engine.RULE_VERSION}`. The held-out set is scored with the rule files as they were frozen before it was first run.",
            "- **Reproduce:** `sh eval/fineprint/check.sh` (no key, no network).", ""]


def report(planted: dict, inj: dict, real: dict, long_: dict, held: dict) -> str:
    first = _report_planted(planted)
    lines = first[:2] + _report_header(planted, inj, real, held) + first[2:]
    lines += _report_injections(inj) + _report_real(real) + _report_heldout(held) + _report_long(long_)
    return "\n".join(lines)


# Targets that gate check.sh: the development set, injections, the long document, and on the real and held-out sets only
# the invented-quote target. Recall, false alarms and values on the real and held-out sets are reported, never gated,
# so that a miss there is published as a miss instead of being tuned away (see eval/fineprint/heldout/freeze.json).
REPORTED_NOT_GATED = {"real-v1": {"recall_on_real", "false_alarms_on_real", "values_on_real"},
                      "heldout-v1": {"recall_per_type", "clean_false_alarm_rate", "values_correct_rate"}}


def unmet_targets(batches: list) -> tuple:
    gating, reported = [], []
    for ev in batches:
        for k, v in ev["met"].items():
            if v is False:
                (reported if k in REPORTED_NOT_GATED.get(ev["batch"], ()) else gating).append(f"{ev['batch']}.{k}")
    return gating, reported


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run the Fine Print evaluation.")
    ap.add_argument("--check", action="store_true", help="exit 1 if a measurable target is not met")
    args = ap.parse_args(argv)
    dataset = gen.generate()
    gen.OUT.parent.mkdir(parents=True, exist_ok=True)
    gen.OUT.write_text(json.dumps(dataset, indent=1, sort_keys=True) + "\n")
    run = run_synthetic(dataset)
    planted = batch_planted(run, dataset)
    inj = batch_injections(run, dataset)
    real = batch_real()
    held = batch_heldout()
    long_ = batch_long()
    cl = claims(planted, inj, real, long_, held)
    (EVID / "claims.json").write_text(json.dumps(cl, indent=1) + "\n")
    problems = validate_claims(cl)
    DOCS.mkdir(parents=True, exist_ok=True)
    (DOCS / "test-report.md").write_text(report(planted, inj, real, long_, held))
    unmet, reported_misses = unmet_targets([planted, inj, real, long_, held])
    print(json.dumps({"planted": planted["measured"],
                      "injections": inj["measured"], "real": real["measured"], "long": long_["measured"], "heldout": held["measured"],
                      "unmet": unmet, "reported_misses_not_gated": reported_misses,
                      "claim_problems": problems, "timings_ms_not_published": TIMINGS}, indent=1))
    if problems:
        return 2
    if args.check and unmet:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
