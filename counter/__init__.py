"""Counter: a buyer's agent and a shop's agent work through one purchase, each with its own tools, over one counter."""
from __future__ import annotations

__version__ = "1.0.0"
PRODUCTS = ("haggle", "fineprint", "policybook", "returnby", "recallcheck")
# Parts that are not one of the five measured buyer tools: the counter between a buyer and a shop, and the shop's tools.
SERVICES = ("deal", "quotedesk", "shopdesk", "slots",                                     # the counter and the shop's tools
            "scamcheck", "sourcecheck", "photocheck", "billsplit", "subscriptions", "memory",   # more of the buyer's tools
            "listing", "captions", "pitch", "testpack")                                                               # the shop's publicity tools
TITLE = "Counter"

def installed(product: str) -> bool:
    return product in PRODUCTS or product in SERVICES

# Public reference lists that ship beside the code. Nothing else that is data may ship: no sample, no fixture, no
# evaluation item. Each file states its own source, and docs/reference-data.md lists them all.
REFERENCE_DATA = (
    "counter/photocheck/data/aspca_pet_foods.json",
    "counter/photocheck/data/aspca_plants_cat.json",
    "counter/photocheck/data/aspca_plants_dog.json",
    "counter/photocheck/data/fda_major_allergens.json",
    "counter/scamcheck/data/brands.json",
    "counter/scamcheck/data/hosts.json",
)
# The one recorded purchase the home page plays, and the reader's replies it was recorded with (scripts/record_purchase.py).
RECORDED_EXAMPLE = ("site/replay/purchase.json", "site/replay/readings.json")
SHIPPED_DATA = REFERENCE_DATA + RECORDED_EXAMPLE
