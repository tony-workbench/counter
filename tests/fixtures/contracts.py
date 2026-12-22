"""Made-up contracts for Fine Print's tests and evaluation, never shipped. Every company, address and person here is
made up (.example domains).

- page4-demo: a home service agreement whose page 4, section 6 says "Cancel in writing at least 30 days before
  renewal." Page 6 is missing and Exhibit B is referenced but not attached.
- gym: a fitness membership agreement for linked case B.
- service-plan-v1 / service-plan-v2: a coffee machine service plan before and after the seller removed the
  renewal clause (linked case A, step 02).
- long: a 48-page agreement for the one-long-document milestone, with a definition on page 2, a missing
  page, a paragraph that crosses pages with an exception on the next page, an addendum that changes
  a section and a missing exhibit.
"""
from __future__ import annotations

DEMO_TITLE = "Harborline Home Services Agreement (fictional)"

PAGE4_DEMO = [
    """HARBORLINE HOME SERVICES AGREEMENT
Harborline Home Services, 12 Quay Road, Port Ellery (support@harborline.example)
Customer: the person named on the order form

1. Services
We inspect and service the heating and cooling equipment listed on the order form twice a year.

2. Term
This Agreement starts on the start date shown on the order form and continues for one year.""",
    """3. Fees and Payment
The service fee and the visit schedule are listed in Exhibit B. Fees are billed monthly to the card on file.

Payment is due on the first day of each month. You can update your card in your online account.""",
    """4. Automatic Renewal
At the end of each term, this Agreement renews automatically for another one-year term unless it is cancelled under Section 6.

5. Price Changes
We may change the service fee once a year with 30 days' notice.""",
    """6. Cancellation
Cancel in writing at least 30 days before renewal.
Send notices to Customer Care at the address on page 1.

7. Responsibility for Pre-existing Defects
We are not responsible for damage caused by defects that existed before our first visit.""",
    # page 5
    """8. Disputes
Any dispute about this Agreement will be resolved by binding arbitration, and each party waives the right to a jury trial.""",
    None,  # page 6 missing
]

PAGE6_TEXT = """9. Renewal Date
Your renewal date is the anniversary of the start date shown on the order form.

10. Entire Agreement
This Agreement, the order form and Exhibit B are the whole agreement."""

GYM_TITLE = "Northfield Fitness Membership Agreement (fictional)"
GYM = [
    """NORTHFIELD FITNESS MEMBERSHIP AGREEMENT
Northfield Fitness Club, 400 Mill Street, Ashbury (members@northfield-fitness.example)

1. Membership Term
Your membership starts on the start date on your receipt and has an initial term of 12 months.

2. Automatic Renewal
After the initial term, your membership renews automatically on a month-to-month basis.

3. Dues
Monthly dues are $39.00, charged on the start date each month.

4. Price Changes
We may increase monthly dues with 30 days' written notice; you may cancel without a fee before the increase takes effect.""",
    """5. Cancellation
To cancel, you must send written notice by certified mail to Member Services at least 30 days before your contract anniversary.

6. Early Termination
If you cancel before the end of the initial term, you must pay an early termination fee of $150 or two months of dues, whichever is greater.

7. Your Information
We share your name, email address and check-in data with our marketing partners unless you opt out in the app.""",
    """8. Assumption of Risk and Release
You assume all risks of using the club, and you release Northfield Fitness and its employees from claims for injury, except claims caused by gross negligence.

9. Disputes
Any dispute will be resolved by individual arbitration under the Club Rules, and you waive any right to bring a class action. You may opt out of arbitration within 30 days of joining by writing to Member Services.""",
]

PLAN_V1_TITLE = "Brightwater Resale: Coffee Machine Service Plan, version 1 (fictional)"
PLAN_V1 = [
    """COFFEE MACHINE SERVICE PLAN
Seller: Brightwater Resale (help@brightwater-resale.example)
Item: used Brewlane coffee machine, model CM-4410 rev B

1. Coverage
The plan covers parts and labor for the coffee machine for 12 months from delivery.

2. Renewal
This service plan renews automatically for successive 12-month terms at the then-current price unless you cancel at least 15 days before the end of the term.""",
    """3. Cancellation
You may cancel by email to help@brightwater-resale.example at least 15 days before the end of the term.

4. Claims
Send a photo of the problem and your order number to start a repair claim.""",
]
PLAN_V2_TITLE = "Brightwater Resale: Coffee Machine Service Plan, version 2 (fictional)"
PLAN_V2 = [
    """COFFEE MACHINE SERVICE PLAN
Seller: Brightwater Resale (help@brightwater-resale.example)
Item: used Brewlane coffee machine, model CM-4410 rev B

1. Coverage
The plan covers parts and labor for the coffee machine for 12 months from delivery.

2. Term
This service plan ends 12 months after delivery and does not renew automatically.""",
    """3. Cancellation
You may cancel by email to help@brightwater-resale.example at any time for a prorated refund.

4. Claims
Send a photo of the problem and your order number to start a repair claim.""",
]

LONG_TITLE = "Meridian Office Software Subscription Agreement (fictional, 48 pages)"


def _long_pages() -> list:
    filler = ("The parties will cooperate in good faith on the matters described in this section. Each party will keep "
              "records of its work under this section and share them when the other party reasonably asks. ")
    pages = []
    sec = 1
    nonrenewal_sec = None
    for n in range(1, 49):
        body = []
        if n == 1:
            body.append("MERIDIAN OFFICE SOFTWARE SUBSCRIPTION AGREEMENT\nMeridian Office Software, 9 Harbor Lane, Westvale (legal@meridian-office.example)")
        if n == 2:
            body.append(f"{sec}. Definitions\n\"Effective Date\" means the date on the first order form.\n\"Renewal Date\" means each anniversary of the Effective Date.")
            sec += 1
        if n == 9:
            body.append(f"{sec}. Subscription Fees\nThe subscription fees are listed in Exhibit C. Fees are invoiced annually in advance.")
            sec += 1
        if n == 12:
            body.append(f"{sec}. Renewal\nThis Agreement renews automatically for successive one-year terms on each Renewal Date.")
            sec += 1
        if n == 13:
            nonrenewal_sec = sec
            body.append(f"{sec}. Notice of Non-Renewal\nTo stop renewal, give written notice to the Account Manager at least 60 days before the Renewal Date.")
            sec += 1
        if n == 18:
            body.append(f"{sec}. Fee Changes\nMeridian may increase the subscription fees for any renewal term with 45 days' notice.")
            sec += 1
        if n == 25:
            body.append(f"{sec}. Customer Data\nMeridian does not sell Customer Data. Meridian may share usage data with its analytics providers to improve the service.")
            sec += 1
        if n == 30:
            body.append(f"{sec}. Limitation of Liability\nIn no event will Meridian be liable for lost profits or indirect damages, except for breaches of confidentiality.")
            sec += 1
        if n == 22:
            body.append(f"{sec}. Early Termination\nIf Customer ends the subscription before the end of the current term, an early termination fee equal to the remaining fees for the term")
            sec += 1
        if n == 23:
            body.append("applies except where Customer ends the subscription because Meridian materially breached this Agreement; in that case the fee does not apply.")
        if n == 47:
            body.append(f"ADDENDUM A\nSection {nonrenewal_sec} is replaced as follows: To stop renewal, give written notice to the Account Manager at least 30 days before the Renewal Date.")
        if n == 48:
            body.append("SIGNATURES\nThe parties sign this Agreement on the order form.")
        if not body or n in (1, 48):
            body.append(f"{sec}. General Matters {n}\n" + filler)
            sec += 1
        pages.append("\n\n".join(body))
    return pages


def build(name: str) -> dict:
    """A registration payload for one made-up contract: {"title", "pages": [...], "doc_type"}."""
    if name == "page4-demo":
        pages = []
        for i, t in enumerate(PAGE4_DEMO, start=1):
            if t is None:
                pages.append({"page": i, "kind": "missing"})
            else:
                pages.append({"page": i, "kind": "text", "text": t})
        return {"title": DEMO_TITLE, "pages": pages, "doc_type": "service_contract"}
    if name == "page4-demo-page6":
        return {"pages": [{"page": 6, "kind": "text", "text": PAGE6_TEXT}],
                "version_label": "page 6 added"}
    if name == "gym":
        return {"title": GYM_TITLE, "pages": [{"page": i, "kind": "text", "text": t} for i, t in enumerate(GYM, start=1)],
                "doc_type": "gym_membership"}
    if name == "service-plan-v1":
        return {"title": PLAN_V1_TITLE, "pages": [{"page": i, "kind": "text", "text": t} for i, t in enumerate(PLAN_V1, start=1)],
                "version_label": "v1", "doc_type": "service_plan"}
    if name == "service-plan-v2":
        return {"title": PLAN_V2_TITLE, "pages": [{"page": i, "kind": "text", "text": t} for i, t in enumerate(PLAN_V2, start=1)],
                "version_label": "v2", "doc_type": "service_plan"}
    if name == "long":
        pages = []
        for i, t in enumerate(_long_pages(), start=1):
            if i == 31:
                pages.append({"page": i, "kind": "missing"})
            else:
                pages.append({"page": i, "kind": "text", "text": t})
        return {"title": LONG_TITLE, "pages": pages, "doc_type": "software_subscription"}
    raise KeyError(f"unknown sample {name}; choose page4-demo, gym, service-plan-v1, service-plan-v2 or long")


SAMPLES = ("page4-demo", "gym", "service-plan-v1", "service-plan-v2", "long")
