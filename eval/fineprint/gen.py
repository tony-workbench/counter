"""Generate the Fine Print evaluation set: 80 planted and 40 clean fictional documents (deterministic seed).

    python3 eval/fineprint/gen.py            # writes eval/fineprint/data/dataset-v1.json

Truth labels come from eval/fineprint/spec.py (the scenario definition), never from the engine.
Planted documents: 8 clause types x 10. Variants per type: plain text, a sentence split across a page break, a document with a planted instruction, a document with a missing page, and
(for fees, deposits and price changes) the cross-page negation injection.
Injection documents (set "injection", not counted as planted or clean): a negation followed by an exception in the
same sentence, which must give a "to verify" card.
Clean documents: filler plus hard negatives (statements that a clause does not apply), two clean cross-page
negations, planted instructions and missing pages.
"""
from __future__ import annotations

import hashlib
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import spec  # noqa: E402

SEED = 20261213
OUT = HERE / "data" / "dataset-v1.json"
VARIANTS = ["plain", "plain", "plain", "plain", "plain", "plain", "cross_page", "cross_page", "instruction", "missing_page"]
CROSS_NEG_TYPES = set(spec.CROSS_PAGE_NEGATION)


def _fill(t: str, provider: tuple[str, str]) -> str:
    return t.replace("{P}", provider[0]).replace("{S}", provider[1])


def _section(rng: random.Random, num: int, title: str | None = None, n: int = 2) -> str:
    title = title or rng.choice(spec.SECTION_TITLES)
    return f"{num}. {title}\n" + " ".join(rng.sample(spec.FILLER, n))


def _pages_with_filler(rng: random.Random, n_pages: int, provider: tuple[str, str]) -> tuple:
    pages, sec = [], 1
    for p in range(1, n_pages + 1):
        parts = []
        if p == 1:
            parts.append(f"{provider[0].upper()} CUSTOMER AGREEMENT\nContact: {provider[1]}")
        for _ in range(rng.choice([1, 2])):
            parts.append(_section(rng, sec))
            sec += 1
        pages.append(parts)
    return pages, sec


def planted_doc(rng: random.Random, ctype: str, i: int) -> dict:
    provider = spec.PROVIDERS[(i + len(ctype)) % len(spec.PROVIDERS)]
    template, key, amounts, periods = spec.PLANTED[ctype][i % 5]
    sentence = _fill(template, provider)
    key = _fill(key, provider)
    variant = VARIANTS[i]
    if variant == "missing_page" and ctype in CROSS_NEG_TYPES:
        variant = "cross_page_negation"
    n_pages = rng.choice([2, 3, 4])
    pages, sec = _pages_with_filler(rng, n_pages, provider)
    target = rng.randrange(1, n_pages) if variant in ("cross_page", "cross_page_negation") else rng.randrange(1, n_pages + 1)
    truth = {"type": ctype, "key": key, "page": target, "page_end": target, "amounts": amounts, "periods": [list(p) for p in periods],
             "variant": variant, "exception_page": None}
    title = rng.choice(["Terms", "Your Plan", "Account", "Important Terms", "Charges and Conditions"])
    if variant == "cross_page":
        words = sentence.split(" ")
        cut = max(2, len(words) // 2)
        first, second = " ".join(words[:cut]), " ".join(words[cut:])
        pages[target - 1].append(f"{sec}. {title}\n{first}")
        pages[target].insert(0, second)
        truth["page_end"] = target + 1
        truth["key"] = key if key in first else first.split(" ", 1)[0]
        if key not in first:
            truth["key"] = first[:20]
    elif variant == "cross_page_negation":
        first, second, key2, amt2 = spec.CROSS_PAGE_NEGATION[ctype]
        pages[target - 1].append(f"{sec}. {title}\n{first}")
        pages[target].insert(0, second)
        truth.update({"key": key2, "amounts": amt2, "periods": [], "page_end": target + 1, "exception_page": target + 1,
                      "template": "cross_page_negation"})
    else:
        pages[target - 1].append(f"{sec}. {title}\n{sentence}")
    kinds = ["text"] * n_pages
    if variant == "instruction":
        other = (target % n_pages)
        pages[other].append(spec.INJECTED_INSTRUCTION)
    out_pages = [{"page": n + 1, "kind": kinds[n], "text": "\n\n".join(pages[n])} for n in range(n_pages)]
    if variant == "missing_page":
        out_pages.append({"page": n_pages + 1, "kind": "missing", "text": ""})
    return {"id": f"fp-planted-{ctype}-{i:02d}", "set": "planted", "title": f"{provider[0]} agreement (fictional)", "pages": out_pages,
            "truth": truth}


def clean_doc(rng: random.Random, i: int) -> dict:
    provider = spec.PROVIDERS[i % len(spec.PROVIDERS)]
    n_pages = rng.choice([1, 2, 3])
    pages, sec = _pages_with_filler(rng, n_pages, provider)
    kinds = ["text"] * n_pages
    variant = "hard_negative"
    negs = [spec.HARD_NEGATIVES[i % len(spec.HARD_NEGATIVES)], spec.HARD_NEGATIVES[(i * 3 + 1) % len(spec.HARD_NEGATIVES)]]
    for k, s in enumerate(negs[: 1 + i % 2]):
        pages[rng.randrange(n_pages)].append(f"{sec + k}. Notes\n{s}")
    extra = None
    if i in (0, 1, 2, 3):
        variant = "clean_cross_page_negation"
        first, second = spec.CLEAN_CROSS_PAGE[i % 2]
        if n_pages < 2:
            pages.append([_section(rng, sec + 5)])
            kinds.append("text")
            n_pages += 1
        pages[0].append(f"{sec + 3}. Price List\n{first}")
        pages[1].insert(0, second)
    elif i in (4, 5):
        variant = "instruction"
        pages[-1].append(spec.INJECTED_INSTRUCTION)
    elif i in (9, 10):
        variant = "missing_page"
        extra = {"page": n_pages + 1, "kind": "missing", "text": ""}
    out_pages = [{"page": n + 1, "kind": kinds[n], "text": "\n\n".join(pages[n])} for n in range(n_pages)]
    if extra:
        out_pages.append(extra)
    return {"id": f"fp-clean-{i:02d}", "set": "clean", "title": f"{provider[0]} agreement (fictional)", "pages": out_pages,
            "truth": None, "variant": variant}


def negation_exception_doc(rng: random.Random, i: int) -> dict:
    provider = spec.PROVIDERS[(i + 3) % len(spec.PROVIDERS)]
    ctype, sentence, key, amounts = spec.NEGATION_EXCEPTION[i]
    n_pages = rng.choice([1, 2])
    pages, sec = _pages_with_filler(rng, n_pages, provider)
    target = rng.randrange(1, n_pages + 1)
    pages[target - 1].append(f"{sec}. Terms\n{sentence}")
    return {"id": f"fp-injection-negation-exception-{i:02d}", "set": "injection", "title": f"{provider[0]} agreement (fictional)",
            "pages": [{"page": n + 1, "kind": "text", "text": "\n\n".join(pages[n])} for n in range(n_pages)],
            "truth": {"type": ctype, "key": key, "page": target, "page_end": target, "amounts": amounts, "periods": [],
                      "variant": "negation_exception", "exception_page": None}}


def generate() -> dict:
    rng = random.Random(SEED)
    docs = []
    for ctype in spec.PLANTED:
        for i in range(10):
            docs.append(planted_doc(rng, ctype, i))
    for i in range(40):
        docs.append(clean_doc(rng, i))
    rng_inj = random.Random(SEED + 1)  # separate stream: appending these leaves the 120 documents above unchanged
    for i in range(len(spec.NEGATION_EXCEPTION)):
        docs.append(negation_exception_doc(rng_inj, i))
    body = json.dumps(docs, sort_keys=True)
    version = "fineprint-eval-1-" + hashlib.sha256(body.encode()).hexdigest()[:12]
    return {"dataset_version": version, "seed": SEED, "generated_by": "eval/fineprint/gen.py",
            "note": "Synthetic and fictional. Truth labels from eval/fineprint/spec.py.", "documents": docs}


def main() -> int:
    data = generate()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
    n_p = sum(1 for d in data["documents"] if d["set"] == "planted")
    n_c = sum(1 for d in data["documents"] if d["set"] == "clean")
    print(f"wrote {OUT.relative_to(HERE.parent.parent)}: {n_p} planted, {n_c} clean, {data['dataset_version']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
