"""Real-browser check of every page at 1440 x 900 and at 390 x 844 (a phone), for run_on_mac.sh.

Starts a local server with an empty data folder on a free 127.0.0.1 port, then opens each page below in headless Chrome
with its own temporary profile (so the session made on the first page is used by the rest):
  1. --dump-dom of the page with ?measure=1: site/assets/app.js waits until the page's requests have settled and writes
     what the browser shows into <pre id="dk-measure">;
  2. --screenshot of the same address;
  3. the same two in a 390 px wide frame, with a picture of the whole page as a phone shows it (<name>-phone.png).
The first pages are opened with nothing entered. Then the fictional notices of the evaluation (eval/recallcheck/fixtures)
are entered into a second workspace through the API, and the pages that show results are opened with it. `?act=<name>`
makes this script's server add a few lines to the page that press its buttons; the program itself knows nothing of it.

Each page must: be 1440 x 900 px, settle, make no failed request and no script error, show no error box and no leftover
"Loading", show no "undefined", "NaN", "[object Object]" or "Invalid Date", no CJK character, nothing wider than the
window, no cut-off text, no broken picture, no text under 12 px, its own key parts (and filled where it should have a
result), and give a PNG that is not one flat colour and was written by this run. The same layout rules hold at 390 px.
Text that is hidden on purpose for screen readers (.sr-only) is left out of the layout checks.
Pages with a result get a second picture, <name>-result.png: the 1440 x 900 slice that starts just above the result.

A tall headless window can give the page fewer pixels than asked, so it first finds the window height at which the page
gets 900 px. Writes <out>/report.json and the pictures; prints PASS or FAIL per page; exits 1 if a page fails and 2 if
the browser cannot run.
Usage: python3 scripts/screens.py [--chrome PATH] [--out DIR] [--only NAME ...]
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional, Sequence
from urllib.parse import parse_qs, urlparse

REPO = Path(__file__).resolve().parent.parent
MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
W, H = 1440, 900
BUDGET_MS = 6000

MAIN = ["label-form", "notices", "check-btn"]
# name, address, parts that must be on the page, parts that must hold at least this many characters,
# and (for results) the part to show in a second picture, "<name>-result.png"
EMPTY_PAGES = [
    ("start", "/recallcheck/", MAIN, {"where": 20, "notices": 10}),
    ("type-a-notice", "/recallcheck/?act=form", MAIN + ["notice-form"], {"notice-fields": 50}),
    ("paste-json", "/recallcheck/?act=json", MAIN + ["json-form"], {}),
    ("no-notices", "/recallcheck/?act=check", MAIN, {"result": 150}, "result"),
    ("sections-open", "/recallcheck/?act=open", MAIN, {"batch-details": 200, "data-details": 100, "eval-lines": 200}, "batch-details"),
    ("dossier", "/dossier/", ["pending", "list"], {}),
]
FILLED_PAGES = [
    ("notices", "/recallcheck/?act=details", MAIN, {"notices": 500}),
    ("edit-a-notice", "/recallcheck/?act=edit", MAIN + ["notice-form"], {}),
    ("matches", "/recallcheck/?result={matches}", MAIN, {"conditions": 100, "save": 50}, "result"),
    ("possible", "/recallcheck/?result={possible}", MAIN, {"conditions": 100}, "result"),
    ("vehicle", "/recallcheck/?result={vehicle}", MAIN, {"conditions": 100}, "result"),
    ("food", "/recallcheck/?result={food}", MAIN, {"conditions": 100}, "result"),
    ("no-match", "/recallcheck/?result={no_match}", MAIN, {"result": 150}, "result"),
    ("saved", "/recallcheck/?item={item}", MAIN, {"items": 20, "today": 20, "result": 100}, "saved"),
    ("batch", "/recallcheck/?act=batch", MAIN, {"batch-table": 100}, "batch-table"),
    ("dossier-filled", "/dossier/", ["pending", "list"], {"pending": 60}),
]
BATCH = ["a1, child_product, Pebblecart, PB-310, 2309", "a2, child_product, Pebblecart, PB-310", "b7, vehicle, Fictora, Vela, year=2024",
         "c3, consumer_product, Nobrand, ZZ-9"]
ACTS = {"form": "$('add-form').click();", "json": "$('add-json').click();",
        "check": "$('l-brand').value = 'Nobrand'; $('l-brand').dispatchEvent(new Event('input', { bubbles: true })); $('check-btn').click();",
        "open": "for (const d of document.querySelectorAll('details')) d.open = true;",
        "details": "document.querySelector('.notice-list details').open = true;",
        "edit": "[...document.querySelectorAll('.notice-list details')].find((d) => /FICT-FORM/.test(d.textContent)).querySelector('button').click();",
        "batch": "$('batch-details').open = true; $('batch-text').value = %s; document.querySelector('#batch-form button').click();"
                 % json.dumps("\n".join(BATCH))}
PHONE = (390, 844)
sys.path[:0] = [str(REPO), str(REPO / "eval" / "recallcheck")]

from counter.core.kit import Toolkit   # noqa: E402


class Stopped(Exception):
    pass


def find_chrome(arg: Optional[str]) -> Optional[str]:
    for c in (arg, os.environ.get("CHROME"), MAC_CHROME, shutil.which("google-chrome"), shutil.which("chromium")):
        if c and Path(c).exists():
            return c
    return None


def chrome(binary: str, profile: Path, args: list[str], window_h: int, timeout: int = 60, width: int = W) -> subprocess.CompletedProcess[str]:
    cmd = [binary, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", "--user-data-dir=%s" % profile, "--window-size=%d,%d" % (width, window_h),
           "--force-device-scale-factor=1", "--enable-logging=stderr", "--v=0"] + args
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Stopped("the browser did not finish within %d s" % timeout) from None


def with_measure(url: str) -> str:
    return url + ("&" if "?" in url else "?") + "measure=1"


def measure(binary: str, profile: Path, url: str, window_h: int, width: int = W) -> dict[str, Any]:
    r = chrome(binary, profile, ["--virtual-time-budget=%d" % BUDGET_MS, "--dump-dom", with_measure(url)], window_h, width=width)
    m = re.search(r'<pre id="dk-measure"[^>]*>(.*?)</pre>', r.stdout or "", re.S)
    if r.returncode != 0 or not m:
        raise Stopped("could not read what the browser drew for %s (exit %s): %s"
                      % (url, r.returncode, (r.stderr or "").strip()[-300:]))
    out = json.loads(html.unescape(m.group(1)))
    out["browser_errors"] = sorted({ln.strip()[:200] for ln in (r.stderr or "").splitlines() if "Uncaught" in ln})
    return out


def phone_address(url: str, height: int = PHONE[1]) -> str:
    """Chrome on a Mac gives no window narrower than 500 px, so the page is asked to show itself in a frame of this size."""
    return url + ("&" if "?" in url else "?") + "frame=%dx%d" % (PHONE[0], height)


def find_window(binary: str, profile: Path, url: str) -> int:
    """Window height at which the page gets 900 px, found by asking the page."""
    h = H
    got = None
    for _ in range(4):
        got = measure(binary, profile, url, h)["viewport"]
        if got[0] != W:
            raise Stopped("the page got %d px of width, not %d" % (got[0], W))
        if got[1] == H:
            return h
        h += H - got[1]
    raise Stopped("no window height gives the page %d px (last %s)" % (H, got))


def _png_chunks(data: bytes) -> tuple[Optional[bytes], list[bytes]]:
    """The header chunk and the picture-data chunks of a PNG file."""
    pos, idat, ihdr = 8, [], None
    while pos < len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            ihdr = body
        elif kind == b"IDAT":
            idat.append(body)
        pos += 12 + n
    return ihdr, idat


def _png_predicted(f: int, a: int, b: int, c: int) -> int:
    """What PNG filter `f` adds to a byte, from the byte to its left (a), above it (b) and above left (c)."""
    if f == 1:
        return a
    if f == 2:
        return b
    if f == 3:
        return (a + b) >> 1
    if f == 4:
        p = a + b - c
        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
        return a if pa <= pb and pa <= pc else b if pb <= pc else c
    return 0


def _png_unfilter(f: int, line: bytearray, prev: bytearray, stride: int, bpp: int) -> None:
    """Undo the filter of one row in place; `prev` is the row above it, already undone."""
    for x in range(stride):
        a = line[x - bpp] if x >= bpp else 0
        b = prev[x]
        c = prev[x - bpp] if x >= bpp else 0
        line[x] = (line[x] + _png_predicted(f, a, b, c)) & 255


def png_read(path: str) -> tuple[int, int, list[bytes]]:
    """(width, height, rows of RGB bytes) for an 8-bit RGB or RGBA PNG, no extra libraries."""
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    ihdr, idat = _png_chunks(data)
    w, h, depth, ctype = struct.unpack(">IIBB", ihdr[:10])
    if depth != 8 or ctype not in (2, 6) or ihdr[12] != 0:
        raise ValueError("PNG depth %d colour type %d is not handled" % (depth, ctype))
    bpp = 3 if ctype == 2 else 4
    raw = zlib.decompress(b"".join(idat))
    stride = w * bpp
    prev = bytearray(stride)
    rows = []
    for y in range(h):
        f = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        _png_unfilter(f, line, prev, stride, bpp)
        rows.append(bytes(line) if bpp == 3 else bytes(v for i, v in enumerate(line) if i % 4 != 3))
        prev = line
    return w, h, rows


def png_write(path: str, w: int, rows: list[bytes]) -> None:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff)
    raw = b"".join(b"\x00" + r for r in rows)
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, len(rows), 8, 2, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def cuts_line(y: int, bands: Sequence[Sequence[int]]) -> bool:
    """True when a picture starting y px down would show only the lower part of a line of text."""
    return any(b[0] < y < b[1] for b in bands)


def clear_start(top: int, limit: int, bands: Sequence[Sequence[int]], reach: int = 780) -> int:
    """The nearest start at or above `top` (and at most `limit`) that does not cut a line of text.
    It looks at most `reach` px higher, so the part the picture is for stays in it; when every start in
    that range cuts a line it keeps `top`, and cuts_line() then reports the cut."""
    want = max(0, min(top, limit))
    y = want
    for _ in range(500):
        hit = [b for b in bands if b[0] < y < b[1]]
        if not hit:
            return y if want - y <= reach else want
        y = max(0, min(b[0] for b in hit) - 2)
    return want


def shoot(binary: str, profile: Path, url: str, png: str, window_h: int, started: float, top: int = 0, bands: Sequence[Sequence[int]] = ()) -> dict[str, Any]:
    """Screenshot, kept to the 1440 x 900 slice of the page that starts `top` px down."""
    r = chrome(binary, profile, ["--virtual-time-budget=%d" % BUDGET_MS, "--screenshot=%s" % png, with_measure(url)], window_h)
    p = Path(png)
    if r.returncode != 0 or not p.is_file():
        raise Stopped("screenshot failed for %s (exit %s): %s" % (url, r.returncode, (r.stderr or "").strip()[-300:]))
    if p.stat().st_mtime < started:
        raise Stopped("%s is older than this run" % p.name)
    w, h, rows = png_read(png)
    cropped = False
    top = clear_start(top, max(0, h - H), bands)
    if w == W and h > H:   # some Chrome builds shoot the whole window; a tall window holds the whole page
        png_write(png, w, rows[top:top + H])
        w, h, rows = png_read(png)
        cropped = True
    colours = set()
    for y in range(0, h, 7):
        row = rows[y]
        for x in range(0, len(row) - 2, 3 * 11):
            colours.add(row[x:x + 3])
            if len(colours) > 64:
                break
    return {"png_size": [w, h], "cropped_from_window": cropped, "top": top, "distinct_colours_sampled": min(len(colours), 65)}


def shoot_result(binary: str, profile: Path, url: str, part: str, png: str, window_h: int, m: dict[str, Any], started: float) -> tuple[dict[str, Any], list[str]]:
    """Second picture for a sample result: open the page in a window tall enough for all of it, find where
    the result part sits, and keep the 1440 x 900 slice that starts just above it."""
    tall = min(max(window_h, int(m.get("doc_height") or 0) + (window_h - H) + 40), 12000)
    url = url + ("&" if "?" in url else "?") + "focus=" + part
    fm = measure(binary, profile, url, tall)
    f = fm.get("focus") or {}
    problems = []
    if f.get("missing"):
        problems.append("result picture: #%s not on the page" % part)
    elif not f.get("shown"):
        problems.append("result picture: #%s hidden" % part)
    elif fm.get("doc_height") and f.get("height", 0) <= 0:   # a browser with layout must draw it
        problems.append("result picture: #%s not drawn" % part)
    # start the picture where the page says no line of text is cut (safe_top), else a little above the part
    start = f.get("safe_top")
    if start is None:
        start = max(0, int(f.get("top") or 0) - 24)
    shot = shoot(binary, profile, url, png, tall, started, top=int(start), bands=f.get("bands") or [])
    shot.update(window_height=tall, focus=f)
    if shot["png_size"] != [W, H]:
        problems.append("result picture is %s, not %d x %d" % (shot["png_size"], W, H))
    if shot["distinct_colours_sampled"] < 4:
        problems.append("result picture is blank (%d colours)" % shot["distinct_colours_sampled"])
    if f.get("height", 0) > 0 and not (shot["top"] <= f["top"] < shot["top"] + H):
        problems.append("result picture does not reach #%s (at %s px)" % (part, f["top"]))
    if cuts_line(shot["top"], f.get("bands") or []):
        problems.append("result picture cuts a line of text at its top edge (%s px)" % shot["top"])
    # the page as laid out in the tall window gets the same layout rules as the first picture
    problems += ["in the tall window: " + p for p in layout_problems(fm)]
    return shot, problems


def phone_check(binary: str, profile: Path, url: str, png: str, started: float) -> tuple[dict[str, Any], list[str]]:
    """The page at phone width (390 px): the layout rules again, and a picture of the whole page."""
    m = measure(binary, profile, phone_address(url), PHONE[1], width=600)
    problems = []
    if m.get("viewport") != list(PHONE):
        problems.append("the page was %s, not %s" % (m.get("viewport"), list(PHONE)))
    if (m.get("doc_width") or 0) > PHONE[0]:
        problems.append("the page is %s px wide" % m["doc_width"])
    if m.get("js_errors") or m.get("failed_requests"):
        problems.append("script or request error: %s" % (m["js_errors"] + m["failed_requests"])[:3])
    problems += layout_problems(m)
    for b in m.get("scroll_boxes") or []:
        if b.get("wider_than_box") and not b.get("scrolls"):
            problems.append("the table in %s is %s px in a %s px box but does not move" % (b.get("label"), b.get("content_w"), b.get("box_w")))
    tall = min(int(m.get("doc_height") or PHONE[1]) + 40, 9000)
    r = chrome(binary, profile, ["--virtual-time-budget=%d" % BUDGET_MS, "--screenshot=%s" % png, with_measure(phone_address(url, tall))], tall, width=600)
    p = Path(png)
    if r.returncode != 0 or not p.is_file() or p.stat().st_mtime < started:
        raise Stopped("phone picture failed for %s (exit %s)" % (url, r.returncode))
    w, _, rows = png_read(png)
    png_write(png, PHONE[0], [row[:PHONE[0] * 3] for row in rows])
    return {"viewport": m.get("viewport"), "doc_width": m.get("doc_width"), "png_width_before_crop": w, "scroll_boxes": m.get("scroll_boxes")}, \
        ["at phone width: " + x for x in problems]


LAYOUT_RULES = (("wider_than_window", "wider than the window"), ("cut_text", "cut-off text"),
                ("overlap", "text drawn over other text or a box"), ("input_cut", "value does not fit its box"),
                ("squeezed", "text squeezed to a word or two per line"), ("split_tokens", "date or code split across lines"),
                ("outside_panel", "sticks out of its panel"), ("scrolled_on_load", "page scrolled by itself while loading"))


def layout_problems(m: dict[str, Any]) -> list[str]:
    """Layout findings from the page's own self-check (?measure=1); each needs a browser that lays out the page."""
    return ["%s: %s" % (label, "; ".join(map(str, m[k][:4]))) for k, label in LAYOUT_RULES if m.get(k)]


def judge(name: str, m: dict[str, Any], shot: dict[str, Any], need: list[str], filled: dict[str, int]) -> list[str]:
    problems = []
    if m.get("viewport") != [W, H]:
        problems.append("page got %s, not %d x %d" % (m.get("viewport"), W, H))
    if not m.get("settled"):
        problems.append("requests did not settle")
    bad_requests = [f for f in m.get("failed_requests", [])]
    if bad_requests:
        problems.append("failed requests: " + ", ".join("%s %s" % (f["path"], f["status"]) for f in bad_requests[:5]))
    for k, label in (("js_errors", "script error"), ("browser_errors", "browser reported"), ("alerts", "error box shown"),
                     ("leftover_loading", "still loading"), ("bad_text", "broken text"), ("broken_images", "broken picture")):
        if m.get(k):
            problems.append("%s: %s" % (label, "; ".join(map(str, m[k][:4]))))
    problems += layout_problems(m)
    if m.get("cjk"):
        problems.append("CJK characters shown")
    if (m.get("doc_width") or 0) > W:
        problems.append("page is %s px wide" % m["doc_width"])
    if 0 < (m.get("min_text_px") or 0) < 12:
        problems.append("text at %s px" % m["min_text_px"])
    if (m.get("text_chars") or 0) < 200:
        problems.append("only %s characters of text shown" % m.get("text_chars"))
    ids = m.get("ids", {})
    for i in need:
        if i not in ids:
            problems.append("#%s missing" % i)
        elif ids[i] < 0:
            problems.append("#%s hidden" % i)
    for i, n in filled.items():
        if ids.get(i, -1) < n:
            problems.append("#%s holds %s characters, expected at least %d" % (i, ids.get(i, "no"), n))
    if shot.get("png_size") != [W, H]:
        problems.append("screenshot is %s, not %d x %d" % (shot.get("png_size"), W, H))
    if shot.get("distinct_colours_sampled", 0) < 4:
        problems.append("screenshot is blank (%d colours)" % shot.get("distinct_colours_sampled", 0))
    return problems


def start_server(home: Path) -> tuple[ThreadingHTTPServer, Toolkit, str]:
    """The program's own server on a free loopback port, with the ?act= pages of this script added."""
    from counter import server
    kit, platform = server.build(str(home))

    class Handler(server.make_handler(kit, platform)):
        def do_GET(self) -> None:
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/seed":       # hands the second workspace's session to the browser
                return self._send(200, raw=("<!doctype html><title>seed</title><p>seeded</p><script>localStorage.clear();"
                                            "localStorage.setItem('dk.token',%s)</script><pre id=\"dk-measure\">{}</pre>"
                                            % json.dumps(q["token"][0])).encode(), ctype="text/html; charset=utf-8")
            if q.get("act"):
                page = (REPO / "site/recallcheck/index.html").read_text(encoding="utf-8")
                act = "<script>setTimeout(() => { const $ = (id) => document.getElementById(id); %s }, 400);</script></body>" % ACTS[q["act"][0]]
                return self._send(200, raw=page.replace("</body>", act).encode(), ctype="text/html; charset=utf-8")
            return super().do_GET()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, kit, "http://127.0.0.1:%d" % httpd.server_address[1]


def seed(kit: Toolkit) -> tuple[str, dict[str, str]]:
    """A workspace with the evaluation's fictional notices, entered through the API; returns its token and the ids."""
    import entered
    token = kit.anonymous()["token"]
    call = lambda path, body, purpose: kit.call(token, "POST", path, body, purpose=purpose)  # noqa: E731
    label = {"brand": "Pebblecart", "model": "PB-310", "lot": "2309"}
    item = call("/recalls/items", {"category": "child_product", "identifiers": label, "nickname": "Stroller", "alerts": ["new_notice"]},
                "save_recall_item")["item_id"]
    entered.enter_all(kit, token)
    call("/recalls/notices", {"form": {"category": "child_product", "number": "FICT-FORM-001", "title": "Nimbletoy blocks", "brand": "Nimbletoy",
                                       "models": "NT-9", "affected": "", "link": "https://www.cpsc.gov/Recalls"}}, "add_recall_notices")
    check = lambda category, ids, **kw: call("/recalls/check", {"category": category, "identifiers": ids, **kw}, "check_recalls")["result_id"]  # noqa: E731
    frm = kit.import_handoff(token, __import__("counter.core.handoff_file", fromlist=["build"]).build(
        "returnby", "recallcheck", {"item_title": "Stroller", "brand": "Pebblecart", "model": "PB-310", "product_name": "stroller"}, "Stroller"))
    return token, {"item": item, "handoff": frm["handoff_id"],
                   "matches": check("child_product", label, label_text="Pebblecart\nModel PB-310\nLot 2309"),
                   "possible": check("child_product", {"brand": "Pebblecart", "model": "PB-310"}),
                   "vehicle": check("vehicle", {"make": "Fictora", "model": "Vela", "model_year": "2024"}),
                   "food": check("food", {"brand": "Hollow Creek", "product_name": "Oat Bites", "lot": "26021", "best_by": "06/30/2027"}),
                   "no_match": check("child_product", {"brand": "Nobrand", "model": "ZZ-9"})}


def check_page(binary: str, profile: Path, url: str, out: Path, window_h: int, started: float, page: tuple[Any, ...]) -> dict[str, Any]:
    """One page measured and pictured at desktop and phone width: its entry for the report, with every problem found."""
    name, path, need, filled, *focus = page
    m = measure(binary, profile, url, window_h)
    shot = shoot(binary, profile, url, str(out / (name + ".png")), window_h, started)
    problems = judge(name, m, shot, need, filled)
    entry = {"page": name, "address": path, "png": name + ".png", "problems": problems, "measure": m, "screenshot": shot}
    if focus:
        rshot, rproblems = shoot_result(binary, profile, url, focus[0], str(out / (name + "-result.png")), window_h, m, started)
        problems += rproblems
        entry.update(result_png=name + "-result.png", result_screenshot=rshot)
    entry["phone"], pproblems = phone_check(binary, profile, url, str(out / (name + "-phone.png")), started)
    problems += pproblems
    m.pop("ids", None)
    return entry


def finish(report: dict[str, Any], out: Path, failed: int, started: float) -> int:
    """Write the report of a run that reached its end, say how it went, and give the exit code."""
    report["ok"] = failed == 0
    report["seconds"] = round(time.time() - started, 1)
    (out / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    print("%d pages checked, %d failed" % (len(report["pages"]), failed), flush=True)
    return 0 if failed == 0 else 1


def arguments(argv: Optional[list[str]]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--chrome")
    ap.add_argument("--out", default=str(REPO / ".mac-run" / "screens"))
    ap.add_argument("--only", nargs="*", help="page names to check (default: all)")
    return ap.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    a = arguments(argv)
    binary = find_chrome(a.chrome)
    out = Path(a.out)
    if out.exists() and not a.only:
        shutil.rmtree(out)   # no picture or report from an earlier run can count
    out.mkdir(parents=True, exist_ok=True)
    report = {"made_by": "scripts/screens.py", "size": [W, H], "pages": [], "ok": False}
    if not binary:
        print("STOPPED: no Chrome found (set CHROME or --chrome)")
        (out / "report.json").write_text(json.dumps(dict(report, stopped="no Chrome"), indent=1) + "\n")
        return 2
    started = time.time()
    home = Path(tempfile.mkdtemp(prefix="dk-screens-"))
    profile = home / "chrome-profile"
    httpd = None
    failed = 0
    try:
        v = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=30)
        report["chrome"] = (v.stdout or v.stderr).strip()
        httpd, kit, base = start_server(home / "data")
        window_h = find_window(binary, profile, base + "/")
        report["window_height_for_900"] = window_h
        print("window %d x %d gives the page %d x %d" % (W, window_h, W, H), flush=True)
        ids = None
        for name, path, need, filled, *focus in EMPTY_PAGES + FILLED_PAGES:
            if (name, path) == FILLED_PAGES[0][:2]:
                token, ids = seed(kit)
                measure(binary, profile, base + "/seed?token=" + token, window_h)
            if a.only and name not in a.only:
                continue
            url = base + (path.format(**ids) if ids else path)
            entry = check_page(binary, profile, url, out, window_h, started, (name, path, need, filled, *focus))
            problems = entry["problems"]
            failed += bool(problems)
            report["pages"].append(entry)
            print(("PASS page %s" % name) if not problems else ("FAIL page %s: %s" % (name, "; ".join(problems))), flush=True)
    except Stopped as e:
        print("STOPPED: %s" % e, flush=True)
        report["stopped"] = str(e)
        (out / "report.json").write_text(json.dumps(report, indent=1) + "\n")
        return 2
    finally:
        if httpd:
            httpd.shutdown()
            httpd.server_close()
        shutil.rmtree(home, ignore_errors=True)
    return finish(report, out, failed, started)


if __name__ == "__main__":
    sys.exit(main())
