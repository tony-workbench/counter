"""Made-up orders and stores for the tests, the page check and nothing else. The package never reads this file.

Every store, seller, person and address is invented. The matching full policy records are in policies.json.
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent

HARBOR_ORDER = """From: Harbor & Pine Orders <orders@harbor-and-pine.example>
Date: Wed, 02 Dec 2026 09:14:00 -0800
Subject: Your order HP-20461 has been delivered

Harbor & Pine Home Goods
Order #HP-20461
Order date: November 20, 2026
Ship to: Oakland, CA 94607, United States

Package 1 of 2 - Delivered Monday, December 1, 2026
  1 x Studio wireless headphones (electronics) - $89.00
  1 x Trail running shoes (shoes) - $120.00
Package 2 of 2 - Delivered December 1, 2026
  1 x Wool coat - Final sale (clearance outerwear) - $60.00
"""

HARBOR_OLD_VERSION_ORDER = """From: Harbor & Pine Orders <orders@harbor-and-pine.example>
Date: Wed, 02 Dec 2026 10:02:00 -0800
Subject: Your order HP-19877 has been delivered

Harbor & Pine Home Goods
Order #HP-19877
Order date: November 10, 2026
Ship to: Oakland, CA 94607, United States

Delivered Monday, December 1, 2026
  1 x Studio wireless headphones (electronics) - $89.00
"""

SPLIT_FIRST = """From: Harbor & Pine Orders <orders@harbor-and-pine.example>
Date: Fri, 04 Dec 2026 18:20:00 -0800
Subject: Part of your order HP-20990 has arrived

Harbor & Pine Home Goods
Order #HP-20990
Order date: November 28, 2026
Ship to: Portland, OR 97205, United States

Package 1 of 2 - Delivered Friday, December 4, 2026
  1 x Linen pillow covers (home) - $34.00
Package 2 of 2 - Estimated delivery December 9, 2026
  1 x Bluetooth speaker (electronics) - $59.00
"""

SPLIT_SECOND = """From: Harbor & Pine Orders <orders@harbor-and-pine.example>
Date: Wed, 09 Dec 2026 16:05:00 -0800
Subject: The rest of your order HP-20990 has arrived

Harbor & Pine Home Goods
Order #HP-20990
Order date: November 28, 2026
Ship to: Portland, OR 97205, United States

Package 2 of 2 - Delivered Wednesday, December 9, 2026
  1 x Bluetooth speaker (electronics) - $59.00
"""

LOOP_THIRD_PARTY = """From: Loop Market <no-reply@loop-market.example>
Date: Sat, 05 Dec 2026 12:00:00 -0800
Subject: Delivered: order LM-55102

Loop Market
Order #LM-55102
Order placed: November 27, 2026
Ship to: Sacramento, CA 95814, United States

Delivered Friday, December 4, 2026
  1 x Brewlane CM-4410 coffee machine with 2-year service plan (appliances) - Sold by Brightwater Resale (independent seller) - $29.00
"""

CASE_A_SELLER_NOTE = ("Return requests are accepted within 15 calendar days, counted from the day after you receive the item. "
                      "Request the return on your order page.")

LOOP_WITH_NOTE = LOOP_THIRD_PARTY + "\nSeller return note: " + CASE_A_SELLER_NOTE + "\n"

COBALT_HOLIDAY = """From: Cobalt Outfitters <orders@cobalt-outfitters.example>
Date: Mon, 21 Dec 2026 08:30:00 -0800
Subject: Your Cobalt order C-7781 has shipped

Cobalt Outfitters
Order #C-7781
Order date: December 18, 2026
Membership: Cobalt Club
Ship to: Denver, CO 80202, United States

Delivered December 20, 2026
  1 x Merino crew sweater (apparel) - $78.00
  1 x Custom-embroidered cap - Custom - $32.00
"""

FORWARDED_QUOTED = """From: A. Customer <a.customer@mail.example>
Date: Fri, 04 Dec 2026 07:45:00 -0800
Subject: Fwd: Delivered: your Harbor & Pine order HP-21004

---------- Forwarded message ---------
From: Harbor & Pine Orders <orders@harbor-and-pine.example>
Date: Thu, 03 Dec 2026 15:10:00 -0800
Subject: Delivered: your Harbor & Pine order HP-21004

Harbor & Pine Home Goods
Order #HP-21004
Order date: November 24, 2026
Ship to: San Jose, CA 95113, United States

Delivered Thursday, December 3, 2026
  1 x Ceramic table lamp (home) - $64.00

On Nov 25, 2026, Harbor & Pine Orders wrote:
> Your order HP-20311 was delivered.
> Delivered Tuesday, November 25, 2026
>   1 x Ceramic table lamp (home) - $64.00
"""

FORWARDED_EML = """From: A. Customer <a.customer@mail.example>
To: orders-import@returnby.example
Date: Fri, 04 Dec 2026 07:45:00 -0800
Subject: Fwd: Delivered: your Harbor & Pine order HP-21004
Content-Type: text/plain; charset=utf-8

""" + FORWARDED_QUOTED.split("\n\n", 1)[1]

RECEIPT_TEXT = """Harbor & Pine Home Goods
Order #HP-20577
Order date: November 21, 2026
Ship to: Fresno, CA 93721, United States
Delivered December 2, 2026
1 x Over-ear headphones (electronics) - $129.00
"""

ORDERS = {"can-i-return": HARBOR_ORDER, "older-version": HARBOR_OLD_VERSION_ORDER, "split-1": SPLIT_FIRST, "split-2": SPLIT_SECOND,
          "third-party": LOOP_THIRD_PARTY, "third-party-note": LOOP_WITH_NOTE, "holiday": COBALT_HOLIDAY, "forwarded": FORWARDED_EML,
          "receipt": RECEIPT_TEXT}


def source(name: str) -> dict:
    """What a person would send for one of these orders: the pasted text, or the .eml file."""
    return {"kind": "eml" if name == "forwarded" else "paste", "text": ORDERS[name]}


def policy_records() -> list:
    return json.loads((HERE / "policies.json").read_text(encoding="utf-8"))["records"]


# stores as a person enters them on the page: one pasted, one typed
TYPED_STORES = [
    {"store": "Harbor & Pine Home Goods", "website": "https://harbor-and-pine.example/help/returns", "effective_from": "2026-11-15",
     "policy_text": next(r for r in policy_records() if r["merchant_id"] == "harbor-and-pine" and r["version"] == "2026-11-15")["snapshot_text"]},
    {"store": "Cobalt Outfitters", "days": 45, "start_event": "purchase", "not_returnable": ["custom"],
     "holiday": {"purchase_from": "11-01", "purchase_to": "12-24", "fixed_deadline": "01-31"}},
]
UNMATCHED_ORDER = {"store": "Juniper Lane", "order_date": "2026-11-28", "items": [{"title": "Linen apron", "delivered_on": "2026-12-03"}]}
