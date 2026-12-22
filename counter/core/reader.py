"""The one place a model is called. A model here only reads: it copies what a photo, a statement line or a message
says into a fixed form. Every decision after that is code: the model reads, rules decide.

No model is called unless the person running Counter turns one on. The default, `Toolkit(home)`, has none, and every
tool then works from what is typed or pasted. Three readers exist:

- `LiveReader`: Google Gemini 4 Hydrogen (`google/gemini-4-hydrogen`) through fal.ai's OpenAI-compatible endpoint.
  The key comes from the environment variable FAL_KEY and is sent to fal.run and to no other host. Another endpoint
  can be used only with a key given for that endpoint by name; the environment key never goes anywhere else.
- `Recorder`: wraps a reader and keeps each reply in a folder, one file per request.
- `Replay`: answers from such a folder and never calls anything. The evaluations and the page's examples use it, so
  they run with no key and no network and give the same answer every time.

A reply that is late raises ModelTimeout; one that is not the JSON object asked for raises ModelMalformed. Callers
turn both into "not sure" and never into a guess.

One reading of a photo never counts. `read_twice` asks the same question two times, the second time under another
task name and with other words at the end, and gives back, value by value, what both readings agree on and, where
they differ, both readings. A reading that fails leaves no agreed value at all.
"""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import urlsplit

from .. import config
from .model import ModelMalformed, ModelTimeout, Reader
from .money import Money, MoneyError
from .outbound import ReaderWaits

MODEL = "google/gemini-4-hydrogen"
URL = "https://fal.run/openrouter/router/openai/v1/chat/completions"
KEY_ENV = config.READER_KEY
RETRY_STATUS = (408, 409, 425, 429, 500, 502, 503, 504)


SECOND_TASK = "#2"
SECOND_WORDS = ("\n\nThis is a second, separate pass over the same material. Begin again at the start, look at every character "
                "yourself, and reply in the same JSON form as described above.")


class ReaderOff(RuntimeError):
    """No reader is turned on, or its key is missing."""


def request_id(task: str, instructions: str, text: str, images: Sequence[bytes] = ()) -> str:
    """The name a request is recorded under: the same question always has the same name."""
    h = hashlib.sha256()
    for part in (task, instructions, text, *[hashlib.sha256(i).hexdigest() for i in images]):
        h.update(part.encode() + b"\0")
    return h.hexdigest()


def parse_object(raw: Any) -> dict[str, Any]:
    """The JSON object in a model's reply. Text around it, or a code fence, is dropped; anything else is malformed."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        raise ModelMalformed("the reply is not text")
    a, b = raw.find("{"), raw.rfind("}")
    if a < 0 or b <= a:
        raise ModelMalformed("the reply holds no JSON object")
    try:
        out = json.loads(raw[a:b + 1])
    except ValueError:
        raise ModelMalformed("the reply is not valid JSON") from None
    if not isinstance(out, dict):
        raise ModelMalformed("the reply is not a JSON object")
    return out


MAX_REPLY_BYTES = 2_000_000
USAGE_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens")


def usage_of(reply: Any) -> dict | None:
    """The token counts a service reports with its reply (the OpenAI-style `usage` object), as whole numbers under
    this program's own names. A count that is missing or is not a whole number is None; no usage at all gives None."""
    usage = reply.get("usage") if isinstance(reply, dict) else None
    if not isinstance(usage, dict):
        return None
    details = usage.get("prompt_tokens_details")
    raw = (usage.get("prompt_tokens"), details.get("cached_tokens") if isinstance(details, dict) else None, usage.get("completion_tokens"))
    out = {name: (v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 2 ** 53 else None) for name, v in zip(USAGE_FIELDS, raw)}
    return out if any(v is not None for v in out.values()) else None


def take_usage(reader: Reader) -> dict | None:
    """What the reader's last request on this thread cost, once: asking again gives None. A reader that keeps no
    usage (a stand-in, recorded replies) gives None."""
    take = getattr(reader, "take_usage", None)
    out = take() if callable(take) else None
    return out if isinstance(out, dict) else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _no_redirect() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirect)


class LiveReader:
    name = MODEL

    def __init__(self, key: str | None = None, url: str = URL, model: str = MODEL, timeout: float = 120, tries: int = 4,
                 opener: Callable[..., Any] | None = None) -> None:
        if key is None:
            if url != URL:
                raise ReaderOff("the environment key is only ever sent to fal.run; give a key for this endpoint by name")
            key = config.reader_key()
        if not key:
            raise ReaderOff(f"{KEY_ENV} is not set")
        if urlsplit(url).scheme != "https" and urlsplit(url).hostname not in ("127.0.0.1", "localhost"):
            raise ReaderOff("a reader endpoint must use https")
        self._key, self.url, self.model, self.timeout, self.tries = key, url, model, timeout, tries
        self._open = opener or _no_redirect().open     # the key goes to this one host and never follows a redirect elsewhere
        self.name = model
        self.sent_to = f"{model} at {urlsplit(url).hostname}"
        self._last = threading.local()      # one reader serves every request thread; each sees its own last usage

    def take_usage(self) -> dict | None:
        out, self._last.usage = getattr(self._last, "usage", None), None
        return out

    def __repr__(self) -> str:
        return f"LiveReader({self.model!r} at {urlsplit(self.url).hostname})"

    def read(self, task: str, instructions: str, text: str = "", images: Sequence[bytes] = ()) -> dict[str, Any]:
        content = [{"type": "text", "text": text}] if text else []
        for img in images:
            content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(img).decode()}})
        body = json.dumps({"model": self.model, "temperature": 0, "response_format": {"type": "json_object"},
                           "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": content}]}).encode()
        wait = 2.0
        self._last.usage = None
        for attempt in range(self.tries):
            req = urllib.request.Request(self.url, data=body, method="POST",
                                         headers={"Authorization": "Key " + self._key, "Content-Type": "application/json"})
            try:
                with self._open(req, timeout=self.timeout) as r:
                    reply = json.loads(r.read(MAX_REPLY_BYTES).decode("utf-8", "replace"))
                self._last.usage = usage_of(reply)      # kept also when the reply itself turns out unusable: it was paid for
                return parse_object(reply["choices"][0]["message"]["content"])
            except urllib.error.HTTPError as e:
                if e.code not in RETRY_STATUS or attempt == self.tries - 1:
                    raise (ModelTimeout if e.code in (408, 504) else ModelMalformed)(f"the reader answered {e.code}") from None
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt == self.tries - 1:
                    raise ModelTimeout("the reader did not answer in time") from None
            except (KeyError, IndexError, TypeError, ValueError):
                raise ModelMalformed("the reader's reply has no message") from None
            time.sleep(wait)
            wait *= 2
        raise ModelTimeout("the reader did not answer in time")


class Recorder:
    """Keeps every reply of another reader in a folder. A request already there is answered from the folder."""

    def __init__(self, reader: Reader, folder: str | Path) -> None:
        self.reader, self.folder, self.name = reader, Path(folder), reader.name
        self.sent_to = getattr(reader, "sent_to", reader.name)
        self.folder.mkdir(parents=True, exist_ok=True)
        self._last = threading.local()

    def take_usage(self) -> dict | None:
        out, self._last.usage = getattr(self._last, "usage", None), None
        return out

    def read(self, task: str, instructions: str, text: str = "", images: Sequence[bytes] = ()) -> dict[str, Any]:
        path = self.folder / (request_id(task, instructions, text, images) + ".json")
        self._last.usage = None
        if path.exists():       # answered from the folder: nothing was asked, so nothing was used
            return json.loads(path.read_text(encoding="utf-8"))["reply"]
        try:
            reply = self.reader.read(task, instructions, text, images)
        finally:
            self._last.usage = take_usage(self.reader)
        doc = {"task": task, "model": self.name, "reply": reply}
        if self._last.usage is not None:    # a recording made before usage was kept has no such key and stays valid
            doc["usage"] = self._last.usage
        path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        return reply


class Replay:
    """Answers from recorded replies and calls nothing. A request that was never recorded is a timeout, so the caller
    says "not sure" exactly as it would with a reader that does not answer."""

    def __init__(self, folder: str | Path) -> None:
        self.folder = Path(folder)
        self.name = "recorded replies"
        self.sent_to, self.leaves_computer = "replies recorded on this computer", False
        self.misses = []

    def read(self, task: str, instructions: str, text: str = "", images: Sequence[bytes] = ()) -> dict[str, Any]:
        path = self.folder / (request_id(task, instructions, text, images) + ".json")
        if not path.exists():
            self.misses.append(task)
            raise ModelTimeout("no recorded reply for this request")
        doc = json.loads(path.read_text(encoding="utf-8"))
        self.name = doc.get("model", self.name)
        return parse_object(doc["reply"])


# ---------------------------------------------------------------- two readings, accepted where they agree
def as_printed(value: Any) -> Any:
    """Text compared as written; only the space around it is dropped."""
    return value.strip() if isinstance(value, str) else value


def any_case(value: Any) -> Any:
    """Text where letter case and the amount of space between words carry no meaning (a name, a code, a label)."""
    return " ".join(value.split()).casefold() if isinstance(value, str) else value


def money_units(currency: str | None = None) -> Callable[[Any], Any]:
    """A comparison for printed amounts: "12.50" and "12.5" are the same whole minor units. Text that is not an amount
    is compared as printed."""
    def key(value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return value
        try:
            m = Money.parse(str(value), currency)
        except MoneyError:
            return as_printed(value)
        return (m.minor, m.currency)
    return key


def compare(first: Any, second: Any, fields: dict[str, Any]) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    """(agreed, differ) for two replies. `fields` maps a value's name to the comparison used for it (as_printed,
    any_case, money_units(...) or any function of one value); a name may also map to (getter, comparison) when the value
    does not sit at the top of the reply. agreed[name] is the value as the first reading wrote it; differ[name] is
    [first, second]. A value that cannot be fetched or compared (the function raises) is a difference."""
    agreed, differ = {}, {}
    for name, how in fields.items():
        get, key = how if isinstance(how, tuple) else ((lambda reply, n=name: reply.get(n) if isinstance(reply, dict) else None), how)
        a = b = None
        try:
            a, b = get(first), get(second)
            same = key(a) == key(b)
        except (TypeError, ValueError, LookupError, AttributeError, ArithmeticError):     # a value of another shape than the comparison expects
            same = False
        if same:
            agreed[name] = a
        else:
            differ[name] = [a, b]
    return agreed, differ


class TwoReadings:
    """What `read_twice` gives back.

    first, second   the two replies; both None when either reading failed
    failed          None, or the ModelTimeout / ModelMalformed of the reading that failed
    calls           how many requests were made (1 when the first reading failed, otherwise 2)
    agreed          {name: value} for the values both readings give
    differ          {name: [first, second]} for the values they do not"""

    def __init__(self, first: dict[str, Any] | None = None, second: dict[str, Any] | None = None, failed: Exception | None = None,
                 calls: int = 0, agreed: dict[str, Any] | None = None, differ: dict[str, list[Any]] | None = None) -> None:
        self.first, self.second, self.failed, self.calls = first, second, failed, calls
        self.agreed, self.differ = agreed or {}, differ or {}

    @property
    def ok(self) -> bool:
        return self.failed is None


def read_twice(reader: Reader, task: str, instructions: str, text: str = "", images: Sequence[bytes] = (),
               fields: dict[str, Any] | None = None) -> TwoReadings:
    """Two independent readings of the same text or photo. The first is asked exactly as a single reading would be;
    the second is asked as task + "#2" with one more sentence after the instructions, so a recording keeps the two
    replies apart. With `fields` (see compare) the result says value by value what is agreed; without it the caller
    compares `first` and `second` itself.

    If either reading is late, malformed or not a JSON object, nothing is agreed: `failed` holds the error and both
    replies are dropped. When the person asked to be asked first (core/outbound.py), the two requests wait as one
    pair: neither is sent until the pair has its yes, one yes to either covers both, and `calls` is 0 while they wait."""
    replies, failed, calls = [], None, 0
    ask_pair = getattr(type(reader), "ask_pair", None)      # only the logged reader of a call has it; a stand-in is asked as it is
    if ask_pair is not None:
        try:
            ask_pair(reader, [(task, instructions, text, images), (task + SECOND_TASK, instructions + SECOND_WORDS, text, images)])
        except ReaderWaits as e:
            return TwoReadings(failed=e, calls=0)
    for n in (0, 1):
        calls += 1
        try:
            reply = reader.read(task + (SECOND_TASK if n else ""), instructions + (SECOND_WORDS if n else ""), text, images)
            if not isinstance(reply, dict):
                raise ModelMalformed("the reply is not a JSON object")
            replies.append(reply)
        except (ModelTimeout, ModelMalformed) as e:
            waits = isinstance(e, ReaderWaits)
            failed = failed or e
            if not waits:
                break
    if failed is not None:
        return TwoReadings(failed=failed, calls=calls)
    agreed, differ = compare(replies[0], replies[1], fields) if fields else ({}, {})
    return TwoReadings(replies[0], replies[1], None, calls, agreed, differ)
