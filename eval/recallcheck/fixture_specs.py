"""Structured specs of the FICTIONAL notices used by the evaluation and the tests. The product ships none of them.

Every brand, firm, model, lot and notice number here is invented. Notice numbers use the pattern
FICT-<AGENCY>-<YY><TYPE>-<NNN> so nobody can mistake them for real recall numbers.

These specs are the single structured truth: build_fixtures.py renders them into JSON shaped like the real
CPSC, NHTSA and openFDA responses (prose and all), and gen.py derives the truth labels of its samples from the same
specs. The engine never reads this file: the rendered notices are entered into a workspace like a buyer's own, and
the engine parses their text, so the evaluation compares its parsing against an independent statement of what each
notice covers.
"""
from __future__ import annotations

SNAPSHOT_AT = "2026-12-12T00:00:00Z"   # date written into the fictional records
DEMO_CLOCK = "2026-12-13T12:00:00Z"    # the clock the tests and the evaluation pin
FIXTURE_VERSION = "fixture-2026-12-12.2"

# lots: kind range (prefix + same-width numbers), list, prefix, all, unreliable (text kept as written)
# dates: kind day (from/to ISO days) or month (from/to YYYY-MM); style picks the rendering

CPSC = [
    dict(key="C1", number="FICT-CPSC-26C-001", klass="child", brand="Pebblecart", firm="Pebblecart Goods Co. (fictional)",
         product="Pebblecart Trail strollers", ptype="Strollers", models=["PB-310", "PB-310X"],
         lots=dict(kind="range", prefix="", a="2307", b="2312"), where="on a label under the seat",
         hazard="The folding hinge can release while in use, posing a fall hazard to children.",
         remedy="Consumers should immediately stop using the recalled strollers and contact Pebblecart for a free hinge repair kit.",
         recall_date="2026-11-20", units="About 4,100"),
    dict(key="C2", number="FICT-CPSC-26C-002", klass="child", brand="Sprout & Co", firm="Sprout & Co Home (fictional)",
         product="Sprout & Co Perch high chairs", ptype="High Chairs", models=["HC-22", "HC-22B"],
         dates=dict(kind="day", a="2026-01-01", b="2026-03-31", style="long"), where="on the back of the seat",
         hazard="The tray lock can disengage, posing a fall hazard.",
         remedy="Consumers should stop using the high chairs and contact Sprout & Co for a free replacement tray lock.",
         recall_date="2026-10-02", units="About 9,800"),
    dict(key="C3", number="FICT-CPSC-26C-003", klass="child", brand="Tidepool", firm="Tidepool Baby Supply (fictional)",
         product="Tidepool Float baby bath seats", ptype="Bath Seats", models=["BB-07"],
         lots=dict(kind="list", values=["0457", "0458", "0460"]), where="under the suction cups",
         hazard="The suction cups can detach, posing a drowning hazard.",
         remedy="Consumers should immediately stop using the bath seats and contact Tidepool for a full refund.",
         recall_date="2026-09-15", units="About 2,300"),
    dict(key="C4", number="FICT-CPSC-26C-004", klass="child", brand="Kitewing", firm="Kitewing Nursery (fictional)",
         product="Kitewing Drift crib mobiles", ptype="Crib Mobiles", models=["KX-200"],
         serials=dict(a="100001", b="109999"), where="on the battery cover",
         hazard="Small parts can detach, posing a choking hazard.",
         remedy="Consumers should remove the mobiles from cribs and contact Kitewing for a free replacement arm.",
         recall_date="2026-11-05", units="About 12,000"),
    dict(key="C5", number="FICT-CPSC-26C-005", klass="child", brand="Nimbletoy", firm="Nimbletoy Works (fictional)",
         product="Nimbletoy stacking block sets", ptype="Toys", models=["NT-55A"],
         dates=dict(kind="month", a="2025-11", b="2026-02"), where="inside the lid",
         hazard="A block can break into small pieces, posing a choking hazard.",
         remedy="Consumers should take the block sets away from children and contact Nimbletoy for a refund.",
         recall_date="2026-08-21", units="About 30,500"),
    dict(key="C6", number="FICT-CPSC-26C-006", klass="ambiguous_source", brand="Hushlite", firm="Hushlite Electronics (fictional)",
         product="Hushlite baby monitors", ptype="Baby Monitors", models=["HM-8080"],
         lots=dict(kind="unreliable", text="lot codes 23A1 through 24C9"), where="on the parent unit",
         hazard="The battery can overheat, posing a burn hazard.",
         remedy="Consumers should stop using the parent units and contact Hushlite for a free replacement battery.",
         recall_date="2026-07-30", units="About 6,700"),
    dict(key="C7", number="FICT-CPSC-26C-007", klass="child", brand="Brightbud", firm="Brightbud Outdoors (fictional)",
         product="Brightbud children's bicycle helmets", ptype="Helmets", models=["BH-12", "BH-14"],
         lots=dict(kind="range", prefix="L", a="2601", b="2612"), separators_allowed=True, where="on a sticker inside the shell",
         hazard="The helmets do not meet impact requirements, posing a head injury hazard.",
         remedy="Consumers should immediately stop using the helmets and contact Brightbud for a free replacement helmet.",
         recall_date="2026-12-01", units="About 18,200"),
    dict(key="C8", number="FICT-CPSC-26C-008", klass="child", brand="Snugwell", firm="Snugwell Baby (fictional)",
         product="Snugwell infant sleepers", ptype="Infant Sleepers", models=["SW-3"],
         dates=dict(kind="day", a="2025-10-01", b="2026-02-15", style="iso"), where="on the sewn-in label",
         hazard="The incline can cause infants to roll, posing a suffocation hazard.",
         remedy="Consumers should stop using the sleepers immediately and contact Snugwell for a full refund.",
         recall_date="2026-06-10", units="About 41,000"),
    dict(key="C9", number="FICT-CPSC-26P-009", klass="consumer", brand="Brewlane", firm="Brewlane Kitchen (fictional)",
         product="Brewlane Duo espresso machines", ptype="Coffee Makers", models=["CM-4410"],
         lots=dict(kind="range", prefix="B", a="2601", b="2612"), where="on the nameplate under the water tank",
         hazard="The steam wand can detach under pressure, posing a burn hazard.",
         remedy="Consumers should stop using the steam wand and contact Brewlane for a free replacement wand and installation guide.",
         recall_date="2026-11-28", units="About 7,400"),
    dict(key="C10", number="FICT-CPSC-26P-010", klass="consumer", brand="Ovenmate", firm="Ovenmate Appliances (fictional)",
         product="Ovenmate Slim toaster ovens", ptype="Toaster Ovens", models=["TO-9"],
         lots=dict(kind="all"), where="on the bottom panel",
         hazard="The door glass can shatter, posing a laceration hazard.",
         remedy="Consumers should unplug the toaster ovens and contact Ovenmate for a full refund.",
         recall_date="2026-05-19", units="About 15,000"),
    dict(key="C11", number="FICT-CPSC-26C-011", klass="ambiguous_source", brand="Puddlejump", firm="Puddlejump Kids (fictional)",
         product="Puddlejump activity bouncers", ptype="Bouncers", models=["PJ-40"],
         lots=dict(kind="unreliable", text="lots 2401-09"), where="on the frame",
         hazard="The frame can collapse, posing a fall hazard.",
         remedy="Consumers should stop using the bouncers and contact Puddlejump for a free repair.",
         recall_date="2026-04-22", units="About 3,900"),
]

NHTSA_VEHICLES = [
    dict(key="V1", number="FICT-NHTSA-26V-001", make="FICTORA", model="VELA", years=["2024", "2025"],
         firm="Fictora Motors (fictional)", component="SEAT BELTS:REAR:BUCKLE ASSEMBLY",
         summary="Fictora Motors (fictional) is recalling certain {year} Fictora Vela vehicles. The rear center seat belt buckle may not latch fully.",
         consequence="An unlatched seat belt increases the risk of injury in a crash.",
         remedy="Dealers will replace the rear center buckle, free of charge. Owner notification letters are expected to be mailed in January 2027.",
         received="11/03/2026"),
    dict(key="V2", number="FICT-NHTSA-26V-002", make="CORVANE", model="STRIDER", years=["2023"],
         firm="Corvane Auto (fictional)", component="ELECTRICAL SYSTEM:BATTERY",
         summary="Corvane Auto (fictional) is recalling certain {year} Corvane Strider vehicles. The battery cable may loosen.",
         consequence="A loose cable can cause a loss of drive power, increasing the risk of a crash.",
         remedy="Dealers will inspect and tighten the battery cable, free of charge.", received="09/14/2026"),
    dict(key="V3", number="FICT-NHTSA-26V-003", make="HALDOR", model="TREKLINE", years=["2025", "2026"],
         firm="Haldor Vehicles (fictional)", component="STEERING:COLUMN",
         summary="Haldor Vehicles (fictional) is recalling certain {year} Haldor Trekline vehicles. A steering column bolt may be under-torqued.",
         consequence="A loose bolt can affect steering control, increasing the risk of a crash.",
         remedy="Dealers will tighten the steering column bolt, free of charge.", received="10/22/2026"),
    dict(key="V4", number="FICT-NHTSA-26V-004", make="MAPLECREST", model="JUNO", years=["2024"],
         firm="Maplecrest Motor Co. (fictional)", component="AIR BAGS:FRONTAL",
         summary="Maplecrest Motor Co. (fictional) is recalling certain {year} Maplecrest Juno vehicles. The passenger air bag sensor may misread occupancy.",
         consequence="The air bag may not deploy as intended, increasing the risk of injury.",
         remedy="Dealers will update the occupant classification software, free of charge.", received="08/05/2026"),
]

NHTSA_SEATS = [
    dict(key="S1", number="FICT-NHTSA-26C-001", make="TANDEM NEST", model="ORBIT 3", year="2026", brand="Tandem Nest",
         firm="Tandem Nest (fictional)", models=["TS-0420", "TS-0421"],
         dates=dict(kind="day", a="2026-03-01", b="2026-04-30", style="long"),
         defect="The harness adjuster may slip.", consequence="A slipping harness may not restrain a child in a crash.",
         remedy="Tandem Nest will send owners a free replacement harness adjuster.", received="06/02/2026"),
    dict(key="S2", number="FICT-NHTSA-26C-002", make="CUBBYRIDE", model="GLIDE", year="2026", brand="Cubbyride",
         firm="Cubbyride Inc. (fictional)", models=["CR-77"],
         dates=dict(kind="month", a="2025-11", b="2026-01"),
         defect="The base latch may not lock.", consequence="An unlocked base can increase the risk of injury in a crash.",
         remedy="Cubbyride will send owners a free replacement base.", received="03/18/2026"),
    dict(key="S3", number="FICT-NHTSA-26C-003", make="LITTLE HARBOR", model="VOYAGER", year="2026", brand="Little Harbor",
         firm="Little Harbor Goods (fictional)", models=["LH-100A"],
         dates=dict(kind="day", a="2026-06-01", b="2026-06-30", style="us"),
         defect="The chest clip may crack.", consequence="A cracked clip may let the harness straps move in a crash.",
         remedy="Little Harbor will send owners a free replacement chest clip.", received="09/09/2026"),
]

OPENFDA_FOOD = [
    dict(key="F1", number="FICT-FDA-26F-001", brand="Hollow Creek", firm="Hollow Creek Foods LLC (fictional)",
         product="Hollow Creek Oat Bites", desc_extra="12 oz bags", upc="0 12345 67890 5",
         lots=dict(kind="range", prefix="", a="26015", b="26030"), best_by=dict(kind="day", a="2027-06-30", b="2027-06-30", style="us"),
         reason="Product may contain undeclared milk.", classification="Class II", initiated="20261104"),
    dict(key="F2", number="FICT-FDA-26F-002", brand="Marigold Farms", firm="Marigold Farms Inc. (fictional)",
         product="Marigold Farms Peanut Spread", desc_extra="16 oz jars", upc="0 98765 43210 1",
         lots=dict(kind="list", values=["0731", "0732"]),
         reason="Product may be contaminated with Salmonella.", classification="Class I", initiated="20261020"),
    dict(key="F3", number="FICT-FDA-26F-003", brand="Riverbend", firm="Riverbend Frozen Co. (fictional)",
         product="Riverbend Sweet Peas", desc_extra="1 lb frozen bags",
         best_by=dict(kind="day", a="2027-01-15", b="2027-02-28", style="us"),
         reason="Product may be contaminated with Listeria monocytogenes.", classification="Class I", initiated="20261111"),
    dict(key="F4", number="FICT-FDA-26F-004", brand="Sunpatch", firm="Sunpatch Orchards (fictional)",
         product="Sunpatch Apple Juice", desc_extra="64 fl oz bottles",
         lots=dict(kind="prefix", prefix="AJ6"),
         reason="Product may contain elevated levels of patulin.", classification="Class II", initiated="20260918"),
    dict(key="F5", number="FICT-FDA-26F-005", brand="Glimmerfin", firm="Glimmerfin Smokehouse (fictional)",
         product="Glimmerfin Smoked Salmon", desc_extra="4 oz packages",
         lots=dict(kind="range", prefix="SS-", a="1101", b="1130"),
         reason="Product may be contaminated with Listeria monocytogenes.", classification="Class I", initiated="20261201"),
]

OPENFDA_DRUG = [
    dict(key="D1", number="FICT-FDA-26D-001", brand="Clearleaf", firm="Clearleaf Pharma (fictional)",
         product="Clearleaf Allergy Relief Tablets", desc_extra="10 mg, 30-count bottles",
         lots=dict(kind="list", values=["CL2604", "CL2605"]),
         reason="Failed dissolution specifications.", classification="Class II", initiated="20261015"),
    dict(key="D2", number="FICT-FDA-26D-002", brand="Northfen", firm="Northfen Labs (fictional)",
         product="Northfen Cough Syrup", desc_extra="4 fl oz bottles",
         lots=dict(kind="range", prefix="NF", a="1001", b="1040"),
         reason="Microbial contamination.", classification="Class II", initiated="20261102"),
]

# A changed version of a notice, for the alert tests. Fictional.
INGEST_UPDATES = [
    dict(key="U1", source="cpsc_recalls", base="C1", action="update", last_publish="2026-12-20",
         note="Lot range extended to 2314.", lots=dict(kind="range", prefix="", a="2307", b="2314")),
    dict(key="U3", source="openfda_food_enforcement", base="F1", action="update", last_publish="2026-12-21",
         note="Background enforcement record updated; never used for alerts."),
]


def all_specs() -> dict:
    return {"cpsc": CPSC, "nhtsa_vehicles": NHTSA_VEHICLES, "nhtsa_seats": NHTSA_SEATS,
            "openfda_food": OPENFDA_FOOD, "openfda_drug": OPENFDA_DRUG}


def spec(key: str) -> dict:
    for group in all_specs().values():
        for s in group:
            if s["key"] == key:
                return s
    raise KeyError(key)
