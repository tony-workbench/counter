"""Real-browser check of every page, 1440 and 390 px wide, in headless Chrome with a fresh temporary profile.

It runs the tool's own server inside this process, on a free 127.0.0.1 port with an empty data folder, and puts the
made-up store of tests/fixture_store.py into a test workspace. Each entry of PAGES is opened in a frame of the
wanted width; its steps fill in forms and press buttons the way a buyer does, and stop with an error when an expected part
does not appear. Then site/assets/app.js (?measure=1) reports what the browser shows, and the whole page is
kept as <name>-<width>.png.

A page fails when: a step fails; a request fails or a script breaks; an error box, a leftover "Loading", "undefined",
"NaN" or a CJK character is shown; anything is wider than the window, cut off or drawn over other text; text is under
12 px; a part that must be on the page is missing; or the picture is blank.

Writes <out>/report.json; prints PASS or FAIL per page; exits 1 if a page fails and 2 if the browser cannot run.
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote, urlparse

REPO = Path(__file__).resolve().parent.parent
MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
WIDTHS, H = (1440, 390), 900
BUDGET_MS = 12000
sys.path[:0] = [str(REPO), str(REPO / "tests")]

import fixture_store as fx   # noqa: E402  made-up store, for this check only
from counter import server   # noqa: E402
from counter.core.kit import Toolkit   # noqa: E402

# What the steps may use: type(id, text), press(button text, inside), see(text), part(selector).
HELPERS = """
const wait = async (f, what) => { for (let i = 0; i < 400; i++) { const v = f(); if (v) return v; await new Promise((r) => setTimeout(r, 20)); } throw new Error("not found: " + what); };
const drawn = (e) => e && e.getClientRects().length > 0;
const part = (s) => wait(() => [...document.querySelectorAll(s)].find(drawn), s);
const see = (t) => wait(() => document.querySelector("main").innerText.includes(t), t);
const type = async (id, v) => { const e = await part("#" + id); e.value = v; e.dispatchEvent(new Event("input", { bubbles: true })); e.dispatchEvent(new Event("change", { bubbles: true })); };
const press = async (t, inside) => (await wait(() => [...document.querySelectorAll((inside || "main") + " button")].find((b) => drawn(b) && !b.disabled && b.textContent.trim() === t), "button " + t)).click();
"""
FILL = "await type('name', S.name); await type('url', S.url); await type('text', S.text);"
REVIEW = FILL + "await press('Next: check the values'); await see('for you to read');"
EDITOR = "await press('Enter the value', '#review');"
EXCEPTION = ("await type('ed-category_exceptions-0-category', 'opened items'); await type('ed-category_exceptions-0-days', '10');"
             "await type('ed-category_exceptions-0-opened', 'opened');")
SHOWN = "await see('30 days'); await part('#hist-body .ver');"

# name, address, workspace (new: empty, book: holds the test store, linked: the book and a saved answer), steps, parts that must be shown
PAGES = [
    ("home-empty", "/policybook/", "new", "await part('#add-form');", ["name", "text", "import-file"]),
    ("check-values", "/policybook/", "new", REVIEW, ["review"]),
    ("enter-a-value", "/policybook/", "new", REVIEW + EDITOR + EXCEPTION, ["review"]),
    ("save", "/policybook/", "new", REVIEW + EDITOR + EXCEPTION + "await press('Use this'); await see('entered by you'); await press('Save to your book');" + SHOWN, ["result", "stores"]),
    ("book", "/policybook/", "book", "await part('#stores button');", ["lookup-form", "stores"]),
    ("lookup", "/policybook/?merchant=corner-goods-test-store", "book", "await part('#hist-body .ver');", ["result", "history"]),
    ("what-changed", "/policybook/?merchant=corner-goods-test-store", "book", "await press('What changed'); await see('15 days');", ["diff-body"]),
    ("not-in-book", "/policybook/", "book", "await type('merchant', 'A store nobody added'); await press('Look up'); await see('is not in your book yet');"
     "if (document.getElementById('name').value !== 'A store nobody added') throw new Error('the name is not filled in');", ["add-form", "add-note"]),
    ("edit", "/policybook/?merchant=corner-goods-test-store", "book", "await press('Edit'); await press('Correct it', '#review'); await part('#ed-return_window');", ["review"]),
    ("seller-note", "/policybook/?merchant=corner-goods-test-store", "book", "await part('#hist-body .ver'); await type('seller', 'third_party'); await press('Look up');"
     "await type('note_text', S.note); await press('Read the note'); await see('14 days');", ["note-box"]),
    ("delete-store", "/policybook/?merchant=corner-goods-test-store", "gone", "await press('Delete this store'); await part('#add-form');"
     "if (document.getElementById('stores').children.length) throw new Error('the store is still listed');", ["add-form"]),
    ("import", "/policybook/", "new", "const d = new DataTransfer(); d.items.add(new File([JSON.stringify({ records: [S] })], 'book.json')); const f = await part('#import-file');"
     "f.files = d.files; f.dispatchEvent(new Event('change')); await see('1 added');", ["stores", "import-out"]),
    ("dossier", "/dossier/", "linked", "", ["pending", "list"]),
]


class Stopped(Exception):
    pass


def find_chrome(arg: Optional[str]) -> Optional[str]:
    for c in (arg, os.environ.get("CHROME"), MAC_CHROME, shutil.which("google-chrome"), shutil.which("chromium")):
        if c and Path(c).exists():
            return c
    return None


def workspace(kit: Toolkit, kind: str) -> str:
    """Token of a new workspace prepared for one page."""
    tok = kit.anonymous()["token"]
    if kind == "new":
        return tok
    for e in (fx.ENTRY, fx.NEWER, {**fx.ENTRY, "name": fx.OTHER}) if kind != "gone" else (fx.ENTRY,):
        kit.call(tok, "POST", "/policies/save", e, purpose="save_policy")
    if kind == "linked":
        kit.call(tok, "GET", "/policies", {"merchant": fx.NAME}, purpose="look_up_policy")
    return tok


def steps_script(steps: str) -> str:
    store = {**fx.ENTRY, "note": fx.SELLER_NOTE}
    return ("<script>(async () => { const S = %s; %s window.confirm = () => true; document.dispatchEvent(new Event('keydown'));"
            "let said = 'done'; try { %s } catch (e) { said = String(e.message || e); }"
            "const i = document.createElement('i'); i.hidden = true; i.id = 'steps-done'; i.textContent = said; document.body.append(i); })();</script>"
            % (json.dumps(store).replace("</", "<\\/"), HELPERS, steps))


# the framed page is measured once its steps are over; the frame's report is copied out for --dump-dom
FRAME = """<!doctype html><style>html,body{margin:0;background:#f7f6f2}iframe{border:0;display:block}</style><iframe src="%s" width="%d" height="%d"></iframe>
<script>const t = setInterval(() => { const d = document.querySelector("iframe").contentDocument, m = d && d.getElementById("dk-measure"), s = d && d.getElementById("steps-done");
if (!m || !s) return; clearInterval(t); const p = document.createElement("pre"); p.id = "dk-out"; p.hidden = true; p.textContent = JSON.stringify({ steps: s.textContent, measure: JSON.parse(m.textContent) }); document.body.append(p); }, 50);</script>"""


def make_handler(kit: Toolkit, platform: server.Platform) -> type[BaseHTTPRequestHandler]:
    """The tool's own handler; a page asked for with ?check=NAME also gets a prepared workspace and its steps."""
    class Handler(server.make_handler(kit, platform)):
        def do_GET(self) -> None:
            u = urlparse(self.path)
            if u.path == "/check-frame":
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                return self._send(200, raw=(FRAME % (html.escape(q["u"]), int(q["w"]), int(q["h"]))).encode(), ctype="text/html")
            return super().do_GET()

        def _send(self, code: int, obj: Any = None, raw: Optional[bytes] = None, ctype: str = "application/json") -> None:
            name = parse_qs(urlparse(self.path).query).get("check")
            if raw and name and ctype.startswith("text/html"):
                kind, steps = next((p[2], p[3]) for p in PAGES if p[0] == name[0])
                store = {"dk.token": workspace(kit, kind)}
                first = "<script>localStorage.clear(); Object.assign(localStorage, %s);</script>" % json.dumps(store)
                raw = raw.replace(b"<head>", b"<head>" + first.encode(), 1).replace(b"</body>", steps_script(steps).encode() + b"</body>", 1)
            super()._send(code, obj, raw, ctype)
    return Handler


def chrome(binary: str, profile: Path, args: list[str], width: int, height: int) -> subprocess.CompletedProcess[str]:
    cmd = [binary, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", "--no-default-browser-check",
           "--disable-extensions", "--user-data-dir=%s" % profile, "--window-size=%d,%d" % (width, height),
           "--force-device-scale-factor=1", "--enable-logging=stderr", "--v=0", "--virtual-time-budget=%d" % BUDGET_MS] + args
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        raise Stopped("the browser did not finish within 90 s") from None


def framed(base: str, name: str, address: str, width: int, height: int) -> str:
    inner = address + ("&" if "?" in address else "?") + "check=%s&measure=1" % name
    return "%s/check-frame?u=%s&w=%d&h=%d" % (base, quote(inner, safe=""), width, height)


def measure(binary: str, profile: Path, url: str, width: int) -> dict[str, Any]:
    r = chrome(binary, profile, ["--dump-dom", url], width, H + 100)
    m = re.search(r'<pre id="dk-out"[^>]*>(.*?)</pre>', r.stdout or "", re.S)
    if r.returncode != 0 or not m:
        raise Stopped("could not read what the browser drew for %s (exit %s): %s" % (url, r.returncode, (r.stderr or "").strip()[-300:]))
    got = json.loads(html.unescape(m.group(1)))
    out = {**got["measure"], "steps": got["steps"]}
    out["browser_errors"] = sorted({ln.strip()[:200] for ln in (r.stderr or "").splitlines() if "Uncaught" in ln})
    return out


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


def shoot(binary: str, profile: Path, url: str, png: str, width: int, height: int) -> dict[str, Any]:
    r = chrome(binary, profile, ["--screenshot=%s" % png, url], width, height + 100)   # the window is a little shorter than asked
    if r.returncode != 0 or not Path(png).is_file():
        raise Stopped("screenshot failed for %s (exit %s): %s" % (url, r.returncode, (r.stderr or "").strip()[-300:]))
    w, h, rows = png_read(png)
    colours = {row[x:x + 3] for row in rows[::7] for x in range(0, len(row) - 2, 33)}
    return {"png_size": [w, h], "distinct_colours_sampled": len(colours)}


LAYOUT_RULES = (("wider_than_window", "wider than the window"), ("cut_text", "cut-off text"),
                ("overlap", "text drawn over other text or a box"), ("input_cut", "value does not fit its box"),
                ("squeezed", "text squeezed to a word or two per line"), ("split_tokens", "date or code split across lines"),
                ("outside_panel", "sticks out of its panel"), ("scrolled_on_load", "page scrolled by itself while loading"))


def layout_problems(m: dict[str, Any]) -> list[str]:
    """Layout findings from the page's own self-check (?measure=1); each needs a browser that lays out the page."""
    return ["%s: %s" % (label, "; ".join(map(str, m[k][:4]))) for k, label in LAYOUT_RULES if m.get(k)]


def judge(m: dict[str, Any], shot: dict[str, Any], need: list[str], width: int) -> list[str]:
    problems = []
    if m.get("steps") != "done":
        problems.append("steps stopped: %s" % m.get("steps"))
    if (m.get("viewport") or [0])[0] != width:
        problems.append("page got %s px of width, not %d" % ((m.get("viewport") or ["no"])[0], width))
    if not m.get("settled"):
        problems.append("requests did not settle")
    if m.get("failed_requests"):
        problems.append("failed requests: " + ", ".join("%s %s" % (f["path"], f["status"]) for f in m["failed_requests"][:5]))
    for k, label in (("js_errors", "script error"), ("browser_errors", "browser reported"), ("alerts", "error box shown"),
                     ("leftover_loading", "still loading"), ("bad_text", "broken text"), ("broken_images", "broken picture")):
        if m.get(k):
            problems.append("%s: %s" % (label, "; ".join(map(str, m[k][:4]))))
    problems += layout_problems(m)
    if m.get("cjk"):
        problems.append("CJK characters shown")
    if (m.get("doc_width") or 0) > width:
        problems.append("page is %s px wide" % m["doc_width"])
    if 0 < (m.get("min_text_px") or 0) < 12:
        problems.append("text at %s px" % m["min_text_px"])
    if (m.get("text_chars") or 0) < 100:
        problems.append("only %s characters of text shown" % m.get("text_chars"))
    for i in need:
        if m.get("ids", {}).get(i, -1) < 0:
            problems.append("#%s not shown" % i)
    if (shot.get("png_size") or [0])[0] != width:
        problems.append("picture is %s, not %d wide" % (shot.get("png_size"), width))
    if shot.get("distinct_colours_sampled", 0) < 4:
        problems.append("picture is blank (%d colours)" % shot.get("distinct_colours_sampled", 0))
    return problems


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
    report = {"made_by": "scripts/screens.py", "widths": list(WIDTHS), "pages": [], "ok": False}
    if not binary:
        print("STOPPED: no Chrome found (set CHROME or --chrome)")
        (out / "report.json").write_text(json.dumps(dict(report, stopped="no Chrome"), indent=1) + "\n")
        return 2
    home = Path(tempfile.mkdtemp(prefix="dk-screens-"))
    kit, platform = server.build(home / "data")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(kit, platform))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    failed, started = 0, time.time()
    try:
        for name, address, _, _, need in PAGES:
            if a.only and name not in a.only:
                continue
            for width in WIDTHS:
                png = "%s-%d.png" % (name, width)
                m = measure(binary, home / "profile", framed(base, name, address, width, H), width)
                tall = min(max(H, int(m.get("doc_height") or H)), 12000)
                shot = shoot(binary, home / "profile", framed(base, name, address, width, tall), str(out / png), width, tall)
                problems = judge(m, shot, need, width)
                failed += bool(problems)
                m.pop("ids", None)
                report["pages"].append({"page": name, "width": width, "png": png, "problems": problems, "measure": m, "screenshot": shot})
                print(("PASS page %s %d" % (name, width)) if not problems else ("FAIL page %s %d: %s" % (name, width, "; ".join(problems))), flush=True)
    except Stopped as e:
        print("STOPPED: %s" % e, flush=True)
        report["stopped"] = str(e)
        return 2
    finally:
        httpd.shutdown()
        httpd.server_close()
        kit.db.close()
        shutil.rmtree(home, ignore_errors=True)
        report["ok"] = bool(report["pages"]) and not failed and "stopped" not in report
        report["seconds"] = round(time.time() - started, 1)
        (out / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    print("%d pages checked, %d failed" % (len(report["pages"]), failed), flush=True)
    return 1 if failed or not report["pages"] else 0


if __name__ == "__main__":
    sys.exit(main())
