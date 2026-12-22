"""Everything this program sends off this computer, kept per workspace and shown word for word.

With no reader set up and no live look-up switched on, nothing leaves, and the list is empty. When a tool does send
something (a reader is asked to read text or a photo; a web address is looked up), one row is written here before the
answer is used: who it went to, the exact words, the reply, how long it took and which result it was for. A photo is
kept as its size and digest, not as the picture. Two tools promise to store nothing of what is pasted into them (a bank
statement in Subscriptions, a sentence in Memory): for those the row keeps the instructions, the size and the digest of
what went, and neither the words nor the reply. The page "Under the hood" lists these rows.

Ask first. A workspace can switch on "ask me before anything is sent". Then a request to a reader is not sent: it
waits here with its exact words, the tool goes on with what its rules alone can say, and the person can say yes to
that one request. The yes covers those exact words once; running the step again sends it.

A photo is read twice (core/reader.read_twice), and one reading alone is never used. So the two requests of such a
reading wait as a pair: each row names the pair, one yes or no to either row answers both, and nothing is sent until
the pair has its yes. The pair's key is kept with the row's attachments, so the table needs no column for it.
"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import TYPE_CHECKING, Any, Iterable, Sequence

from .db import OUTBOUND_COLUMNS, Database
from .ids import digest, new_id, now_iso
from .model import ModelMalformed, ModelTimeout, Reader

if TYPE_CHECKING:
    from .kit import Context

STATES = ("sent", "no_answer", "unusable_answer", "waiting", "approved", "declined")
MAX_KEPT_TEXT = 20000


USAGE_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens")
_INSERT = ("INSERT INTO outbound (outbound_id, workspace_id, created_at, product, kind, sent_to, task, sent_text, attachments_json, "
           "request_digest, state, reply_text, ms, input_tokens, cached_input_tokens, output_tokens) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")


class BadAnswer(ValueError):
    """An answer about the outbound list that cannot be used: not true or false, or for a request that is not waiting.
    Deliberate, so its own words go to the caller (HTTP 400)."""


class ReaderWaits(ModelTimeout):
    """The request waits for the person's yes. To a tool this is a reader that did not answer."""


def ask_first(db: Database, ws: str) -> bool:
    row = db.one("SELECT ask_first FROM outbound_settings WHERE workspace_id=?", (ws,))
    return bool(row and row["ask_first"])


def set_ask_first(db: Database, ws: str, on: Any) -> dict[str, bool]:
    if on is not True and on is not False:
        raise BadAnswer("ask_first must be true or false")
    with db.tx() as c:
        c.execute("INSERT INTO outbound_settings VALUES (?,?) ON CONFLICT(workspace_id) DO UPDATE SET ask_first=excluded.ask_first", (ws, 1 if on else 0))
    return {"ask_first": on}


def _pair(attachments: list[Any]) -> str | None:
    return next((a.get("pair") for a in attachments if isinstance(a, dict) and a.get("kind") == "pair"), None)


def _usage(r: sqlite3.Row) -> dict[str, int | None] | None:
    """The token counts the service reported for this request; None when it reported none (or nothing was sent)."""
    out = {name: r[name] for name in USAGE_FIELDS}
    return out if any(v is not None for v in out.values()) else None


def _row(r: sqlite3.Row) -> dict[str, Any]:
    attachments = json.loads(r["attachments_json"])
    return {"outbound_id": r["outbound_id"], "at": r["created_at"], "tool": r["product"], "kind": r["kind"], "sent_to": r["sent_to"],
            "task": r["task"], "sent": r["sent_text"], "attachments": [a for a in attachments if not (isinstance(a, dict) and a.get("kind") == "pair")],
            "state": r["state"], "reply": r["reply_text"], "ms": r["ms"], "result_id": r["result_id"], "usage": _usage(r),
            "pair": _pair(attachments)}     # the same value on the two readings of one thing: one yes answers both


def listing(db: Database, ws: str, result_id: str | None = None) -> dict[str, Any]:
    """What this workspace sent, newest first, with the counts the page shows."""
    rows = [_row(r) for r in db.query(f"SELECT {OUTBOUND_COLUMNS} FROM outbound WHERE workspace_id=? ORDER BY created_at DESC, rowid DESC", (ws,))]
    if result_id is not None:
        rows = [r for r in rows if r["result_id"] == result_id]
    left = [r for r in rows if r["state"] in ("sent", "no_answer", "unusable_answer") and r["kind"] != "recorded_reply"]
    waiting = {r["pair"] or r["outbound_id"] for r in rows if r["state"] == "waiting"}      # a pair needs one yes
    return {"left_this_computer": len(left), "waiting_for_your_yes": len(waiting), "ask_first": ask_first(db, ws), "requests": rows}


def decide(db: Database, ws: str, outbound_id: str, yes: Any) -> dict[str, Any]:
    """The person's yes or no to one waiting request. For one of the two readings of one thing, the answer is for the
    pair: both rows take it. The same answer given again to a row that already has it changes nothing."""
    if yes is not True and yes is not False:
        raise BadAnswer("yes must be true or false")
    state = "approved" if yes else "declined"
    with db.tx() as c:
        row = c.execute("SELECT state, attachments_json FROM outbound WHERE outbound_id=? AND workspace_id=?", (outbound_id, ws)).fetchone()
        if row is None:
            raise LookupError("no such request")
        pair = _pair(json.loads(row["attachments_json"]))
        if row["state"] != "waiting" and not (pair and row["state"] == state):
            raise BadAnswer("this request is not waiting for an answer")
        both = [outbound_id]
        if pair:
            both = [r["outbound_id"] for r in c.execute("SELECT outbound_id, attachments_json FROM outbound WHERE workspace_id=? AND state='waiting'", (ws,))
                    if _pair(json.loads(r["attachments_json"])) == pair]
        for oid in both:
            c.execute("UPDATE outbound SET state=? WHERE outbound_id=? AND state='waiting'", (state, oid))
            if not yes:     # a request the person refused is not kept word for word
                c.execute("UPDATE outbound SET sent_text='' WHERE outbound_id=?", (oid,))
    out = {"outbound_id": outbound_id, "state": state, "next": "run the step again to send it" if yes else "nothing was sent"}
    return {**out, "pair": pair, "answered_together": sorted(set(both) | {outbound_id})} if pair else out


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def forget(c: sqlite3.Connection, ws: str, result_ids: Iterable[str]) -> None:
    for r in result_ids:
        c.execute("DELETE FROM outbound WHERE workspace_id=? AND result_id=?", (ws, r))


def note(ctx: Context, kind: str, sent_to: str, task: str, sent_text: str, state: str = "sent", reply_text: str | None = None, ms: int | None = None,
         attachments: Iterable[Any] = ()) -> str:
    """Write down one request a tool made by itself (a web look-up). Returns the row's id."""
    oid = new_id("out")
    with ctx.db.tx() as c:
        c.execute(_INSERT,
                  (oid, ctx.workspace_id, now_iso(), ctx.product.name, kind, sent_to, task, sent_text[:MAX_KEPT_TEXT], json.dumps(list(attachments)),
                   digest([kind, sent_to, task, sent_text]), state, None if reply_text is None else reply_text[:MAX_KEPT_TEXT], ms, None, None, None))
    ctx.sent.append(oid)
    return oid


class Logged:
    """A reader as one call of one workspace sees it: every request is written down, and waits when the person asked to be asked."""

    def __init__(self, reader: Reader, ctx: Context) -> None:
        self.reader, self.ctx, self.name = reader, ctx, getattr(reader, "name", "reader")
        self.sent_to = getattr(reader, "sent_to", None) or repr(reader)
        # a reader that answers from replies stored on this computer sends nothing; its rows say so and are not counted as sent
        self.kind = "reader" if getattr(reader, "leaves_computer", True) else "recorded_reply"
        self._cleared = set()       # digests of requests whose pair got its yes in this call

    def __getattr__(self, name: str) -> Any:
        return getattr(self.reader, name)       # anything else a stand-in offers in a test or an evaluation; none of it sends

    def _request(self, task: str, instructions: str, text: str, images: Sequence[bytes]) -> tuple[str, list[dict[str, Any]], str]:
        """(the words kept, the attachments kept, the digest a yes is given for) of one request."""
        words = instructions + ("\n\n" + text if text else "")
        attachments = [{"kind": "photo", "bytes": len(i), "digest": digest(bytes(i))} for i in images]
        key = digest([task, instructions, text, [a["digest"] for a in attachments]])
        if not self.ctx.product.keeps_sent_words:
            # this tool promises to store nothing of what was pasted: the row says that something went, how much, and not the words
            attachments.append({"kind": "text", "characters": len(text), "digest": digest(text), "kept": False})
            words = instructions
        return words, attachments, key

    def _wait(self, c: sqlite3.Connection, task: str, words: str, attachments: list[dict[str, Any]], key: str) -> None:
        """Leave one request waiting for the person's yes, once however often it is asked, and remember its row for the result."""
        ctx = self.ctx
        row = c.execute("SELECT outbound_id FROM outbound WHERE workspace_id=? AND request_digest=? AND state='waiting'", (ctx.workspace_id, key)).fetchone()
        oid = row["outbound_id"] if row else new_id("out")
        if row is None:
            c.execute(_INSERT,
                      (oid, ctx.workspace_id, now_iso(), ctx.product.name, self.kind, self.sent_to, task, words[:MAX_KEPT_TEXT],
                       json.dumps(attachments), key, "waiting", None, None, None, None, None))
        ctx.waits.append(oid)

    def ask_pair(self, requests: Sequence[tuple[str, str, str, Sequence[bytes]]]) -> None:
        """Two readings of one thing (core/reader.read_twice), each (task, instructions, text, images). With ask-first
        off this does nothing. With it on, the two are one question to the person: both wait, marked as a pair, until
        both have a yes (one yes to either gives it to both). Then both yeses are used up together and the two
        requests may go. Until then ReaderWaits is raised and neither is sent, so no reading leaves for nothing."""
        ctx = self.ctx
        if not ask_first(ctx.db, ctx.workspace_id):
            return
        made = [self._request(*r) for r in requests]
        pair = digest(sorted(key for _, _, key in made))
        with ctx.db.tx() as c:
            yes = [c.execute("SELECT outbound_id FROM outbound WHERE workspace_id=? AND request_digest=? AND state='approved' LIMIT 1",
                             (ctx.workspace_id, key)).fetchone() for _, _, key in made]
            if all(y is not None for y in yes):
                for y in yes:
                    c.execute("DELETE FROM outbound WHERE outbound_id=?", (y["outbound_id"],))      # the yes is used up by this one sending
                self._cleared.update(key for _, _, key in made)
                return
            for (task, *_), (words, attachments, key), y in zip(requests, made, yes):
                if y is None:
                    self._wait(c, task, words, [*attachments, {"kind": "pair", "pair": pair}], key)
        ctx.waiting += 1
        raise ReaderWaits("this request waits for your yes")

    def read(self, task: str, instructions: str, text: str = "", images: Sequence[bytes] = ()) -> dict[str, Any]:
        ctx = self.ctx
        words, attachments, key = self._request(task, instructions, text, images)
        keep = ctx.product.keeps_sent_words
        if key in self._cleared:
            self._cleared.discard(key)          # one of a pair that just got its yes (ask_pair)
        elif ask_first(ctx.db, ctx.workspace_id):
            with ctx.db.tx() as c:
                ok = c.execute("SELECT outbound_id FROM outbound WHERE workspace_id=? AND request_digest=? AND state='approved' LIMIT 1",
                               (ctx.workspace_id, key)).fetchone()
                if ok is not None:
                    c.execute("DELETE FROM outbound WHERE outbound_id=?", (ok["outbound_id"],))      # the yes is used up by this one sending
                else:
                    self._wait(c, task, words, attachments, key)
            if ok is None:
                ctx.waiting += 1
                raise ReaderWaits("this request waits for your yes")
        started, state, reply = time.monotonic(), "sent", None
        try:
            reply = self.reader.read(task, instructions, text, images)
            return reply
        except ModelTimeout:
            state = "no_answer"
            raise
        except ModelMalformed:
            state = "unusable_answer"
            raise
        finally:
            oid = new_id("out")
            take = getattr(self.reader, "take_usage", None)     # what the service says the request cost; a stand-in says nothing
            used = take() if callable(take) else None
            used = used if isinstance(used, dict) else {}
            with ctx.db.tx() as c:
                c.execute(_INSERT,
                          (oid, ctx.workspace_id, now_iso(), ctx.product.name, self.kind, self.sent_to, task, words[:MAX_KEPT_TEXT],
                           json.dumps(attachments), key, state,
                           None if reply is None or not keep else json.dumps(reply, sort_keys=True)[:MAX_KEPT_TEXT],
                           int((time.monotonic() - started) * 1000), *[_count(used.get(name)) for name in USAGE_FIELDS]))
            ctx.sent.append(oid)
