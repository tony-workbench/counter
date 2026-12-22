# Reference lists that ship with the code

Counter ships no sample, no fixture and no evaluation item beside its code. The only data files in the package are the
public reference lists below. Each file states its own source and the day it was read, each is registered as a dated
source, and a tool whose list is switched off or out of date answers "not sure" instead of using it.
`tests/test_reference_data.py` fails when a data file is added to the package without being declared here and in
`counter.REFERENCE_DATA`.

| File | What it is | Source | Used by |
|---|---|---|---|
| `counter/scamcheck/data/brands.json` | The real web domains of well-known brands | Wikidata, the official-website property of each brand's item; each domain carries the link it was read from | Scam Check, to tell a brand's own domain from a look-alike |
| `counter/scamcheck/data/hosts.json` | Link-shortening services and free mail domains | Each entry carries its own source: the service's own site, or a published smishing data set | Scam Check, to see that a link hides where it goes, or that a "company" writes from a free mailbox |
| `counter/photocheck/data/aspca_plants_cat.json` | Plants toxic and non-toxic to cats | ASPCA Animal Poison Control Center plant lists | Photo Check |
| `counter/photocheck/data/aspca_plants_dog.json` | Plants toxic and non-toxic to dogs | ASPCA Animal Poison Control Center plant lists | Photo Check |
| `counter/photocheck/data/aspca_pet_foods.json` | People foods to keep away from pets | ASPCA Animal Poison Control Center, People Foods to Avoid Feeding Your Pets | Photo Check |
| `counter/photocheck/data/fda_major_allergens.json` | The nine major food allergens and the names they carry on labels | FDA, Food Allergies | Photo Check |

These lists are facts about the world read from the public pages named in each file. They are not advice, and a list
can be out of date: the snapshot day is in each file and in every answer that used it.
