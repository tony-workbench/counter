"""One scorer per kind of task. Each is pure code with the same four parts: `check_item` (is the truth of an item well
formed), `score_item` (one item and one answer, or no answer), `WRONG_YES` (what its wrong-yes count means) and
`ANSWER` (the shape of an answer line)."""
from . import claims, memory_messages, memory_sharing, photos, receipts, scam, statements

SCORERS = {m.TASK: m for m in (claims, memory_messages, memory_sharing, photos, receipts, scam, statements)}
