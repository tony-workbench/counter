"""Real-browser check of the shared pages and Haggle's at 1440 x 900 and at 390 px wide (run_on_mac.sh).

The other four tools' pages are checked the same way by scripts/screens_<tool>.py, each as in that tool's own
repository; run_on_mac.sh runs all five scripts.

Serves the site on a free 127.0.0.1 port with fresh data in a temporary folder, then asks headless Chrome, in its
own temporary profile, twice per page:
  1. --dump-dom of the page with ?measure=1: site/assets/app.js waits until the page's requests
     have settled and writes what the browser shows into <pre id="dk-measure">;
  2. --screenshot of the same address.
Each page must: give the page its size, settle, make no failed request and no script error,
show no error box and no leftover "Loading", show no "undefined", "NaN", "[object Object]" or
"Invalid Date", no CJK character, nothing wider than the window, no cut-off text, no broken
picture, no text under 12 px, its own key parts (and filled where it should have a result), and
give a PNG that is not one flat colour and was written by this run.
Text that is hidden on purpose for screen readers (.sr-only) is left out of the layout checks.
The empty pages open in a new workspace. The filled ones open in a workspace where this script entered
purchases and quotes through the API, as a person would (the made-up ones of tests/fixtures).
Result pages get a second picture, <name>-result.png: the page is opened in a window tall enough for
all of it, and the 1440 x 900 slice that starts just above the result is kept.
Chrome has no window narrower than 500 px, so the 390 px check loads the page in a 390 px frame and
keeps a picture of the whole page, <name>-390.png.

Headless Chrome can give the page fewer pixels than the window (a Mac has given the page 813 of 900),
so it first finds the window height at which the page gets 900 px. Writes <out>/report.json and a
PNG per page; prints PASS or FAIL per page; exits 1 if a page fails and 2 if the browser cannot run.
Usage: python3 scripts/screens.py [--chrome PATH] [--out DIR]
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

REPO = Path(__file__).resolve().parent.parent
MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
W, H = 1440, 900
BUDGET_MS = 6000

# name, address, workspace (empty or filled; {over}, {paused}, {typed} are results in the filled one), parts that must be
# on the page, parts that must hold at least this many characters, and (for results) the part of the second picture
PAGES = [
    ("start", "/tools/", "empty", ["capture", "paste", "route", "today"], {}),
    ("start-filled", "/tools/", "filled", ["capture", "today"], {"today": 30}),
    ("haggle", "/haggle/", "empty", ["need-card", "quote-card", "buys", "file-box"], {}),
    ("haggle-filled", "/haggle/", "filled", ["need-card", "quote-card"], {"buys": 200}),
    ("haggle-result", "/haggle/?result={over}", "filled", ["need-card", "result"], {"out": 600}, "out"),
    ("haggle-result-paused", "/haggle/?result={paused}", "filled", ["result"], {"out": 300}, "out"),
    ("haggle-result-typed", "/haggle/?result={typed}", "filled", ["result"], {"out": 300}, "out"),
    ("dossier", "/dossier/", "filled", ["pending", "list"], {}),
    ("returnby-linked", "/returnby/?handoff={link}", "filled", ["link-note", "fill"], {}),
    ("fineprint-linked", "/fineprint/?handoff={terms_link}", "filled", ["link-note", "paste"], {}),
    ("help", "/help.html", "empty", ["del", "support"], {}),
    ("status", "/status.html", "empty", [], {"out": 100}),
]
NARROW = (390, 844)
sys.path.insert(0, str(REPO))

from counter.core.kit import Toolkit   # noqa: E402


class Stopped(Exception):
    pass


def find_chrome(arg: Optional[str]) -> Optional[str]:
    for c in (arg, os.environ.get("CHROME"), MAC_CHROME, shutil.which("google-chrome"), shutil.which("chromium")):
        if c and Path(c).exists():
            return c
    return None


def chrome(binary: str, profile: Path, args: list[str], window_h: int, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    cmd = [binary, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", "--user-data-dir=%s" % profile, "--window-size=%d,%d" % (W, window_h),
           "--force-device-scale-factor=1", "--enable-logging=stderr", "--v=0"] + args
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Stopped("the browser did not finish within %d s" % timeout) from None


def with_measure(url: str) -> str:
    return url + ("&" if "?" in url else "?") + "measure=1"


def measure(binary: str, profile: Path, url: str, window_h: int) -> dict[str, Any]:
    r = chrome(binary, profile, ["--virtual-time-budget=%d" % BUDGET_MS, "--dump-dom", with_measure(url)], window_h)
    m = re.search(r'<pre id="dk-measure"[^>]*>(.*?)</pre>', r.stdout or "", re.S)
    if r.returncode != 0 or not m:
        raise Stopped("could not read what the browser drew for %s (exit %s): %s"
                      % (url, r.returncode, (r.stderr or "").strip()[-300:]))
    out = json.loads(html.unescape(m.group(1)))
    out["browser_errors"] = sorted({ln.strip()[:200] for ln in (r.stderr or "").splitlines() if "Uncaught" in ln})
    return out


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


LAYOUT_RULES = (("wider_than_window", "wider than the window"), ("cut_text", "cut-off text"),
                ("overlap", "text drawn over other text or a box"), ("input_cut", "value does not fit its box"),
                ("squeezed", "text squeezed to a word or two per line"), ("split_tokens", "date or code split across lines"),
                ("outside_panel", "sticks out of its panel"), ("scrolled_on_load", "page scrolled by itself while loading"))


def layout_problems(m: dict[str, Any]) -> list[str]:
    """Layout findings from the page's own self-check (?measure=1); each needs a browser that lays out the page."""
    return ["%s: %s" % (label, "; ".join(map(str, m[k][:4]))) for k, label in LAYOUT_RULES if m.get(k)]


def judge(name: str, m: dict[str, Any], shot: dict[str, Any], need: list[str], filled: dict[str, int], size: tuple[int, int] = (W, H)) -> list[str]:
    problems = []
    if m.get("viewport") != list(size):
        problems.append("page got %s, not %d x %d" % (m.get("viewport"), size[0], size[1]))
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
    if (m.get("doc_width") or 0) > size[0]:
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
    if size == (W, H) and shot.get("png_size") != [W, H]:
        problems.append("screenshot is %s, not %d x %d" % (shot.get("png_size"), W, H))
    if shot.get("distinct_colours_sampled", 0) < 4:
        problems.append("screenshot is blank (%d colours)" % shot.get("distinct_colours_sampled", 0))
    return problems


FRAME = """<!doctype html><title>frame</title><body style="margin:0"><iframe id="f" style="border:0;display:block;width:%dpx;height:%dpx"></iframe>
<script>
const f = document.getElementById("f");
f.src = new URLSearchParams(location.search).get("to");
const t = setInterval(() => { const m = f.contentDocument && f.contentDocument.getElementById("dk-measure");
  if (m) { clearInterval(t); document.body.append(m.cloneNode(true)); } }, 50);
</script>"""


def serve_pages(home: Path, workspaces: dict[str, str]) -> tuple[ThreadingHTTPServer, Toolkit, dict[str, Any], str]:
    """The real server plus two things only this check needs: every page starts in the workspace named by
    `current["who"]`, and /frame shows a page in a 390 px wide frame."""
    from counter import server as srv
    kit, platform = srv.build(home)
    current = {"who": "empty", "height": NARROW[1]}
    base_handler = srv.make_handler(kit, platform)

    class Handler(base_handler):
        def _send(self, code: int, obj: Any = None, raw: Optional[bytes] = None, ctype: str = "application/json") -> None:
            if raw is not None and ctype.startswith("text/html"):
                token = workspaces.get(current["who"], "")
                raw = raw.replace(b"</head>", ("<script>localStorage.clear();localStorage.setItem('dk.token', '%s')</script></head>" % token).encode(), 1)
            return super()._send(code, obj, raw, ctype)

        def do_GET(self) -> None:
            if self.path.startswith("/frame?"):
                return base_handler._send(self, 200, raw=(FRAME % (NARROW[0], current["height"])).encode(), ctype="text/html; charset=utf-8")
            return super().do_GET()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, kit, current, "http://127.0.0.1:%d" % httpd.server_address[1]


def fill_workspaces(kit: Toolkit, workspaces: dict[str, str]) -> dict[str, str]:
    """An empty workspace and one with purchases and quotes, entered through the same calls the page makes."""
    import copy
    from counter.sdk import Client
    sys.path.insert(0, str(REPO / "tests"))
    from fixtures import quotes as fx
    workspaces["empty"] = kit.anonymous()["token"]
    workspaces["filled"] = kit.anonymous()["token"]
    c = Client.__new__(Client)
    c.base_url, c.kit, c.token = None, kit, workspaces["filled"]
    over = c.evaluate_quote(fx.evaluate_payload(1))["result_id"]
    paused = c.evaluate_quote({"purchase_order": fx.PURCHASE_ORDER, "quote": fx.compare_quotes()[2]})["result_id"]
    q = copy.deepcopy(fx.quote_v1())
    q.pop("text")
    q.update(quote_id="Q-4001", thread_id="Q-4001",
             lines=[{"label": "Item price", "amount": "24.00"}, {"label": "Shipping", "amount": "3.00"}, {"label": "Sales tax", "amount": "0"},
                    {"label": "Other fees", "amount": "unknown"}])
    po = dict(fx.PURCHASE_ORDER, po_id="po-lamp", title="Desk lamp", budget="$40.00", must_haves=[])
    typed = c.evaluate_quote({"purchase_order": po, "quote": q})["result_id"]
    # an accepted link from the first quote to Return By and to Fine Print, as on "Your purchases and links"
    store = c.add_store("Brightwater Repairs", days=30, start_event="delivery")["saved"]
    link = c.propose_link(over, "returnby", {"merchant_id": store["merchant_id"], "order_date": "2026-11-20", "channel": "online"})
    c.decide_link(link["handoff_id"], True)
    terms_link = c.propose_link(over, "fineprint", {"seller_id": "seller-brightwater", "item_title": "Coffee grinder repair"})
    c.decide_link(terms_link["handoff_id"], True)
    return {"over": over, "paused": paused, "typed": typed, "link": link["handoff_id"], "terms_link": terms_link["handoff_id"]}


def narrow(binary: str, profile: Path, base: str, path: str, current: dict[str, Any], png: str, started: float) -> tuple[dict[str, Any], dict[str, Any]]:
    """Measure the page at 390 x 844, then keep a picture of the whole page at that width."""
    from urllib.parse import quote
    url = base + "/frame?to=" + quote(with_measure(path), safe="")
    current["height"] = NARROW[1]
    m = measure(binary, profile, url, 1000)
    current["height"] = tall = min(int(m.get("doc_height") or NARROW[1]), 12000)
    r = chrome(binary, profile, ["--virtual-time-budget=%d" % BUDGET_MS, "--screenshot=%s" % png, url], tall + 200)
    if r.returncode != 0 or not Path(png).is_file() or Path(png).stat().st_mtime < started:
        raise Stopped("screenshot failed for %s at 390 px" % path)
    w, h, rows = png_read(png)
    rows = [row[:NARROW[0] * 3] for row in rows[:tall]]
    png_write(png, NARROW[0], rows)
    return m, {"png_size": [NARROW[0], len(rows)], "distinct_colours_sampled": len({row[x:x + 3] for row in rows[::7] for x in range(0, len(row) - 2, 33)})}


def check_page(binary: str, profile: Path, base: str, out: Path, window_h: int, started: float, current: dict[str, Any],
               made: dict[str, str], page: tuple[Any, ...]) -> dict[str, Any]:
    """One page measured and pictured at both sizes: its entry for the report, with every problem found."""
    name, path, who, need, filled, *focus = page
    current["who"] = who
    path = path.format(**made)
    m = measure(binary, profile, base + path, window_h)
    shot = shoot(binary, profile, base + path, str(out / (name + ".png")), window_h, started)
    problems = judge(name, m, shot, need, filled)
    entry = {"page": name, "address": path, "png": name + ".png", "problems": problems, "measure": m, "screenshot": shot}
    if focus:
        rshot, rproblems = shoot_result(binary, profile, base + path, focus[0], str(out / (name + "-result.png")),
                                        window_h, m, started)
        problems += rproblems
        entry.update(result_png=name + "-result.png", result_screenshot=rshot)
    nm, nshot = narrow(binary, profile, base, path, current, str(out / (name + "-390.png")), started)
    problems += ["at 390 px: " + p for p in judge(name, nm, nshot, need, filled, NARROW)]
    nm.pop("ids", None)
    entry.update(png_390=name + "-390.png", measure_390=nm)
    m.pop("ids", None)
    return entry


def finish(report: dict[str, Any], out: Path, failed: int, started: float) -> int:
    """Write the report of a run that reached its end, say how it went, and give the exit code."""
    report["ok"] = failed == 0
    report["seconds"] = round(time.time() - started, 1)
    (out / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    print("%d pages checked, %d failed" % (len(report["pages"]), failed), flush=True)
    return 0 if failed == 0 else 1


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--chrome")
    ap.add_argument("--out", default=str(REPO / ".mac-run" / "screens"))
    ap.add_argument("--only", nargs="*", help="page names to check (default: all)")
    a = ap.parse_args(argv)
    binary = find_chrome(a.chrome)
    out = Path(a.out)
    if out.exists():
        shutil.rmtree(out)   # no picture or report from an earlier run can count
    out.mkdir(parents=True)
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
        workspaces = {}
        httpd, kit, current, base = serve_pages(home / "data", workspaces)
        made = fill_workspaces(kit, workspaces)
        window_h = find_window(binary, profile, base + "/")
        report["window_height_for_900"] = window_h
        print("window %d x %d gives the page %d x %d" % (W, window_h, W, H), flush=True)
        for page in PAGES:
            if a.only and page[0] not in a.only:
                continue
            entry = check_page(binary, profile, base, out, window_h, started, current, made, page)
            name, problems = entry["page"], entry["problems"]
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
            kit.db.close()
        shutil.rmtree(home, ignore_errors=True)
    return finish(report, out, failed, started)


if __name__ == "__main__":
    sys.exit(main())
