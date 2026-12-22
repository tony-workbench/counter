"""A made-up store for the tests and the page check. The package, the site and the skill never import or name it."""
NAME = "Corner Goods Test Store"
OTHER = "Second Test Outlet"
ENTRY = {
    "name": NAME, "url": "https://www.corner-goods-test.example/returns", "channel": "both",
    "text": """Effective March 1, 2026.

## Returns
You can request a return within 30 days of delivery. The day after delivery counts as day 1.

## Exceptions
Opened items may be refused after 10 days.
Items sold by third-party sellers follow the seller's own return terms.

## Price adjustments
We match a lower price from a competitor within 14 days of purchase.

## Refunds
Refunds go to the original payment method.
""",
}
NEWER = {**ENTRY, "text": ENTRY["text"].replace("March 1, 2026", "September 1, 2026").replace("within 30 days", "within 15 days")}
EXCEPTION = {"status": "stated", "value": [{"category": "opened items", "days": 10, "start_event": "delivery", "opened": "opened"}]}
SELLER_NOTE = "You can request a return within 14 days of delivery."
