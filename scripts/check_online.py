"""Walk the online version in a headless browser, at a desktop and a phone size: the recorded purchase, a whole live
purchase by clicking, all five tools, under the hood, the measurements, delete everything, data kept over a reload
and between tabs, and nothing sent out.

    python3 scripts/check_online.py SITE_DIR [--pictures DIR]     a folder built by scripts/build_pages.py
    python3 scripts/check_online.py https://.../counter/

Needs Playwright (pip install playwright; playwright install chromium). Not part of ./verify.sh.
The browser is headless, with a temporary profile that is thrown away at the end.
"""
from __future__ import annotations

import argparse
import datetime
import functools
import http.server
import threading
import time
from pathlib import Path
from typing import Any, Optional

from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

SIZES = ((1280, 800), (390, 844))
QUOTE = "Ladder: $180.00\nShipping: $22.00\nTax: $14.40\nTotal: $216.40\nFinal sale, no returns."
CONTRACT = ("Service agreement.\nThis agreement renews automatically for successive one-year terms unless you give written notice at least "
            "60 days before the end of the term.\nAny dispute is resolved by binding arbitration.")
# the kinds of message a whole purchase puts on the deal, in this order
PURCHASE = ["quote_request", "quote", "counter_offer", "quote", "accept", "order", "slot_offer", "slot_pick", "slot_confirm", "invoice", "return_request"]
TYPED = ("Ladder", "Lamp Shop", "arbitration", "Bright Home", "streaks on the oven door", "CORNER CAFE")   # words that must be gone after a delete
DATA = "/counter-data"                                                      # the IndexedDB database of pages/worker.js


class Quiet(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".mjs": "text/javascript", ".wasm": "application/wasm"}

    def log_message(self, *a: Any) -> None:
        pass


def in_order(seen: list, wanted: list) -> bool:
    it = iter(seen)
    return all(k in it for k in wanted)


class Walk:
    """One run of the checks against the site at `root`: what was requested, what went wrong, and each check's result."""

    def __init__(self, root: str, pictures: Optional[Path]) -> None:
        self.root, self.pictures = root, pictures
        self.problems: list[str] = []
        self.sent: list[tuple[str, str]] = []
        self.errors: list[str] = []

    def expect(self, what: str, ok: bool, seen: Any = "") -> None:
        print(("PASS " if ok else "FAIL ") + what + ("" if ok else f": {str(seen)[:300]}"), flush=True)
        if not ok:
            self.problems.append(what)

    def watch(self, page: Page) -> Page:
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("console", lambda m: m.type == "error" and self.errors.append(m.text))
        return page

    def go(self, page: Page, path: str) -> Page:
        page.goto(self.root + path)
        page.wait_for_load_state("networkidle")
        return page

    def text(self, page: Page) -> str:
        return page.locator("main").inner_text()

    def wait(self, page: Page, words: str, where: str = "main") -> bool:
        try:
            page.locator(where).get_by_text(words).first.wait_for(timeout=30000)
            return True
        except Exception:  # noqa: BLE001 - reported by expect
            return False

    def listed(self, page: Page, words: str) -> bool:
        """A saved purchase is in Haggle's folded list: open the list, then look for it."""
        try:
            page.locator("#buys-box:not(.when-empty) > summary").click(timeout=30000)
        except Exception:  # noqa: BLE001 - reported by expect
            return False
        return self.wait(page, words, "#buys")

    def none_saved(self, page: Page) -> bool:
        """Haggle's list of purchases is empty: it is not drawn, and its sentence stays for a screen reader."""
        try:
            page.locator("#buys-box.when-empty").get_by_text("None yet.").wait_for(state="attached", timeout=30000)
            return True
        except Exception:  # noqa: BLE001 - reported by expect
            return False

    def stored(self, page: Page) -> str:
        """Every file the program keeps in this browser, as text."""
        return page.evaluate("""async (name) => {
            const db = await new Promise((y, n) => { const r = indexedDB.open(name); r.onsuccess = () => y(r.result); r.onerror = n; });
            const all = await new Promise((y) => { const r = db.transaction('FILE_DATA').objectStore('FILE_DATA').getAll(); r.onsuccess = () => y(r.result); });
            db.close();
            return all.map((f) => f.contents ? new TextDecoder('latin1').decode(f.contents) : '').join('');
        }""", DATA)

    def press_through(self, page: Page, tag: str) -> Optional[list[str]]:
        """Press what the page says is next until the return is asked for. The controls pressed, or None when one failed."""
        pressed = []
        for _ in range(40):
            page.locator("#next-text").get_by_text("Opening two workspaces").wait_for(state="detached", timeout=60000)
            kinds = page.eval_on_selector_all("#thread li.msg", "els => els.map((e) => (e.className.match(/kind-(\\w+)/) || [])[1])")
            said = page.locator("#next-text").inner_text()
            if "return_request" in kinds or page.locator("#next-go").is_hidden():
                break
            page.click("#next-go")                           # the page moves to the control whose turn it is
            target = page.evaluate("document.activeElement && document.activeElement.id")
            if not target:
                break
            if target == "return-go":
                page.fill("input[name=reason]", "streaks on the oven door")
            pressed.append(target)
            page.evaluate("for (const id of ['buyer-body', 'shop-body']) for (const k of document.getElementById(id).children) k.dataset.before = '1'")
            page.click("#" + target)
            # the page drew both sides again, or said beside the button what went wrong
            page.wait_for_function("() => document.querySelector('.live .notice.bad') || !document.querySelector('#shop-body > [data-before]')", timeout=60000)
            failed = page.locator(".live .notice.bad")
            if failed.count():
                self.expect(f"{tag} live: {target} after '{said}'", False, failed.first.inner_text())
                return None
        return pressed

    def live_purchase(self, page: Page, tag: str) -> None:
        """A whole purchase on the live page, by pressing what the page says is next on each side."""
        self.go(page, "live/")
        pressed = self.press_through(page, tag)
        if pressed is None:
            return
        kinds = page.eval_on_selector_all("#thread li.msg", "els => els.map((e) => (e.className.match(/kind-(\\w+)/) || [])[1])")
        self.expect(f"{tag} live: request, quote, counter-offer, yes, order, time, invoice and return, by clicking ({len(pressed)} presses)",
                    in_order(kinds, PURCHASE), (kinds, pressed))
        self.expect(f"{tag} live: with no reader the buyer asks in lines of item and quantity", "buyer-step" in pressed and page.locator("textarea[name=wanttext]").count() == 0)
        self.expect(f"{tag} live: the buyer's yes was the buyer's own press", "buyer-decide" in pressed and "approved by" in page.locator("#thread").inner_text())
        page.click("#view-shop")
        self.expect(f"{tag} live: the shop's view reads none of the buyer's checks", self.wait(page, "The buyer's checks the shop can read: 0"), page.locator("#seen").inner_text())
        page.click("#view-buyer")
        self.more_checks(page, tag)
        page.reload()
        page.locator("#thread li.kind-invoice").wait_for(timeout=60000)
        self.expect(f"{tag} live: the deal is still there after a reload", in_order(
            page.eval_on_selector_all("#thread li.msg", "els => els.map((e) => (e.className.match(/kind-(\\w+)/) || [])[1])"), PURCHASE))

    def more_checks(self, page: Page, tag: str) -> None:
        """Two more checks of the buyer's own: the invoice split, and a statement whose signs can be read two ways."""
        page.click("details.morechecks > summary")
        page.click("#more-split")
        page.click("#more-split-go")
        self.expect(f"{tag} live: the invoice is split", self.wait(page, "Bill Split", ".morechecks"), page.locator(".morechecks").inner_text())
        day = datetime.date.today().strftime("%m/%d/%Y")
        page.click("#more-statement")
        page.fill("textarea[name=statement]", f"Date,Description,Amount\n{day},BRIGHT HOME CLEANING EXAMPLE,-105.00\n{day},CORNER CAFE,6.00\n")
        page.click("#more-statement-go")
        asks = page.locator(".morechecks .readings")
        try:
            asks.wait_for(timeout=30000)
        except Exception:  # noqa: BLE001 - reported below
            pass
        both = asks.locator("button.reading").all_inner_texts() if asks.count() else []
        self.expect(f"{tag} live: two readings of the statement are two buttons under one line",
                    both == ["negative", "positive"] and "Two readings disagree. Which is right?" in asks.inner_text(), page.locator(".morechecks").inner_text())
        if both:
            if self.pictures:
                self.pictures.mkdir(parents=True, exist_ok=True)
                page.locator(".morechecks").screenshot(path=self.pictures / f"two-readings-{tag}.png")
            asks.locator("button.reading").first.click()
            asks.wait_for(state="detached", timeout=30000)
            self.expect(f"{tag} live: the reading picked is sent with the same statement and answers", self.wait(page, "matches the invoice total of $105.00", ".morechecks"),
                        page.locator(".morechecks").inner_text())

    def home(self, page: Page, tag: str, mark: int) -> None:
        """The first page plays the recorded purchase and fetches none of the program."""
        t = time.time()
        self.go(page, "")
        page.locator("#replay.ready").wait_for(timeout=30000)
        self.expect(f"{tag} home: the finished purchase is on screen", "Bought for" in page.locator("#outcome").inner_text(), self.text(page))
        print(f"     first page ready after {time.time() - t:.1f} s")
        early = [u for _, u in self.sent[mark:] if "/engine/" in u and not u.endswith(("browser.js", "engine.css"))]
        self.expect(f"{tag} home: none of the program is downloaded for it", not early, early)
        last = page.locator("#count").inner_text()
        page.click("#play")
        page.locator("#count").get_by_text("Step 1 of").wait_for(timeout=10000)
        page.click("#next")
        self.expect(f"{tag} home: the recording plays step by step", page.locator("#count").inner_text().startswith("Step 2 of") and last.startswith("Step 17"),
                    page.locator("#count").inner_text())
        link = page.locator("nav.more a").first.evaluate("a => a.href")
        self.expect(f"{tag} home: its links stay under this folder", link.startswith(self.root), link)
        if self.pictures:
            self.pictures.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=self.pictures / f"home-{tag}.png")

    def hood_and_measured(self, page: Page, tag: str) -> None:
        """Under the hood for the live buyer, and the measurements page."""
        self.go(page, "under-the-hood/?ws=buyer")
        self.expect(f"{tag} under the hood: 0 requests left this computer, for the live buyer too", self.wait(page, "0 requests left this computer") and
                    page.locator("#picker button[aria-pressed=true]").inner_text() == "Live: buyer", self.text(page))
        self.expect(f"{tag} under the hood: says the online version has no model", self.wait(page, "The online version has no model"), self.text(page))

        self.go(page, "measured/")
        page.locator("#sets section.set").first.wait_for(timeout=30000)
        head = page.locator("#headline").inner_text()
        self.expect(f"{tag} measured: the numbers come from the measurement files", " purchases ended right, " in head and head[0].isdigit() and
                    page.locator("#sets section.set").count() >= 2, head)

    def tools(self, page: Page, tag: str) -> None:
        """The to-do list and the paste box of the tools page."""
        self.go(page, "tools/")
        # an empty to-do list is not drawn (its sentence stays for a screen reader), so the answer is looked for in the page, not on screen
        try:
            page.locator("#today li").get_by_text("Nothing to handle today.").wait_for(state="attached", timeout=30000)
            answered = True
        except Exception:  # noqa: BLE001 - reported by expect
            answered = False
        self.expect(f"{tag} tools: the to-do list answers", answered, page.locator("#today").inner_html())
        page.fill("#paste", "Order #A-1001. Delivered December 14. Return within 30 days.")
        page.click("#capture button[type=submit]")
        link = page.locator("#route a.button").first
        link.wait_for(timeout=30000)
        self.expect(f"{tag} tools: the paste box links to a tool under this folder", link.evaluate("a => a.href").startswith(self.root), link.evaluate("a => a.href"))

    def haggle(self, page: Page, tag: str) -> None:
        """One purchase in Haggle: answered, explained, and still there after a reload."""
        t = time.time()
        self.go(page, "haggle/")
        page.fill("#title", "Ladder")
        page.fill("#budget", "200")
        page.locator("#fill textarea:visible").first.fill(QUOTE)
        page.locator(".go-row button").first.click()
        self.expect(f"{tag} Haggle: over budget by $16.40", self.wait(page, "Over by $16.40"), self.text(page))
        print(f"     opened, filled and answered in {time.time() - t:.1f} s")
        chip = page.locator("details.route").first
        chip.locator("summary").click()
        self.expect(f"{tag} Haggle: the chip says the rules settled it and nothing was sent", self.wait(page, "Nothing was sent", "details.route"), chip.inner_text())
        page.reload()
        self.expect(f"{tag} Haggle: the purchase is still there after a reload", self.listed(page, "Ladder"), self.text(page))

    def other_tools(self, page: Page, tag: str) -> None:
        """Fine Print, Return By, Store Policy Book and Recall Check each answer one input."""
        self.go(page, "fineprint/")
        page.locator("form textarea:visible").first.fill(CONTRACT)
        page.locator(".go-row button").first.click()
        self.expect(f"{tag} Fine Print: finds the renewal", self.wait(page, "Automatic renewal"), self.text(page))

        self.go(page, "returnby/")
        boxes = page.locator("#fill textarea:visible")
        boxes.nth(0).fill("Lamp Shop\nOrder #A-1001\nOrder date: December 10, 2026\nDelivered: December 14, 2026\nDesk lamp  1  $40.00\nTotal $40.00")
        boxes.nth(1).fill("Items may be returned within 30 days of delivery.")
        page.locator("#fill input[type=text]:visible").first.fill("Lamp Shop")
        page.locator(".go-row button").first.click()
        self.expect(f"{tag} Return By: works out the last day", self.wait(page, "Jan 12, 2027"), self.text(page))

        self.go(page, "policybook/")
        page.locator("#add-form input:visible").first.fill("Lamp Shop")
        page.locator("#add-form textarea").fill("Items may be returned within 30 days of delivery. Refunds go to the original payment method.")
        page.locator("#add-form button[type=submit]").click()
        self.expect(f"{tag} Store Policy Book: reads the refund method", self.wait(page, "Refund method"), self.text(page))

        self.go(page, "recallcheck/")
        page.locator("#label-form input:visible").first.fill("Acme")
        page.locator("#check-btn").click()
        self.expect(f"{tag} Recall Check: says there is no notice to compare", self.wait(page, "no notice to compare"), self.text(page))

    def second_tab_and_pages(self, ctx: BrowserContext, page: Page, tag: str) -> None:
        """A second tab sees the same purchase; the remaining pages open without an error."""
        other = self.watch(ctx.new_page())
        self.go(other, "haggle/")
        self.expect(f"{tag} a second tab sees the same purchase", self.listed(other, "Ladder"), self.text(other))
        other.close()
        for path in ("dossier/", "status.html", "help.html"):
            self.go(page, path)
            page.wait_for_timeout(1500)
            self.expect(f"{tag} {path} opens without an error", page.locator(".notice.bad").count() == 0 and "Loading" not in self.text(page), self.text(page))
        self.expect(f"{tag} help: no form that goes nowhere, and where the page runs", page.locator("#support").count() == 0 and "Where this page runs" in self.text(page))

    def links(self, ctx: BrowserContext, page: Page, tag: str) -> None:
        """Every link on the site leads to a page under this folder."""
        links = set()
        for path in ("", "live/", "tools/", "haggle/", "under-the-hood/", "measured/", "dossier/", "status.html", "help.html"):
            self.go(page, path)
            links |= set(page.eval_on_selector_all("a[href], img[src], link[href], script[src]", "els => els.map(e => e.href || e.src)"))
        inside = sorted({x.split("#")[0] for x in links if x.startswith(self.root.split("/", 3)[0] + "//" + self.root.split("/")[2])})
        lost = [x for x in inside if not x.startswith(self.root) or ctx.request.get(x).status != 200]
        self.expect(f"{tag} every link on this site leads to a page ({len(inside)})", not lost, lost)

    def delete_everything(self, page: Page, tag: str) -> None:
        """What was typed is stored in this browser, and deleting removes all of it."""
        self.go(page, "help.html")
        kept = self.stored(page)
        self.expect(f"{tag} what was typed is kept in this browser's own storage", "SQLite" in kept and "Ladder" in kept and "Bright Home" in kept)
        page.evaluate("localStorage.setItem('someone-elses-key', '1')")
        page.fill("#confirm", "delete everything")
        page.click("#del button[type=submit]")
        self.expect(f"{tag} everything can be deleted", self.wait(page, "Your workspace was deleted."), self.text(page))
        self.expect(f"{tag} deleting leaves other pages' saved keys alone, and none of its own",
                    page.evaluate("localStorage.getItem('someone-elses-key')") == "1" and page.evaluate("Object.keys(localStorage).length") == 1,
                    page.evaluate("Object.keys(localStorage)"))
        left = self.stored(page)
        self.expect(f"{tag} no deleted words are left in the browser's stored files", "SQLite" in left and not any(w in left for w in TYPED), [w for w in TYPED if w in left])
        self.go(page, "haggle/")
        self.expect(f"{tag} nothing is left afterwards", self.none_saved(page), self.text(page))
        self.go(page, "live/")
        page.locator("#setup-go").wait_for(timeout=60000)
        self.expect(f"{tag} the live page starts from two empty workspaces again", page.locator("#thread li.msg").count() == 0)

    def walk(self, browser: Browser, size: tuple[int, int]) -> None:
        tag = f"{size[0]}x{size[1]}"
        ctx = browser.new_context(viewport={"width": size[0], "height": size[1]})
        ctx.on("request", lambda r: self.sent.append((r.method, r.url)))
        page = self.watch(ctx.new_page())
        mark = len(self.sent)

        self.home(page, tag, mark)

        t = time.time()
        self.live_purchase(page, tag)
        print(f"     live purchase took {time.time() - t:.1f} s")
        if self.pictures:
            page.screenshot(path=self.pictures / f"live-{tag}.png")

        self.hood_and_measured(page, tag)
        self.tools(page, tag)
        self.haggle(page, tag)
        self.other_tools(page, tag)
        self.second_tab_and_pages(ctx, page, tag)
        self.links(ctx, page, tag)
        self.delete_everything(page, tag)
        ctx.close()

    def two_tabs(self, browser: Browser) -> None:
        """Two tabs opened together on a first visit, one of them slow, share one workspace."""
        fresh = browser.new_context()
        fresh.on("request", lambda r: self.sent.append((r.method, r.url)))
        slow, fast = self.watch(fresh.new_page()), self.watch(fresh.new_page())
        slow.route("**/engine/program.zip", lambda r: (time.sleep(2), r.continue_()))
        for tab in (slow, fast):
            tab.goto(self.root + "haggle/", wait_until="commit")
        for tab in (slow, fast):
            tab.locator("header.top").wait_for(timeout=30000)   # the page's own script has run
            self.none_saved(tab)
        fast.fill("#title", "Kettle")
        fast.fill("#budget", "50")
        fast.locator("#fill textarea:visible").first.fill("Total: $40.00")
        fast.locator(".go-row button").first.click()
        fast.locator("#out .panel, #out .badge").first.wait_for(timeout=30000)
        slow.reload()
        self.expect("two first tabs share one workspace", self.listed(slow, "Kettle"), self.text(slow))
        # the live page's "start over" deletes its own two workspaces and leaves the tools' workspace alone
        self.go(fast, "live/")
        fast.locator("#setup-go").wait_for(timeout=60000)
        fast.click("#setup-go")
        fast.locator("#code").wait_for(timeout=60000)
        fast.click("#over")
        ask = fast.locator("dialog.ask[open]")                 # starting over deletes: the page asks first, in its own dialog
        ask.wait_for(timeout=30000)
        self.expect("starting over asks first, and Escape keeps the purchase", ask.get_by_role("button", name="Keep it").count() == 1)
        fast.keyboard.press("Escape")
        ask.wait_for(state="detached", timeout=30000)
        self.expect("the purchase is kept", fast.locator("#code").count() == 1)
        fast.click("#over")
        fast.locator("dialog.ask[open]").get_by_role("button", name="Delete this purchase").click()
        fast.locator("#setup-go").wait_for(timeout=60000)
        self.go(fast, "haggle/")
        self.expect("starting the live page over keeps what the tools saved", self.listed(fast, "Kettle"), self.text(fast))
        fresh.close()

    def broken(self, browser: Browser, script: str) -> tuple[BrowserContext, Page]:
        """A tab whose program starts with `script`, which breaks the browser's storage in one way."""
        c = browser.new_context(service_workers="block")
        c.route("**/engine/worker.js", lambda r: r.fulfill(body=script + r.fetch().text(), content_type="text/javascript"))
        tab = c.new_page()
        tab.goto(self.root + "help.html")
        tab.locator("#confirm").wait_for()
        return c, tab

    def storage_refused(self, browser: Browser) -> None:
        """Storage refused: the page says so and goes on."""
        c, tab = self.broken(browser, "indexedDB.open = () => { throw new Error('refused') };")
        tab.goto(self.root + "haggle/")
        said = tab.locator(".engine")
        said.get_by_text("does not let the page save data").wait_for(timeout=30000)
        tab.wait_for_timeout(1500)
        self.expect("a browser that keeps no data: the page says so and keeps saying it", said.is_visible())
        said.get_by_role("button").click()
        self.expect("the notice can be closed", not said.is_visible())
        c.close()

    def storage_full(self, browser: Browser) -> None:
        """Storage full: a save that failed is reported."""
        c, tab = self.broken(browser, "const put0 = IDBObjectStore.prototype.put; self.FULL = false; IDBObjectStore.prototype.put = function (...a) { if (self.FULL) throw new DOMException('full', 'QuotaExceededError'); return put0.apply(this, a); };"
                                      "self.addEventListener('message', (e) => { if (e.data.path === '/me/delete') self.FULL = true; });")
        tab.goto(self.root + "tools/")                         # the first API call starts the program and opens a workspace
        tab.locator("#today li").get_by_text("Nothing to handle today.").wait_for(state="attached", timeout=30000)
        tab.goto(self.root + "help.html")
        tab.fill("#confirm", "delete everything")
        tab.click("#del button[type=submit]")
        tab.locator("#del-out .notice").wait_for(timeout=30000)
        self.expect("a delete that could not be saved is not called done", "could not" in tab.locator("#del-out").inner_text(), tab.locator("#del-out").inner_text())
        c.close()

    def nothing_sent(self) -> None:
        """Only this site's own files were requested, and no script failed."""
        away = [x for x in self.sent if x[0] != "GET" or not x[1].startswith((self.root, "blob:", "data:"))]
        self.expect(f"only this site's own files were requested ({len(self.sent)}), nothing was sent", not away, away[:5])
        self.expect("no script errors", not self.errors, self.errors[:5])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("site")
    ap.add_argument("--pictures", type=Path)
    a = ap.parse_args()
    server = None
    if a.site.startswith("https://"):
        root = a.site.rstrip("/") + "/"
    else:
        folder = Path(a.site).resolve()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(folder.parent)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        root = f"http://127.0.0.1:{server.server_port}/{folder.name}/"
    run = Walk(root, a.pictures)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for size in SIZES:
            run.walk(browser, size)

        run.two_tabs(browser)
        run.storage_refused(browser)
        run.storage_full(browser)
        run.nothing_sent()
        browser.close()
    if server:
        server.shutdown()
    print("all passed" if not run.problems else f"{len(run.problems)} failed")
    return 1 if run.problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
