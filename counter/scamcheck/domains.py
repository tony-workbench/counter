"""Find every link in a message and name the domain it really belongs to. Nothing here touches the network.

`registrable(host)` gives the part of a host name that someone registers: "secure.chase.com.evil.top" is "evil.top",
"www.amazon.co.uk" is "amazon.co.uk" and "paypal-login.web.app" is a site of its own on a shared host.

Limit, on purpose: this is not the full Public Suffix List. It knows
  - the two-part endings of country domains that follow the usual pattern (`co.uk`, `com.au`, `gov.in`: a two-letter
    country code with one of SECOND_LEVEL in front), and
  - the shared hosts in SHARED_HOSTS, where every name in front is a different owner.
Any other ending is read as one part. So a rare multi-part ending ("city.kawasaki.jp") is read too short, and two
owners under it look like one domain. A look-alike check is not weakened by that: the name in front is then compared
as a subdomain. A country domain that sells `co.xx` or `com.xx` to anyone is read too long, which only makes a name in
front of it count as the registered name.
"""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

SECOND_LEVEL = frozenset("ac co com edu go gob gouv gov govt ltd me mil ne net nhs nom or org plc sch".split())
SHARED_HOSTS = frozenset("""
    web.app firebaseapp.com appspot.com pages.dev workers.dev r2.dev github.io gitlab.io netlify.app vercel.app
    herokuapp.com onrender.com fly.dev glitch.me repl.co replit.app blogspot.com wordpress.com weebly.com wixsite.com
    wix.com webflow.io square.site myshopify.com godaddysites.com azurewebsites.net cloudfront.net amazonaws.com
    windows.net ngrok.io ngrok-free.app duckdns.org ddns.net hopto.org zapto.org sytes.net 000webhostapp.com
    carrd.co framer.app framer.website notion.site surge.sh mystrikingly.com site123.me yolasite.com tumblr.com
    co.com uk.com us.com eu.com de.com gb.net co.uk.com
""".split())

_URL = re.compile(r"(?i)\b((?:https?:/{1,2}|hxxps?://|www\.)[^\s<>\"'()\[\]{}|]+)")
_BARE = re.compile(r"(?i)(?<![@\w.-])((?:[a-z0-9\u00a1-\uffff](?:[a-z0-9\u00a1-\uffff-]{0,61}[a-z0-9\u00a1-\uffff])?\.)+"
                   r"[a-z\u00a1-\uffff]{2,24})(/[^\s<>\"'()\[\]{}|]*)?")
_BARE_IP = re.compile(r"(?<![\w.:/@-])((?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3})(/[^\s<>\"'()\[\]{}|]*)(?![\w.])")
_EMAIL = re.compile(r"(?i)[a-z0-9._%+-]+@((?:[a-z0-9\u00a1-\uffff-]+\.)+[a-z\u00a1-\uffff]{2,24})")
_FILE = re.compile(r"(?i)\.(jpe?g|png|gif|pdf|docx?|xlsx?|csv|zip|exe|txt|html?|php|json|md|py|js)$")
# endings a bare "word.word" may have to count as a link without http:// or www. in front
BARE_ENDINGS = frozenset("""
    com net org info biz co io app me top xyz site online shop store live club vip cc tv dev link click icu cyou work
    support help page tech pro cloud email finance bank pay us uk ca au de fr es it nl ie in jp cn ru br mx nz za ch se
    no dk fi pl cz at be pt gr tr sg hk my ph id th vn kr tw ae sa il eu asia mobi name today world life fun buzz win
    bid loan review country stream gdn men party date trade webcam download racing science accountant cricket faith
    ly gd gy fr gg ws to at la
""".split())
MAX_LINKS = 200


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def to_ascii(host: str) -> str:
    host = (host or "").strip().strip(".").lower()
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


def to_unicode(host: str) -> str:
    try:
        return host.encode("ascii").decode("idna")
    except UnicodeError:
        return host


def split_host(host: str) -> tuple[str, str, str]:
    """(subdomain, registered name, ending) of a host, all in ASCII form. Empty strings when it has no ending."""
    host = to_ascii(host)
    labels = [p for p in host.split(".") if p]
    if len(labels) < 2 or is_ip(host):
        return "", "", ""
    take = 1
    for n in (3, 2):
        if len(labels) > n and ".".join(labels[-n:]) in SHARED_HOSTS:
            take = n
            break
    else:
        if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-1].isalpha() and labels[-2] in SECOND_LEVEL:
            take = 2
    return ".".join(labels[:-take - 1]), labels[-take - 1], ".".join(labels[-take:])


def registrable(host: str) -> str | None:
    """The part of a host name someone registers, or the address itself for a bare internet address."""
    host = to_ascii(host)
    if not host:
        return None
    if is_ip(host):
        return host.strip("[]")
    _, name, ending = split_host(host)
    return f"{name}.{ending}" if name and ending else None


def subdomain(host: str) -> str:
    return split_host(host)[0]


def label(domain: str) -> str:
    """'amazon.co.uk' -> 'amazon': the registered name without its ending, in Unicode."""
    return to_unicode(split_host(domain)[1] or domain.split(".")[0])


def read_link(raw: str) -> dict | None:
    """One link as given (with or without http://): its host, registrable domain and path. None when it has no host."""
    url = re.sub(r"(?i)^hxxp", "http", raw.strip())
    url = re.sub(r"(?i)^(https?):/{1,2}", lambda g: g.group(1).lower() + "://", url)
    if not url.lower().startswith("http"):
        url = "http://" + url
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").strip(".")       # user:password@ in front of the host is dropped here
    except ValueError:
        return None
    d = registrable(host)
    if not d:
        return None
    return {"url": raw, "norm": url, "host": to_ascii(host), "domain": d, "ip": is_ip(d),
            "path": (parts.username or "") + " " + parts.path + " " + parts.query}


def find(text: str) -> list[dict]:
    """Every link in the text, in order, each with `range`: the exact [start, end) of its characters in the text."""
    found, taken = [], []

    def free(a: int, b: int) -> bool:
        return all(b <= x or a >= y for x, y in taken)

    def add(a: int, b: int, link: dict | None) -> None:
        if link and len(found) < MAX_LINKS:
            taken.append((a, b))
            found.append({**link, "range": [a, b]})

    for m in _URL.finditer(text):
        raw = m.group(1).rstrip(".,;:!?")
        add(m.start(1), m.start(1) + len(raw), read_link(raw))
    for m in _BARE_IP.finditer(text):
        if free(m.start(), m.end()):
            add(m.start(), m.end(), read_link(m.group(0)))
    for m in _BARE.finditer(text):
        raw = m.group(0).rstrip(".,;:!?")
        host = m.group(1).rstrip(".")
        a, b = m.start(), m.start() + len(raw)
        if not free(a, b) or _FILE.search(host) or host.replace(".", "").isdigit():
            continue
        ending = to_ascii(host).rsplit(".", 1)[-1]
        if ending not in BARE_ENDINGS and not ending.startswith("xn--"):
            continue                    # "e.g" or "Mr.Smith": not an address
        if a and text[a - 1] == "@":
            continue
        add(a, b, read_link(raw))
    found.sort(key=lambda f: f["range"][0])
    return found


def sender_address(sender: str | None) -> dict | None:
    """The address in a sender line ('"PayPal" <service@intl.paypal.com>'): its domain and where it sits in the line."""
    if not sender:
        return None
    m = _EMAIL.search(sender)
    if not m:
        return None
    d = registrable(m.group(1))
    return {"host": to_ascii(m.group(1)), "domain": d, "range": [m.start(1), m.end(1)]} if d else None
