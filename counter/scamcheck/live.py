"""The only network calls Scam Check can make, and only when the person running Counter sets COUNTER_LIVE_LINKS=1.

Off (the default) nothing here runs: a short link stays "hides where it goes" and a domain's age stays unknown.

On, two questions are asked, at most MAX_LOOKUPS of each per check:

- Where does a short link point? One HEAD request to the shortening service itself (a host on the packaged list),
  redirects not followed, repeated only while the next stop is another listed shortener. The page the link finally
  leads to is never opened.
- When was a domain registered? One RDAP lookup at rdap.org, which passes the question on to the registry.

Both send the link or the domain to a third party; that is why they are off unless asked for. Every failure is an
answer of "unknown", never a guess. Each request made is reported to `log` (core/weblog.py), so the service can write
it down for the workspace it was made for.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Iterable
from urllib.parse import urljoin, urlsplit

from .. import config
from . import domains

ENV = config.LIVE_LINKS
RDAP = "https://rdap.org/domain/"
AGENT = {"User-Agent": "counter-scamcheck/1 (domain checks only)"}
MAX_LOOKUPS = 5
MAX_HOPS = 3
TIMEOUT = 6
_DOMAIN = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,24}$")
# fn(request, timeout, follow) -> (status, headers, body bytes)
Opener = Callable[[urllib.request.Request, float, bool], tuple[int, dict[str, str], bytes]]


def enabled() -> bool:
    return config.live_links()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None                 # a redirect then surfaces as HTTPError carrying the Location header


def default_opener() -> Opener:
    """fn(request, timeout, follow) -> (status, headers, body bytes). `follow` False never follows a redirect."""
    plain = urllib.request.build_opener(_NoRedirect)
    following = urllib.request.build_opener()

    def go(req: urllib.request.Request, timeout: float, follow: bool) -> tuple[int, dict[str, str], bytes]:
        try:
            with (following if follow else plain).open(req, timeout=timeout) as r:
                return r.status, dict(r.headers.items()), (r.read(200000) if follow else b"")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers.items()) if e.headers else {}, b""
    return go


class Net:
    """Live answers for one check. `opener` is replaceable so tests never touch the network."""

    def __init__(self, shorteners: Iterable[str], opener: Opener | None = None, log: Callable[..., None] | None = None) -> None:
        self.shorteners = frozenset(shorteners)
        self._open = opener or default_opener()
        self._log = log             # fn(method, url, what_for, answer, started, why): one call per request made
        self.asked = {"unshorten": 0, "age": 0}

    def _ask(self, req: urllib.request.Request, follow: bool, what_for: str) -> tuple[int, dict[str, str], bytes]:
        """One request, reported to `log` whether or not it was answered."""
        started = time.monotonic()
        try:
            got = self._open(req, TIMEOUT, follow)
        except Exception as e:
            if self._log:
                self._log(req.get_method(), req.full_url, what_for, None, started, f"no answer ({type(e).__name__})")
            raise
        if self._log:
            self._log(req.get_method(), req.full_url, what_for, f"HTTP {got[0]}", started)
        return got

    def unshorten(self, url: str) -> dict:
        """Where a short link points, asking only shortening services. {"resolved": bool, "host", "domain", "why"}."""
        if self.asked["unshorten"] >= MAX_LOOKUPS:
            return {"resolved": False, "why": "too many short links in one message"}
        self.asked["unshorten"] += 1
        current = url if "://" in url else "http://" + url
        for _ in range(MAX_HOPS):
            host = domains.to_ascii(urlsplit(current).hostname or "")
            if domains.registrable(host) not in self.shorteners:
                break
            try:
                status, headers, _ = self._ask(urllib.request.Request(current, method="HEAD", headers=AGENT), False,
                                               "where a short link points")
            except (urllib.error.URLError, OSError, ValueError) as e:
                return {"resolved": False, "why": f"no answer ({type(e).__name__})"}
            location = next((v for k, v in headers.items() if k.lower() == "location"), None)
            if status not in (301, 302, 303, 307, 308) or not location:
                return {"resolved": False, "why": f"the shortener answered {status}"}
            current = urljoin(current, location)
            if urlsplit(current).scheme not in ("http", "https"):
                return {"resolved": False, "why": "the short link does not point to a web address"}
        final = domains.to_ascii(urlsplit(current).hostname or "")
        d = domains.registrable(final)
        if not d or d in self.shorteners:
            return {"resolved": False, "why": "still shortened after three hops"}
        return {"resolved": True, "host": final, "domain": d}

    def age(self, domain: str) -> dict:
        """{"registered": "YYYY-MM-DD" | None, "status": "ok" | "not found" | "unknown"}."""
        if not _DOMAIN.match(domain or "") or self.asked["age"] >= MAX_LOOKUPS:
            return {"registered": None, "status": "unknown"}
        self.asked["age"] += 1
        try:
            req = urllib.request.Request(RDAP + domain, headers={**AGENT, "Accept": "application/rdap+json"})
            status, _, body = self._ask(req, True, "when a domain was registered")
            if status == 404:
                return {"registered": None, "status": "not found"}
            if status != 200:
                return {"registered": None, "status": "unknown"}
            for ev in json.loads(body.decode("utf-8", "replace")).get("events", []):
                when = str(ev.get("eventDate") or "")[:10]
                if ev.get("eventAction") == "registration" and re.fullmatch(r"\d{4}-\d\d-\d\d", when):
                    return {"registered": when, "status": "ok"}
        except (urllib.error.URLError, OSError, ValueError, AttributeError, TypeError):
            pass
        return {"registered": None, "status": "unknown"}
