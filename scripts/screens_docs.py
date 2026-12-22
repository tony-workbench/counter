"""The pictures kept in the repository: docs/screens (every main state of the pages, with a manifest) and docs/img (the
five of the README).

    python3 scripts/screens_docs.py                   shoot docs/screens and write docs/screens/manifest.json
    python3 scripts/screens_docs.py --readme          also shoot the five README pictures into docs/img
    python3 scripts/screens_docs.py --only haggle     only the states whose name holds this word (the manifest is not written)

Needs Playwright (pip install playwright; playwright install chromium). Not part of ./verify.sh.
The other scripts/screens*.py ask Chrome for one page at a time and cannot press a button; these states need pressing
(an approval half-way through a purchase, an open "Delete ...?" question), so this one drives a headless Chromium.

It serves the site on a free 127.0.0.1 port with fresh data in a temporary folder, and opens every state in its own
temporary browser context: a new workspace each time, never a visible window. Each state is shot at 1280 x 800 and at
390 x 844; a few are shot in the dark colours too. A picture is what the window shows once the state is reached, with
the part the state is about scrolled into view.

The manifest lists, for each picture: the page, the state, the window, the colour scheme, how many errors the browser
console held (must be 0), whether anything was wider than the window (must be false) and the file. A state that makes
the server refuse a request on purpose also says how many requests were refused; the browser's own line about such a
request is not counted as an error. The manifest holds no date, no folder of this computer and no machine name, so
two runs of the same build write the same manifest. Exits 1 when a picture has an error or is wider than its window.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from playwright.sync_api import Browser, BrowserContext, Page, Route, sync_playwright

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from counter import __version__   # noqa: E402

SIZES = {"desktop": (1280, 800), "phone": (390, 844)}
TOOLS = ("haggle", "fineprint", "policybook", "returnby", "recallcheck")
REFUSED_LINE = "Failed to load resource"      # the browser's own console line for a request the server refused


def settle(page: Page, ms: int = 200) -> None:
    page.wait_for_timeout(ms)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:  # noqa: BLE001 - a page that keeps asking is still shot; its errors are counted
        pass
    page.wait_for_timeout(150)


def show(page: Page, selector: str, where: str = "start") -> None:
    """Scroll the part the state is about into view, clear of the bar that stays at the top."""
    page.evaluate("""([sel, where]) => {
        if (document.activeElement && document.activeElement !== document.body && !document.querySelector('dialog[open]')) document.activeElement.blur();
        const e = document.querySelector(sel);
        e.scrollIntoView({ block: where, behavior: 'instant' });
        let under = 12;                              // the bars that stay at the top of the window: the menu, and what is next on the live page
        for (const bar of document.querySelectorAll('header.top, .nextbar')) {
            const r = bar.getBoundingClientRect();
            if (['sticky', 'fixed'].includes(getComputedStyle(bar).position) && r.top < 8) under = Math.max(under, r.bottom + 12);
        }
        if (where === 'start' && e.getBoundingClientRect().top < under) window.scrollBy(0, e.getBoundingClientRect().top - under);
    }""", [selector, where])
    page.wait_for_timeout(200)


def top(page: Page) -> None:
    page.evaluate("""() => { if (document.activeElement) document.activeElement.blur(); window.scrollTo(0, 0);
        for (const e of document.querySelectorAll('main *')) if (e.scrollHeight > e.clientHeight + 4 && getComputedStyle(e).overflowY !== 'visible') e.scrollTop = 0; }""")
    page.wait_for_timeout(200)


# ---------------------------------------------------------------------- the states
def home_finished(page: Page, root: str) -> None:
    page.goto(root)
    page.locator("#outcome").get_by_text("Bought for").wait_for()
    settle(page, 600)
    top(page)


def to_approval(page: Page, root: str) -> None:
    """The live page, pressed through until only the buyer can say yes to the total."""
    page.goto(root + "live/")
    page.wait_for_selector("#next-go:visible")
    settle(page)
    for _ in range(30):
        page.click("#next-go")
        page.wait_for_timeout(150)
        target = page.evaluate("document.activeElement && document.activeElement.id")
        if target == "buyer-decide":
            return
        page.click("#" + target)
        page.wait_for_function("(id) => { const b = document.getElementById(id); return !b || b.getAttribute('aria-busy') !== 'true'; }", arg=target)
        settle(page, 300)
    raise RuntimeError("the live page never asked the buyer to approve")


def live_approval(page: Page, root: str) -> None:
    to_approval(page, root)
    if page.viewport_size["width"] < 700:
        show(page, "#side-buyer")
    else:
        top(page)


def live_refused(page: Page, root: str) -> None:
    """The buyer joins with a code that is not the shop's: the step is refused beside its button."""
    page.goto(root + "live/")
    page.wait_for_selector("#setup-go")
    settle(page)
    page.click("#setup-go")
    page.wait_for_selector("#code")
    settle(page)
    page.fill("input[name=code]", "ct-not-this-shop")
    page.click("#join-go")
    page.locator("#side-buyer .notice.bad").get_by_text("Try again").wait_for()
    show(page, "#side-buyer")


def example(tool: str, wait: str) -> Callable[[Page, str], None]:
    def state(page: Page, root: str) -> None:
        page.goto(root + tool + "/")
        settle(page)
        page.click("#example")
        if tool == "policybook":              # the example is read; the buyer enters the return window, saves, and the answer is the result
            page.locator("#review article[aria-label='Return window'] button").click()
            page.fill("#ed-return_window-0-days", "30")
            page.select_option("#ed-return_window-0-start_event", "delivery")
            page.locator("#review form.editor button[type=submit]").click()
            page.locator("#review article[aria-label='Return window']").get_by_text("entered by you").wait_for()
            page.get_by_role("button", name="Save to your book").click()
        page.wait_for_selector(wait)
        settle(page, 500)
        show(page, wait)
    return state


def plain(path: str, wait: str) -> Callable[[Page, str], None]:
    def state(page: Page, root: str) -> None:
        page.goto(root + path)
        page.wait_for_selector(wait)
        settle(page, 600)
        top(page)
    return state


def empty_field(page: Page, root: str) -> None:
    """Fine Print asked to read with nothing pasted: the message is beside the box, the page asks nothing of the server."""
    page.goto(root + "fineprint/")
    settle(page)
    page.click("#go")
    page.locator("#paste .notice.bad").wait_for()
    page.evaluate("document.activeElement.blur()")
    show(page, "#contract-card")


def server_error(page: Page, root: str) -> None:
    """The check of a quote fails on the server: the reason and "Try again" are beside the button."""
    def fail(route: Route) -> None:
        if route.request.method == "POST" and "/session" not in route.request.url:
            route.fulfill(status=500, content_type="application/json",
                          body=json.dumps({"error": "internal", "message": "unexpected error; your draft is kept in this browser"}))
        else:
            route.continue_()
    page.goto(root + "haggle/")
    settle(page)
    page.route("**/api/**", fail)
    page.click("#example")
    page.locator(".notice.bad.retry").get_by_text("Try again").wait_for()
    show(page, "#quote-card")


def delete_dialog(page: Page, root: str) -> None:
    example("haggle", "#result")(page, root)
    page.get_by_role("button", name="Delete this quote").click()
    page.wait_for_selector("dialog.ask[open]")
    page.wait_for_timeout(200)


# name, page, what it does, the colour schemes it is shot in, and how many requests it makes the server refuse
STATES: list[tuple[str, str, Callable[[Page, str], None], tuple[str, ...], int]] = [
    ("home-finished", "/", home_finished, ("light", "dark"), 0),
    ("live-approval", "/live/", live_approval, ("light", "dark"), 0),
    ("haggle-example-result", "/haggle/", example("haggle", "#result"), ("light",), 0),
    ("fineprint-example-result", "/fineprint/", example("fineprint", "#result"), ("light",), 0),
    ("policybook-example-result", "/policybook/", example("policybook", "#result .result"), ("light",), 0),
    ("returnby-example-result", "/returnby/", example("returnby", "#out > *"), ("light",), 0),
    ("recallcheck-example-result", "/recallcheck/", example("recallcheck", "#result .panel"), ("light",), 0),
    ("measured", "/measured/", plain("measured/", "#sets section.set"), ("light",), 0),
    ("under-the-hood", "/under-the-hood/", plain("under-the-hood/", "#count"), ("light",), 0),
    ("error-empty-required-field", "/fineprint/", empty_field, ("light",), 0),
    ("error-server-try-again", "/haggle/", server_error, ("light",), 1),
    ("delete-confirmation", "/haggle/", delete_dialog, ("light",), 0),
    ("empty-list", "/dossier/", plain("dossier/", "#list"), ("light",), 0),
    ("live-step-refused", "/live/", live_refused, ("light",), 1),
]


class Seen:
    """What one page did while a state was reached."""

    def __init__(self, page: Page, root: str) -> None:
        self.errors: list[str] = []
        self.refused = 0
        self.outside: list[str] = []
        self.dialogs: list[str] = []
        page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("response", lambda r: self.count(r.status))
        page.on("request", lambda r: self.outside.append(r.url) if not r.url.startswith((root, "data:", "blob:")) else None)
        page.on("dialog", lambda d: (self.dialogs.append(d.message), d.dismiss()))

    def count(self, status: int) -> None:
        if status >= 400:
            self.refused += 1

    def console_errors(self, expected_refusals: int) -> list[str]:
        """The console's errors, without the browser's own line for each request the state has refused on purpose."""
        left, allowed = [], expected_refusals
        for e in self.errors:
            if allowed and REFUSED_LINE in e:
                allowed -= 1
            else:
                left.append(e)
        return left


def context(browser: Browser, size: str, scheme: str, scale: float = 1, state: Any = None) -> BrowserContext:
    w, h = SIZES[size]
    return browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=scale, is_mobile=size == "phone", has_touch=size == "phone",
                               color_scheme=scheme, reduced_motion="reduce", storage_state=state)


def _shoot_one(browser: Browser, root: str, target: Path, size: str, scheme: str, reach: Any, refusals: int) -> tuple[Seen, Optional[str], list[str], bool]:
    """Reach one state and shoot it. Every state opens a new workspace and the server lets 30 through in a minute: wait once, then shoot again."""
    w, h = SIZES[size]
    for attempt in (1, 2):
        ctx = context(browser, size, scheme)
        page = ctx.new_page()
        seen = Seen(page, root)
        failed, errors, wide = None, [], False
        try:
            reach(page, root)
            page.mouse.move(w - 2, h - 2)
            wide = bool(page.evaluate("document.documentElement.scrollWidth > window.innerWidth"))
            page.screenshot(path=str(target))
            errors = seen.console_errors(refusals)
        except Exception as e:  # noqa: BLE001 - one state that cannot be reached is reported; the rest are still shot
            failed = str(e).splitlines()[0]
        ctx.close()
        if attempt == 1 and (failed or seen.refused != refusals):
            time.sleep(61)
            continue
        break
    return seen, failed, errors, wide


def shoot_states(browser: Browser, root: str, out: Path, only: Optional[str]) -> tuple[list[dict[str, Any]], list[str]]:
    shots, problems = [], []
    for name, path, reach, schemes, refusals in STATES:
        if only and only not in name:
            continue
        for scheme in schemes:
            for size, (w, h) in SIZES.items():
                file = "%s-%s%s.png" % (name, size, "" if scheme == "light" else "-" + scheme)
                seen, failed, errors, wide = _shoot_one(browser, root, out / file, size, scheme, reach, refusals)
                if failed:
                    problems.append("%s: not reached: %s" % (file, failed))
                    continue
                shot: dict[str, Any] = {"file": file, "page": path, "state": name, "viewport": {"name": size, "width": w, "height": h},
                                        "color_scheme": scheme, "console_errors": len(errors), "horizontal_overflow": bool(wide)}
                if refusals:
                    shot["requests_refused_on_purpose"] = refusals
                shots.append(shot)
                for e in errors:
                    problems.append("%s: console error: %s" % (file, e[:200]))
                if wide:
                    problems.append("%s: wider than the window" % file)
                if seen.refused != refusals:
                    problems.append("%s: %d requests were refused, %d expected" % (file, seen.refused, refusals))
                for u in seen.outside:
                    problems.append("%s: a request left this computer: %s" % (file, u[:120]))
                for d in seen.dialogs:
                    problems.append("%s: the browser's own box opened: %s" % (file, d[:120]))
                print(("ok   " if not errors and not wide else "FAIL ") + file, flush=True)
    return shots, problems


def shoot_readme(browser: Browser, root: str, out: Path) -> list[str]:
    """The five README pictures: 1280 x 800, light. The live one is the buyer's side and the deal, drawn larger."""
    problems: list[str] = []
    ctx = context(browser, "desktop", "light")
    page = ctx.new_page()
    seen = Seen(page, root)
    home_finished(page, root)
    page.screenshot(path=str(out / "home.png"))
    plain("measured/", "#sets section.set")(page, root)
    page.screenshot(path=str(out / "measured.png"))
    # a Haggle result with the chip under it open, and the chip's own lines in the picture
    page.goto(root + "haggle/")
    settle(page)
    page.click("#example")
    page.wait_for_selector("#result")
    settle(page, 500)
    page.evaluate("(() => { const d = document.querySelector('details.route'); d.open = true; d.scrollIntoView({ block: 'end' }); window.scrollBy(0, 40); })()")
    settle(page)
    page.screenshot(path=str(out / "chip.png"))
    print("chip:", " ".join(page.inner_text("details.route").split()))
    # live, up to the buyer's yes: the buyer's side and the deal, so the shop's code is not in the picture
    to_approval(page, root)
    big = context(browser, "desktop", "light", 1.6, ctx.storage_state())
    live = big.new_page()
    seen_live = Seen(live, root)
    live.goto(root + "live/")
    live.wait_for_selector("#buyer-decide")
    settle(live, 500)
    top(live)
    clip = live.evaluate("""() => { const b = document.querySelector('.stage .thread').getBoundingClientRect(), s = document.querySelector('.stage').getBoundingClientRect();
        return { x: s.left, y: s.top + scrollY, width: b.right - s.left, height: s.height, code: document.getElementById('code').getBoundingClientRect().left, right: b.right }; }""")
    if clip["code"] < clip["right"]:
        problems.append("live.png: the shop's code is inside the picture")
    live.screenshot(path=str(out / "live.png"), clip={k: clip[k] for k in ("x", "y", "width", "height")}, full_page=True)
    print("live:", live.inner_text("#next-text"), "|", live.inner_text("#buyer-decide"))
    big.close()
    plain("under-the-hood/?ws=buyer", "#count")(page, root)
    page.screenshot(path=str(out / "under-the-hood.png"))
    print("under the hood:", " ".join(page.inner_text("#count").split()))
    for s in (seen, seen_live):
        problems += ["README pictures: console error: " + e[:200] for e in s.errors] + ["README pictures: a request left this computer: " + u[:120] for u in s.outside]
    ctx.close()
    return problems


def serve() -> tuple[subprocess.Popen, str]:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    home = tempfile.mkdtemp(prefix="counter-screens-")
    server = subprocess.Popen([sys.executable, "-m", "counter", "serve", "--port", str(port)], cwd=REPO,
                              env={**os.environ, "COUNTER_HOME": home, "PYTHONDONTWRITEBYTECODE": "1"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    root = "http://127.0.0.1:%d/" % port
    for _ in range(100):
        try:
            urllib.request.urlopen(root, timeout=1).read()
            return server, root
        except Exception:  # noqa: BLE001 - not up yet
            time.sleep(0.1)
    server.terminate()
    raise SystemExit("the server did not start")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=REPO / "docs" / "screens")
    ap.add_argument("--readme", action="store_true", help="also shoot the five README pictures into docs/img")
    ap.add_argument("--only", help="only the states whose name holds this word; the manifest is left as it is")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    server, root = serve()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            early: list[str] = []
            if args.readme:                   # first, while the server has let no workspace through yet (30 a minute)
                try:
                    early = shoot_readme(browser, root, REPO / "docs" / "img")
                except Exception as e:  # noqa: BLE001 - reported; the states are still shot
                    early = ["README pictures: not made: " + str(e).splitlines()[0]]
            shots, problems = shoot_states(browser, root, args.out, args.only)
            problems = early + problems
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)
    if not args.only:
        wanted = sum(len(s[3]) for s in STATES) * len(SIZES)
        if len(shots) != wanted:
            problems.append("%d of %d pictures were made" % (len(shots), wanted))
        keep = {s["file"] for s in shots} | {"manifest.json"}
        for old in args.out.glob("*.png"):
            if old.name not in keep:
                old.unlink()
        manifest = {"build": __version__, "shots": len(shots), "console_errors": sum(s["console_errors"] for s in shots),
                    "horizontal_overflow": sum(1 for s in shots if s["horizontal_overflow"]), "pictures": shots}
        (args.out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    size = sum(f.stat().st_size for f in args.out.glob("*.png"))
    print("%d pictures, %.2f MB in %s" % (len(shots), size / 1e6, args.out.relative_to(REPO) if args.out.is_relative_to(REPO) else args.out.name))
    for line in dict.fromkeys(problems):
        print("PROBLEM " + line)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
