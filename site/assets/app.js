/* Shared helpers for the five tools' pages: API calls, session, status badges, drafts, evidence views. */
(function () {
  "use strict";
  if (/[?&]measure=1(&|$)/.test(location.search)) {
    // &frame=390x844 asks for the page at that size. A desktop Chrome window is never narrower than 500 px (round 7:
    // the phone check got 500, not 390), so a wider window shows this address in a frame of that size and hands on
    // what the frame measured.
    const fr = /[?&]frame=(\d+)x(\d+)(&|$)/.exec(location.search);
    if (fr && window === window.top && window.innerWidth > Number(fr[1])) measureInFrame(Number(fr[1]), Number(fr[2]));
    else startMeasure();
  }
  /* products:start */
  const BRAND = "Counter";
  const PRODUCTS = [["haggle", "Haggle"], ["fineprint", "Fine Print"], ["policybook", "Store Policy Book"], ["returnby", "Return By"], ["recallcheck", "Recall Check"]];
  const OTHER_TOOLS = [];   // [title, address] of tools that are not on this server: none, all five are here
  /* products:end */
  const STATUS = {
    ok: ["ok", "Done"], approved: ["ok", "Within budget"], matches: ["bad", "Matches a notice"], match: ["bad", "Matches a notice"],
    blocked: ["bad", "Blocked"], rejected: ["bad", "Rejected"], needs_input: ["warn", "Needs your input"],
    to_confirm: ["warn", "To confirm"], to_verify: ["warn", "To verify"], partial: ["warn", "Some pages unread"],
    possible: ["warn", "Possibly related, more needed"], no_match: ["info", "No match in your notices"],
    incomplete: ["off", "Could not complete"], stale: ["off", "Out of date"], paused: ["off", "Paused"],
    pending_evaluation: ["off", "Pending evaluation"],
    within_budget: ["ok", "Within budget"], approved_sandbox: ["ok", "Approved (sandbox)"], charged_sandbox: ["ok", "Paid in the sandbox"],
    refused: ["bad", "Refused"], negotiating: ["info", "Negotiating"], asked_terms: ["info", "Asked for the terms"],
    evaluated: ["info", "Evaluated"], saved: ["ok", "Saved"], stopped: ["off", "Stopped for review"], found: ["ok", "Found"],
    open: ["ok", "Still open"], closed: ["bad", "Window closed"], maybe_closed: ["warn", "May be closed"],
    non_returnable: ["bad", "Not returnable"], scheduled: ["ok", "Reminder set"], verified: ["ok", "Verified"],
    withdrawn: ["off", "Withdrawn"], inaccessible: ["off", "Page could not be read"], manual_review: ["warn", "Needs a person to review"],
    imported: ["info", "From a hand-off file"], proposed: ["warn", "Waiting for your decision"], accepted: ["ok", "Linked"], declined: ["off", "Not linked"], unlinked: ["off", "Unlinked"],
  };

  // Pages show the day, never the clock time of a timestamp. Code, JSON and anything quoted stay exactly as written.
  const RAW_TEXT = /^(pre|code|textarea|option|mark)$/i;
  // A day is written "Dec 31, 2026" (its parts kept on one line), whether the data holds a day or a timestamp.
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function dayOnly(t) {
    if (t.includes("\u201c")) return t;
    return t.replace(/(?<![\w-])(\d{4})-(\d\d)-(\d\d)(?:T\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)?)?(?![\w-])/g,
      (all, y, m, d) => (MONTHS[+m - 1] ? MONTHS[+m - 1] + "\u00a0" + +d + ",\u00a0" + y : all));
  }

  // the online version lives under a folder and answers API calls in the browser (pages/browser.js); the server sets neither
  const BASE = window.COUNTER_BASE || "", ask = window.COUNTER_FETCH || ((path, opts) => fetch(path, opts));
  const STORE = BASE ? BASE.slice(1).replace(/\//g, ".") + "." : "dk.";   // the tools' keys in the browser; other pages can share the address
  const place = (k, v) => ((k === "href" || k === "src") && /^\/(?!\/)/.test(v) ? BASE + v : v);

  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else if (k === "href" && !/^(\/|#|https?:|blob:)/i.test(String(v))) n.setAttribute(k, "#");   // a link from stored data never runs script
      else n.setAttribute(k, v === true ? "" : place(k, v));
    }
    for (const kid of kids.flat()) {
      if (kid === null || kid === undefined || kid === false) continue;
      n.append(kid instanceof Node ? kid : document.createTextNode(RAW_TEXT.test(tag) ? String(kid) : dayOnly(String(kid))));
    }
    return n;
  }

  function badge(status, label) {
    const [tone, text] = STATUS[status] || ["info", status];
    return el("span", { class: "badge " + tone, role: "status" }, label || text);
  }

  // Money is kept in a currency's smallest unit. How many of them make one, and how an amount is written, is the
  // server's own table and wording (counter/core/money.py): yen have no cents, dollars have two. Every page writes
  // and reads an amount through these three, so no page divides by 100 on its own.
  const MINOR_DIGITS = { USD: 2, CAD: 2, EUR: 2, GBP: 2, JPY: 0 };
  const SYMBOLS = { USD: "$", EUR: "\u20ac", GBP: "\u00a3", JPY: "\u00a5" };
  function digitsOf(currency) { const d = MINOR_DIGITS[currency || "USD"]; return d === undefined ? 2 : d; }
  // 10500, "USD" -> "$105.00"; 10500, "JPY" -> "\u00a510,500"; 10500, "CAD" -> "105.00 CAD"
  function fmt(minor, currency) {
    currency = currency || "USD";
    const digits = digitsOf(currency), unit = 10 ** digits, v = Math.abs(Math.round(Number(minor) || 0)), sym = SYMBOLS[currency] || "";
    const whole = Math.floor(v / unit).toLocaleString("en-US"), body = digits ? whole + "." + String(v % unit).padStart(digits, "0") : whole;
    return (minor < 0 ? "-" : "") + (sym ? sym + body : body + " " + currency);
  }
  // the same amount with no symbol and no commas, for a box a person types in: 695, "USD" -> "6.95"; 695, "JPY" -> "695"
  function plainAmount(minor, currency) {
    const digits = digitsOf(currency), unit = 10 ** digits, v = Math.abs(Math.round(Number(minor) || 0));
    return (minor < 0 ? "-" : "") + Math.floor(v / unit) + (digits ? "." + String(v % unit).padStart(digits, "0") : "");
  }
  // "$24.00", "24 USD", "1,200.50", "\u00a51200" -> { minor, currency }, or null when it is not an amount or has more
  // decimals than its currency allows. A symbol or a code in the text names the currency; otherwise `currency` does.
  function amount(text, currency) {
    const m = /^\s*([$\u20ac\u00a3\u00a5])?\s*(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*([A-Za-z]{3})?\s*$/.exec(String(text === null || text === undefined ? "" : text));
    if (!m) return null;
    const bySym = Object.keys(SYMBOLS).find((c) => SYMBOLS[c] === m[1]), code = m[3] ? m[3].toUpperCase() : null;
    if (code && bySym && code !== bySym && !(m[1] === "$" && code === "CAD")) return null; // "$5 EUR": the sign and the code disagree, as the server reads it
    const cur = code || bySym || currency || "USD";
    if (MINOR_DIGITS[cur] === undefined) return null;
    const [whole, frac = ""] = m[2].replace(/,/g, "").split(".");
    if (frac.length > MINOR_DIGITS[cur]) return null;
    return { minor: Number(whole) * 10 ** MINOR_DIGITS[cur] + Number(frac.padEnd(MINOR_DIGITS[cur], "0") || 0), currency: cur };
  }
  // an amount as a result carries it ({minor, currency, display}): the server's own words where it sent them
  function money(m) {
    if (!m) return "";
    if (typeof m === "string") return m;
    return m.display || fmt(m.minor, m.currency);
  }

  const session = {
    get token() { return localStorage.getItem(STORE + "token") || ""; },
    set token(t) { localStorage.setItem(STORE + "token", t); },
  };

  async function raw(method, path, body, headers) {
    const opts = { method, headers: Object.assign({ "Content-Type": "application/json" }, headers || {}) };
    if (session.token) opts.headers.Authorization = "Bearer " + session.token;
    if (body !== undefined && method !== "GET") opts.body = JSON.stringify(body);
    let res;
    try { res = await ask("/api" + path, opts); }
    catch (e) { const err = new Error("Could not reach the service. Your draft is kept in this browser."); err.kind = "network"; throw err; }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) { const err = new Error(data.message || ("Request failed: " + res.status)); err.status = res.status; err.body = data; throw err; }
    return data;
  }

  // Several parts of a page ask at once on a first visit. They share one session: two would split the visitor's
  // work over two workspaces, and the second would be refused what the first one made (403).
  let opening = null;
  function ensureSession() {
    if (!opening) opening = openSession().finally(() => { opening = null; });
    return opening;
  }
  async function openSession() {
    if (session.token) {
      try { await raw("GET", "/session"); return; } catch (e) { if (e.status !== 401 && e.status !== 403) return; }
    }
    // tabs opened together make one workspace, not one each: whoever waited finds the first one's token
    const refused = session.token;
    const alone = navigator.locks ? (work) => navigator.locks.request(STORE + "session", work) : (work) => work();
    await alone(async () => {
      if (session.token !== refused) return;
      const s = await raw("POST", "/session/anonymous", {});
      session.token = s.token;
    });
  }

  // remove everything this program keeps in the browser's storage, and nothing of any other page's: the tools' keys
  // start with "dk." (online, with the folder's name), the live page's two workspaces and its deal with "counter."
  const STORES = [STORE, "counter."];
  function forget() { for (const k of Object.keys(localStorage)) if (STORES.some((p) => k.startsWith(p))) localStorage.removeItem(k); }

  async function api(method, path, body, purpose, idemKey) {
    await ensureSession();
    const headers = {};
    if (purpose) headers["X-Purpose"] = purpose;
    if (idemKey) headers["Idempotency-Key"] = idemKey;
    if (method === "GET" && body) {
      const q = new URLSearchParams(Object.entries(body).filter(([, v]) => v !== "" && v !== null && v !== undefined));
      return raw("GET", path + "?" + q.toString(), undefined, headers);
    }
    return raw(method, path, body, headers);
  }

  /* drafts: kept in localStorage so a failed load never loses what the user typed */
  const drafts = {
    save(key, value) { localStorage.setItem(STORE + "draft." + key, JSON.stringify(value)); },
    load(key) { try { return JSON.parse(localStorage.getItem(STORE + "draft." + key) || "null"); } catch (e) { return null; } },
    clear(key) { localStorage.removeItem(STORE + "draft." + key); },
    bind(key, form) {
      const saved = drafts.load(key);
      if (saved) for (const [name, v] of Object.entries(saved)) { const f = form.elements[name]; if (f && f.type === "checkbox") f.checked = v; else if (f && f.type !== "file") f.value = v; }
      form.addEventListener("input", () => {
        const v = {}; for (const f of form.elements) if (f.name && f.type !== "file") v[f.name] = f.type === "checkbox" ? f.checked : f.value;
        drafts.save(key, v);
      });
    },
  };

  function byYou(e) { return e.kind === "user_input"; }

  function evidenceList(evidence) {
    if (!evidence || !evidence.length) return el("p", { class: "muted small" }, "No evidence attached.");
    return el("div", {}, evidence.map((e) => el("div", { class: "card small" },
      e.quote ? el("div", { class: "quote" }, byYou(e) ? e.quote : "“" + e.quote + "”") : null,
      byYou(e) ? el("div", { class: "muted" }, "Entered by you") : null,
      el("dl", { class: "kv" },
        e.source ? [el("dt", {}, "Source"), el("dd", {}, e.source)] : null,
        e.note ? [el("dt", {}, "From"), el("dd", {}, e.note)] : null,
        e.version ? [el("dt", {}, "Version"), el("dd", {}, e.version)] : null,
        e.text_range ? [el("dt", {}, "Characters"), el("dd", {}, e.text_range.join("–"))] : null,
        e.locator && e.locator.page ? [el("dt", {}, "Page"), el("dd", {}, String(e.locator.page))] : null,
        e.permitted_use ? [el("dt", {}, "Use"), el("dd", {}, e.permitted_use)] : null,
        e.digest ? [el("dt", {}, "Digest"), el("dd", { class: "muted" }, e.digest.slice(0, 23) + "…")] : null))));
  }

  // What a tool could not read or did not check is said in words, never left as an empty cell: "Not checked",
  // why, and what to add. m: one entry of a result's `missing` ({field, reason, ask}).
  function sentence(t) { t = String(t || "").trim(); return t ? t.charAt(0).toUpperCase() + t.slice(1) + (/[.?!]$/.test(t) ? "" : ".") : ""; }
  function notCheckedText(m) {
    const why = sentence(m && (m.reason || String(m.field || "").replace(/[._]/g, " "))), add = sentence(m && m.ask);
    return [why, add && add !== why ? add : ""].filter(Boolean).join(" ");
  }
  // An entry that carries `choices` (two readings that disagree) also gets one button for each reading (assets/route.js).
  // pick(send, m): the page sends its same request again with that reading's fields; left out, the readings are only shown.
  function readings(m, pick) {
    return window.CounterRoute && m ? CounterRoute.readings(m, pick ? (send) => pick(send, m) : null) : null;
  }
  function notChecked(m, add, pick) {
    const more = m ? notCheckedText(m) : sentence(add);
    return el("span", { class: "not-checked" }, el("strong", {}, "Not checked"), more ? el("span", { class: "muted small" }, " " + more) : null, readings(m, pick));
  }
  function missingList(missing, pick) {
    if (!missing || !missing.length) return null;
    return el("div", { class: "notice warn" }, el("strong", {}, "Not checked"),
      el("ul", {}, missing.map((m) => el("li", {}, notCheckedText(m), readings(m, pick)))));
  }

  // The chip of a result: "Rule" or "Read by model, checked by rule" (assets/route.js). A result just made carries
  // its route; a stored one is asked for its rows. Pages that show a result outside envelopeFooter call this.
  function routeChip(r, more) {
    if (!window.CounterRoute || !r || !r.result_id) return null;
    // which result, which rules and the day it was checked are behind the chip, not on the page
    // (the result's own id is copied with a button there, never printed, and no date is shown)
    const facts = [r.rule_version ? "rules " + r.rule_version : null].filter(Boolean);
    return CounterRoute.chip({ route: r.route, resultId: r.result_id, facts, more, load: (id) => api("GET", "/outbound", { result_id: id }) });
  }

  function envelopeFooter(r) {
    return el("div", { class: "envelope" }, routeChip(r),
      r.stale ? el("p", { class: "muted small" }, "Out of date" + (r.stale_reason ? ": " + r.stale_reason : "")) : null);
  }

  function showError(container, err) {
    const box = el("div", { class: "notice bad", role: "alert" }, sentence(err.message || String(err)));   // the server's reasons start in lower case
    container.replaceChildren(box);
  }

  // ------------------------------------------------------------------ a button while its request is on the way
  // busy(button, "Checking\u2026") turns the button off, says what is happening in it and marks it aria-busy;
  // the function it returns puts the button back exactly as it was.
  function busy(button, label) {
    if (!button || button.getAttribute("aria-busy") === "true") return () => {};
    const kids = [...button.childNodes], off = button.disabled, held = document.activeElement === button;
    button.style.minWidth = button.offsetWidth + "px";          // the button keeps its width while its words change
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    button.replaceChildren(label || "Working\u2026");
    return () => {
      button.replaceChildren(...kids);
      button.disabled = off;
      button.removeAttribute("aria-busy");
      button.style.minWidth = "";
      if (held && button.isConnected && document.activeElement === document.body) button.focus();
    };
  }
  // run(button, label, work): the one way a button sends a request. While `work` runs the button is busy. When it
  // fails the button comes back and what went wrong is said beside it (or in `at`, when the button is gone or the
  // page has a place for it), with "Try again", which sends the same request again. Resolves to what `work` returned,
  // or to undefined after a failure.
  const said = new WeakMap();
  async function run(button, label, work, at) {
    const done = busy(button, label), old = button && said.get(button);
    if (old) old.remove();
    try { const out = await work(); done(); return out; }
    catch (err) {
      done();
      const again = el("button", { type: "button", class: "secondary", onclick: () => { box.remove(); run(button, label, work, at); } }, "Try again");
      const box = el("div", { class: "notice bad retry", role: "alert" }, el("span", {}, sentence(err.message || String(err))), again);
      if (button) said.set(button, box);
      const row = button && button.isConnected ? button.closest(".go-row, .btnrow, .row, .controls") || button : null;
      if (at) at.replaceChildren(box); else if (row) row.after(box); else (document.querySelector("main") || document.body).prepend(box);
      return undefined;
    }
  }

  // ------------------------------------------------------------------ "Delete this?"
  // The one question asked before anything is deleted. o.thing: what is deleted, in the words of the page ("this
  // order"); o.text: one line on what goes with it and what stays; o.button: the words after "Delete" on the button,
  // when they differ from o.thing. Resolves true only when "Delete ..." is pressed: Escape, "Keep it" and anything
  // else keep it. The dialog is modal, so focus stays inside it, and it goes back to where it was afterwards.
  function confirmDelete(o) {
    return new Promise((resolve) => {
      const back = document.activeElement;
      let yes = false;
      const keep = el("button", { type: "button", class: "secondary" }, "Keep it");
      const go = el("button", { type: "button", class: "danger" }, "Delete " + (o.button || o.thing));
      const box = el("dialog", { class: "ask", role: "alertdialog", "aria-labelledby": "ask-title", "aria-describedby": "ask-text" },
        el("h2", { id: "ask-title" }, o.title || "Delete " + o.thing + "?"),
        el("p", { id: "ask-text" }, o.text),
        el("div", { class: "btnrow" }, keep, go));
      keep.addEventListener("click", () => box.close());
      go.addEventListener("click", () => { yes = true; box.close(); });
      box.addEventListener("close", () => {
        box.remove();
        if (back && back.isConnected && back.focus) back.focus();
        resolve(yes);
      });
      document.body.append(box);
      box.showModal();
      keep.focus();
    });
  }

  // the coloured top reaches just past the title, and a little way behind a panel that follows it
  function band() {
    const seen = (q) => [...document.querySelectorAll(q)].find((e) => e.offsetParent);
    const end = seen("main .lead") || seen("main h1");
    if (!end) return;
    const box = end.closest(".intro") && !end.closest(".intro").querySelector(".panel") ? end.closest(".intro") : end;
    let next = box.nextElementSibling;
    while (next && !next.offsetHeight) next = next.nextElementSibling;
    const over = next && (next.matches(".panel, form, .grid") || next.querySelector(":scope > .panel")) ? 64 : 18;
    const top = document.body.getBoundingClientRect().top;
    const edge = over === 64 ? next.getBoundingClientRect().top : end.getBoundingClientRect().bottom;
    document.body.style.setProperty("--band-h", Math.round(edge - top + over) + "px");
  }
  const ART = { tools: "toolkit", hood: "counter", measured: "counter", home: "counter", live: "counter" };   // pages that are not one tool's own

  // One header for every page: the brand, the tools, under the hood, and the way into the live deal.
  function header(current) {
    const link = (href, name, key, cls) => el("a", { href, class: cls || null, "aria-current": key === current ? "page" : null }, name);
    const h = el("header", { class: "top" },
      el("div", { class: "in" },
        el("a", { class: "brand", href: "/" }, BRAND),
        el("nav", { "aria-label": "Site" }, link("/tools/", "Tools", "tools"),
          PRODUCTS.map(([slug, name]) => link("/" + slug + "/", name, slug, "tool")),
          link("/under-the-hood/", "Under the hood", "hood"),
          OTHER_TOOLS.length ? el("a", { href: "/help.html#other-tools" }, "Other tools") : null),
        link("/live/", "Try it live", "live", "button try")));
    // the skip link is written in each page, first in <body>; the header goes right after it
    const skipLink = document.querySelector("body > a.skip") || el("a", { class: "skip", href: "#main" }, "Skip to content");
    document.body.prepend(skipLink, h);
    if (current) document.body.append(el("img", { class: "art", src: "/assets/" + (ART[current] || current) + ".svg", alt: "" }));
    // how tall the header is while it stays at the top (two rows of links in a narrow window; 0 on a phone, where it
    // scrolls away): the bars that stay in view stop under it, and the drawing starts under it
    const headRoom = () => { document.documentElement.style.setProperty("--head-h", (getComputedStyle(h).position === "sticky" ? h.offsetHeight : 0) + "px"); band(); };
    headRoom();
    new ResizeObserver(headRoom).observe(h);
    window.addEventListener("resize", headRoom);
    // once the page has moved under it, the header shows its lower edge: what passes behind is seen to go under it
    const edged = () => h.classList.toggle("over", window.scrollY > 0);
    edged();
    window.addEventListener("scroll", edged, { passive: true });
    new ResizeObserver(band).observe(document.querySelector("main"));
  }

  function footer() {
    document.body.append(el("footer", { class: "foot" },
      "What you enter stays in your own workspace. ",
      el("a", { href: "/dossier/" }, "Your purchases and links"), " · ",
      el("a", { href: "/status.html" }, "Service status"), " · ",
      el("a", { href: "/help.html" }, "Help")));
  }

  // Dates and codes (2026-12-01, AB-1234, AB-12345) are kept on one line wherever a page prints them:
  // the browser may otherwise break them at the hyphen. Only the drawing changes; the text stays the same.
  const TOKEN = /[A-Za-z0-9]+(?:[-/.][A-Za-z0-9]+)+/g;
  function keepTokensWhole(root) {
    if (!root || !document.body) return;
    // a button lays its icon and words out side by side: a span inside it would stand apart from "$" ("Approve exactly $ 105.00")
    const skip = "script, style, textarea, pre, option, select, button, .button, .nowrap, .date, .code, #dk-measure";
    const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const todo = [];
    for (let t = walk.nextNode(); t; t = walk.nextNode()) {
      const p = t.parentElement;
      if (!p || p.closest(skip) || !/[0-9]/.test(t.nodeValue)) continue;
      TOKEN.lastIndex = 0;
      for (let m = TOKEN.exec(t.nodeValue); m; m = TOKEN.exec(t.nodeValue)) if (/[0-9]/.test(m[0]) && m[0].length <= 32) { todo.push(t); break; }
    }
    for (const t of todo) {
      const parts = [], v = t.nodeValue;
      let at = 0;
      TOKEN.lastIndex = 0;
      for (let m = TOKEN.exec(v); m; m = TOKEN.exec(v)) {
        if (!/[0-9]/.test(m[0]) || m[0].length > 32) continue;
        if (m.index > at) parts.push(document.createTextNode(v.slice(at, m.index)));
        const s = document.createElement("span"); s.className = "nowrap"; s.textContent = m[0]; parts.push(s);
        at = m.index + m[0].length;
      }
      if (at < v.length) parts.push(document.createTextNode(v.slice(at)));
      t.replaceWith(...parts);
    }
  }
  function watchTokens() {
    keepTokensWhole(document.body);
    if (!window.MutationObserver) return;
    new MutationObserver((list) => {
      for (const rec of list) for (const n of rec.addedNodes) {
        if (n.nodeType === 1) keepTokensWhole(n);
        else if (n.nodeType === 3 && n.parentElement) keepTokensWhole(n.parentElement);
      }
    }).observe(document.body, { childList: true, subtree: true });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", watchTokens); else watchTokens();

  // append or replace children, leaving out empty parts: Element.append(null) would print the word "null"
  function kept(kids) { return kids.flat().filter((k) => k !== null && k !== undefined && k !== false); }
  function put(parent, ...kids) { parent.append(...kept(kids)); return parent; }
  function fill(parent, ...kids) { parent.replaceChildren(...kept(kids)); return parent; }

  // A list kept folded until it is asked for (details.panel with a .count in its summary): not drawn at all while it
  // is empty, and its line says how many it holds.
  function folded(box, n) {
    box.classList.toggle("when-empty", !n);
    const c = box.querySelector(":scope > summary .count");
    if (c) c.textContent = n ? " (" + n + ")" : "";
    if (!n) box.open = false;
  }

  window.DK = { el, put, fill, folded, badge, money, fmt, plainAmount, amount, MINOR_DIGITS, busy, run, confirmDelete, api, raw, ask, session, drafts, byYou, evidenceList, missingList, notChecked, routeChip, envelopeFooter, showError, header, footer, ensureSession, forget, PRODUCTS, OTHER_TOOLS, STATUS };

  /* Page check for scripts/screens.py, only with ?measure=1 in the address. Once the page's requests have
     settled it writes what the browser actually shows into <pre id="dk-measure" hidden>, which the check
     reads back with Chrome's --dump-dom. Nothing changes for a normal visit. */
  function measureInFrame(w, h) {
    window.addEventListener("DOMContentLoaded", () => {
      const f = document.createElement("iframe");
      f.title = "This page at " + w + " px";
      f.style.cssText = "position:fixed;left:0;top:0;width:" + w + "px;height:" + h + "px;border:0;background:Canvas;z-index:9999";
      f.src = location.href;
      document.body.append(f);
      let tries = 0;
      (function wait() {
        let got = null;
        try { got = f.contentDocument && f.contentDocument.getElementById("dk-measure"); } catch (e) { got = null; }
        if (!got && ++tries < 300) return setTimeout(wait, 100);
        if (!got) return;   // nothing handed on: the check stops with "could not read what the browser drew"
        const pre = document.createElement("pre");
        pre.id = "dk-measure"; pre.hidden = true; pre.textContent = got.textContent;
        document.body.append(pre);
      })();
    });
  }
  function startMeasure() {
    const log = { requests: 0, failed: [], errors: [] };
    let inflight = 0;
    const realFetch = window.fetch ? window.fetch.bind(window) : null;
    if (realFetch) {
      window.fetch = function (url, opts) {
        inflight++; log.requests++;
        return realFetch(url, opts).then((res) => {
          inflight--;
          if (res.status >= 400) log.failed.push({ path: String(url).split("?")[0], status: res.status });
          return res;
        }, (e) => { inflight--; log.failed.push({ path: String(url).split("?")[0], status: 0, error: String(e && e.message || e) }); throw e; });
      };
    }
    window.addEventListener("error", (ev) => log.errors.push(String(ev.message || ev.error || "error")));
    window.addEventListener("unhandledrejection", (ev) => log.errors.push("unhandled rejection: " + String(ev.reason && ev.reason.message || ev.reason)));
    // a page that scrolls by itself while it loads: on a Mac that bounce left a 2 px strip above the page (round 3)
    const selfScrolls = [];
    let acted = false;
    for (const t of ["pointerdown", "keydown"]) document.addEventListener(t, () => { acted = true; }, { capture: true, once: true });
    const note = (what) => { if (!acted && selfScrolls.length < 8) selfScrolls.push(what); };
    const realInto = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (...a) { note((this.id ? "#" + this.id : this.tagName.toLowerCase()) + " scrollIntoView"); return realInto ? realInto.apply(this, a) : undefined; };
    for (const k of ["scrollTo", "scrollBy", "scroll"]) {
      const real = window[k];
      window[k] = function (...a) { note("window." + k); return typeof real === "function" ? real.apply(window, a) : undefined; };
    }

    function shown(n) {
      for (let e = n; e && e.nodeType === 1; e = e.parentElement) {
        if (e.hidden || e.tagName === "SCRIPT" || e.tagName === "STYLE" || e.tagName === "TEMPLATE" || e.id === "dk-measure") return false;
        if (e.tagName === "DIALOG" && !e.open) return false;
        const cs = getComputedStyle(e);
        if (cs.display === "none" || cs.visibility === "hidden") return false;
      }
      return true;
    }
    // Visually hidden on purpose (.sr-only headings, .sr-file inputs): read by screen readers, never drawn,
    // so they are left out of the layout checks below.
    function visuallyHidden(n) {
      for (let e = n; e && e.nodeType === 1 && e !== document.body; e = e.parentElement) {
        const cs = getComputedStyle(e);
        const clip = cs.clip || "";
        if (/^rect\(/.test(clip) && (clip.match(/-?\d*\.?\d+/g) || []).every((v) => parseFloat(v) === 0)) return true;
        if (/inset\(50%\)/.test(cs.clipPath || "")) return true;
        if (cs.opacity === "0") return true;
        const r = e.getBoundingClientRect();
        if (cs.position === "absolute" && r.width <= 1 && r.height <= 1 && cs.overflow === "hidden") return true;
      }
      return false;
    }
    // Drawn on the screen now, for the layout rules. Content of a closed <details> (all but its own summary) is
    // not drawn, yet Chrome still gives it a place on the page; measuring it found "overlaps" nobody could see
    // (round 3). Its text still counts for the word checks above, so a "null" in a closed section is still found.
    function closedAway(n) {
      for (let e = n; e && e.nodeType === 1; e = e.parentElement) {
        const d = e.parentElement;
        if (d && d.tagName === "DETAILS" && !d.open && !(e.tagName === "SUMMARY" && d.querySelector(":scope > summary") === e)) return true;
      }
      return false;
    }
    function drawn(n) {
      if (!shown(n) || visuallyHidden(n) || closedAway(n)) return false;
      if (modal && !modal.contains(n)) return false;   // behind an open modal dialog: covered by its backdrop
      if (typeof n.checkVisibility === "function") {
        try { if (!n.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false; } catch (e) { /* older browser */ }
      }
      return true;
    }
    let modal = null;
    function report(settled) {
      modal = null;
      for (const d of document.querySelectorAll("dialog[open]")) { let m = false; try { m = d.matches(":modal"); } catch (e) { m = false; } if (m) modal = d; }
      const W = window.innerWidth, H = window.innerHeight;
      const texts = [];
      const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      const nodeTexts = [];   // page words, not data shown as data (pre, code: JSON may hold a real null)
      for (let t = walk.nextNode(); t; t = walk.nextNode()) if (t.nodeValue.trim() && shown(t.parentElement)) {
        texts.push(t.nodeValue);
        if (!t.parentElement.closest("pre, code, textarea")) nodeTexts.push(t.nodeValue);
      }
      for (const f of document.querySelectorAll("input, textarea, select")) if (shown(f) && f.value) texts.push(f.value);
      const text = texts.join(" ").replace(/\s+/g, " ");
      const ids = {};
      for (const e of document.querySelectorAll("[id]")) if (e.id !== "dk-measure") ids[e.id] = shown(e) ? (e.textContent || "").trim().length : -1;
      const bad = [];
      for (const re of [/\bundefined\b/, /\bNaN\b/, /\[object Object\]/, /\bInvalid Date\b/]) { const m = text.match(re); if (m) bad.push(m[0]); }
      // a program value printed as text: "null", "true", "undefined" standing alone (a missing check in the page code)
      for (const v of nodeTexts) { const tv = v.trim(); if (/^(null|undefined|true|false|NaN|\{\}|\[\])$/.test(tv) && !bad.includes(tv)) bad.push(tv); }
      if (!bad.includes("null") && nodeTexts.some((v) => /:\s*null\b/.test(v))) bad.push("null");
      const cjk = /[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]/.test(text);
      const alerts = [...document.querySelectorAll(".notice.bad[role=alert]")].filter(shown).map((e) => e.textContent.trim().slice(0, 160));
      const leftover = [/Loading[ .…]/, /could not be loaded/i, /Could not reach the service/].filter((re) => re.test(text)).map(String);
      const wider = [], cut = [];
      let minFont = 0;
      for (const e of document.body.querySelectorAll("*")) {
        if (!shown(e) || visuallyHidden(e)) continue;
        const cs = getComputedStyle(e);
        // the smallest text size is read from the style, so text in a closed section counts too
        if ([...e.childNodes].some((c) => c.nodeType === 3 && c.nodeValue.trim())) {
          const px = parseFloat(cs.fontSize); if (px && (!minFont || px < minFont)) minFont = px;
        }
        if (!drawn(e)) continue;
        const r = e.getBoundingClientRect();
        if (!r.width && !r.height) continue;
        let scrolls = false;
        for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) {
          const pcs = getComputedStyle(p), o = pcs.overflowX || pcs.overflow; if (o === "auto" || o === "scroll" || o === "hidden" || o === "clip") { scrolls = true; break; }
        }
        if (!scrolls && r.right > W + 1) wider.push((e.id ? "#" + e.id : e.tagName.toLowerCase() + (e.className ? "." + String(e.className).split(" ")[0] : "")) + " right " + Math.round(r.right));
        const ox = cs.overflowX || cs.overflow;
        if ((ox === "hidden" || ox === "clip") && e.scrollWidth > e.clientWidth + 1 && (e.textContent || "").trim())
          cut.push((e.id ? "#" + e.id : e.tagName.toLowerCase()) + ": " + e.textContent.trim().slice(0, 40));
      }
      // Layout rules that need a real browser that lays out the page (scripts/screens.py runs them in headless Chrome).
      const lab = (e) => e.id ? "#" + e.id : e.tagName.toLowerCase() + (e.className && typeof e.className === "string" ? "." + e.className.split(" ")[0] : "");
      const sx = window.scrollX || 0, sy = window.scrollY || 0;
      // line pieces of every drawn text node, in page coordinates
      const frags = [];
      // text scrolled out of a box with its own scroll bar is not drawn; keep only what its boxes show
      const clipCache = new Map();
      const clipOf = (p) => {
        if (clipCache.has(p)) return clipCache.get(p);
        let c = null;
        for (let a = p; a && a !== document.body && a !== document.documentElement; a = a.parentElement) {
          const acs = getComputedStyle(a);
          if ([acs.overflow, acs.overflowX, acs.overflowY].some((o) => o === "auto" || o === "scroll" || o === "hidden" || o === "clip")) {
            const r = a.getBoundingClientRect();
            c = c ? { left: Math.max(c.left, r.left), top: Math.max(c.top, r.top), right: Math.min(c.right, r.right), bottom: Math.min(c.bottom, r.bottom) }
                  : { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
          }
        }
        clipCache.set(p, c);
        return c;
      };
      const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      for (let t = tw.nextNode(); t; t = tw.nextNode()) {
        const p = t.parentElement;
        if (!t.nodeValue.trim() || !p || !drawn(p) || p.closest("pre, textarea, select, option")) continue;
        const rg = document.createRange(); rg.selectNodeContents(t);
        const rs = rg.getClientRects ? [...rg.getClientRects()] : [];
        const c = clipOf(p);
        for (const r of rs) {
          if (!(r.width > 0.5 && r.height > 0.5)) continue;
          if (r.right + sx <= 0 || r.bottom + sy <= 0) continue;   // parked off the page on purpose (the skip link)
          if (c) {
            const cx = (r.left + r.right) / 2, cy = (r.top + r.bottom) / 2;
            if (cx < c.left || cx > c.right || cy < c.top || cy > c.bottom) continue;
          }
          frags.push({ t, p, top: r.top + sy, bottom: r.bottom + sy, left: r.left + sx, right: r.right + sx });
        }
      }
      // 1. text drawn over other text
      const overlap = [];
      const byTop = frags.slice().sort((a, b) => a.top - b.top);
      for (let i = 0; i < byTop.length && overlap.length < 8; i++) {
        const a = byTop[i];
        for (let j = i + 1; j < byTop.length && byTop[j].top < a.bottom; j++) {
          const b = byTop[j];
          if (a.t === b.t) continue;
          const w = Math.min(a.right, b.right) - Math.max(a.left, b.left), h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
          if (w > 2 && h > 0.3 * Math.min(a.bottom - a.top, b.bottom - b.top)) {
            overlap.push(lab(a.p) + " \"" + a.t.nodeValue.trim().slice(0, 30) + "\" over " + lab(b.p) + " \"" + b.t.nodeValue.trim().slice(0, 30) + "\"");
            if (overlap.length >= 8) break;
          }
        }
      }
      // 2. a positioned label or tag drawn over a box it does not belong to (the recall-photo labels of round 2)
      const bordered = [], placed = [];
      for (const e of document.body.querySelectorAll("*")) {
        if (!drawn(e)) continue;
        const r = e.getBoundingClientRect();
        if (r.width < 1 || r.height < 1 || r.right + sx <= 0 || r.bottom + sy <= 0) continue;
        const cs = getComputedStyle(e);
        const hasText = [...e.childNodes].some((c) => c.nodeType === 3 && c.nodeValue.trim());
        if ((cs.position === "absolute" || cs.position === "fixed") && hasText) placed.push({ e, r });
        if (["Top", "Right", "Bottom", "Left"].some((s) => parseFloat(cs["border" + s + "Width"]) > 0 && cs["border" + s + "Style"] !== "none")) bordered.push({ e, r });
      }
      for (const a of placed) {
        for (const b of bordered.concat(placed)) {
          if (a.e === b.e || a.e.contains(b.e) || b.e.contains(a.e)) continue;
          const w = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left), h = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
          if (w > 2 && h > 2 && overlap.length < 8) overlap.push(lab(a.e) + " \"" + a.e.textContent.trim().slice(0, 30) + "\" over " + lab(b.e));
        }
      }
      // 3. a value that does not fit in its input box
      const inputCut = [];
      let ctx = null;
      if (!/jsdom/i.test(navigator.userAgent || "")) { try { ctx = document.createElement("canvas").getContext("2d"); } catch (e) { ctx = null; } }
      for (const f of document.querySelectorAll("input:not([type=url])")) {   // a web address may be longer than its box
        const ty = (f.getAttribute("type") || "text").toLowerCase();
        if (!f.value || !drawn(f) || !f.clientWidth || !["text", "search", "email", "url", "tel", "number", "password"].includes(ty)) continue;
        const cs = getComputedStyle(f);
        const inner = f.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0) - (ty === "number" ? 20 : 0);
        let need = 0;
        if (ctx) { ctx.font = cs.font || (cs.fontWeight + " " + cs.fontSize + " " + cs.fontFamily); need = ctx.measureText(f.value).width; }
        const over = ctx ? need > inner + 1 : f.scrollWidth > f.clientWidth + 1;
        if (over) inputCut.push(lab(f) + ": " + f.value.slice(0, 40));
      }
      // 4. text squeezed into a column so narrow that it reads a word or two per line
      const squeezed = [];
      const lines = new Map();
      for (const fr of frags) { const k = lines.get(fr.t) || new Set(); k.add(Math.round(fr.top)); lines.set(fr.t, k); }
      for (const [t, tops] of lines) {
        const words = t.nodeValue.trim().split(/\s+/).length;
        if (tops.size >= 3 && words / tops.size < 2.5 && squeezed.length < 8) { squeezed.push(lab(t.parentElement) + ": " + tops.size + " lines for " + words + " words"); continue; }
        // a short table cell (a name, a price, a date) broken over two or more lines
        const cell = t.parentElement && t.parentElement.closest ? t.parentElement.closest("td, th") : null;
        const cellText = cell ? cell.textContent.trim().replace(/\s+/g, " ") : "";
        if (cell && tops.size >= 2 && cellText.split(" ").length <= 4 && cellText.length <= 32 && squeezed.length < 8)
          squeezed.push(lab(cell) + ": short cell on " + tops.size + " lines: \"" + cellText + "\"");
      }
      // a table of three or more columns squeezed into a narrow box (under 420 px) so that its cells wrap
      // (round 6: Haggle's price lines in a third of the page, the "Where in the quote" column on two lines)
      for (const tb of document.querySelectorAll("table")) {
        if (squeezed.length >= 8 || !drawn(tb)) continue;
        const cols = Math.max(0, ...[...tb.rows].map((r) => r.cells.length));
        const w = tb.getBoundingClientRect().width;
        if (cols < 3 || !w || w >= 420) continue;
        if (tb.rows.length && getComputedStyle(tb.rows[tb.rows.length - 1]).display !== "table-row") continue;   // rows drawn as blocks, not columns
        let wrapped = null;
        for (const [t, tops] of lines) if (tops.size >= 2 && tb.contains(t) && t.parentElement.closest("td")) { wrapped = t; break; }
        if (wrapped) squeezed.push(lab(tb) + ": " + cols + " columns in " + Math.round(w) + " px, cell text wraps: \"" + wrapped.nodeValue.trim().slice(0, 40) + "\"");
      }
      // 5. a date or code split across two lines (2026-12-01, AB-1234, AB-12345)
      const splitTokens = [];
      for (const t of lines.keys()) {
        const re = /[A-Za-z0-9]+(?:[-/.][A-Za-z0-9]+)+/g;
        for (let m = re.exec(t.nodeValue); m; m = re.exec(t.nodeValue)) {
          if (!/[0-9]/.test(m[0]) || m[0].length > 32) continue;
          const rg = document.createRange(); rg.setStart(t, m.index); rg.setEnd(t, m.index + m[0].length);
          const tops = new Set([...(rg.getClientRects ? rg.getClientRects() : [])].filter((r) => r.width > 0.5).map((r) => Math.round(r.top)));
          if (tops.size > 1 && splitTokens.length < 8) splitTokens.push(lab(t.parentElement) + ": " + m[0]);
        }
      }
      // 6. something that sticks out of its panel
      const outside = [];
      for (const pn of document.querySelectorAll(".panel")) {
        if (!drawn(pn)) continue;
        const pr = pn.getBoundingClientRect();
        for (const e of pn.querySelectorAll("*")) {
          if (!drawn(e)) continue;
          let scroller = false;
          for (let p = e.parentElement; p && p !== pn; p = p.parentElement) { const o = getComputedStyle(p).overflowX || getComputedStyle(p).overflow; if (o === "auto" || o === "scroll" || o === "hidden" || o === "clip") { scroller = true; break; } }
          if (scroller) continue;
          const r = e.getBoundingClientRect();
          if ((r.width || r.height) && (r.right > pr.right + 1 || r.left < pr.left - 1) && outside.length < 8) outside.push(lab(e) + " in " + lab(pn));
        }
      }
      // ?focus=<id>: where that part sits on the page, so the checker can show it in the result picture
      const fid = new URLSearchParams(location.search).get("focus");
      let focus = null;
      if (fid) {
        const fe = document.getElementById(fid);
        if (fe) {
          const fr = fe.getBoundingClientRect();
          // where the result picture can start: a little above the part, never through a line of text
          // (pictures are 900 px tall; going more than 780 px above the part would leave the part out, so stop there)
          const want = Math.round(fr.top + sy) - 12, floor = Math.round(fr.top + sy) - 780;
          let safe = want;
          for (let moved = true, n = 0; moved && n < 200; n++) {
            moved = false;
            for (const f of frags) if (f.top < safe && safe < f.bottom) { safe = Math.floor(f.top) - 4; moved = true; }
          }
          if (safe < floor) safe = want;
          // the lines of text down the page, merged, so the checker can keep every picture edge off a line
          const bands = [];
          for (const f of frags.slice().sort((a, b) => a.top - b.top)) {
            const last = bands[bands.length - 1];
            // a band is the inside of the lines it holds: an edge at its first or last pixel cuts nothing
            const t0 = Math.ceil(f.top), t1 = Math.floor(f.bottom);
            if (t1 <= t0) continue;
            if (last && t0 < last[1]) last[1] = Math.max(last[1], t1);
            else bands.push([t0, t1]);
          }
          focus = { id: fid, shown: shown(fe), top: Math.round(fr.top + sy), height: Math.round(fr.height), safe_top: Math.max(0, safe), bands: bands.slice(0, 2000) };
        }
        else focus = { id: fid, shown: false, top: 0, height: 0, missing: true };
      }
      // boxes that let a wide table scroll sideways (Recall Check's evidence and batch tables): how wide the box and
      // its content are, and whether the content really moves when the box is scrolled
      const scrollBoxes = [];
      for (const b of document.querySelectorAll(".table-scroll")) {
        if (!drawn(b)) continue;
        const bcs = getComputedStyle(b), bo = bcs.overflowX || bcs.overflow;
        const cw = b.clientWidth, sw = b.scrollWidth;
        let moved = 0;
        if (sw > cw + 1) { const keep = b.scrollLeft; b.scrollLeft = 40; moved = b.scrollLeft; b.scrollLeft = keep; }
        scrollBoxes.push({ label: b.getAttribute("aria-label") || lab(b), id: b.id || null, overflow_x: bo, box_w: cw, content_w: sw,
          wider_than_box: sw > cw + 1, scrolls: moved > 0 });
      }
      const broken = [...document.images].filter((i) => shown(i) && i.complete && i.naturalWidth === 0 && i.getAttribute("src")).map((i) => i.getAttribute("src"));
      const out = {
        page: location.pathname, settled, viewport: [W, H], doc_width: document.documentElement.scrollWidth,
        doc_height: document.documentElement.scrollHeight, title: document.title,
        h1: (document.querySelector("h1") || {}).textContent || "", text_chars: text.length,
        requests: log.requests, failed_requests: log.failed, js_errors: log.errors, alerts, leftover_loading: leftover,
        bad_text: bad, cjk, ids, wider_than_window: wider.slice(0, 8), cut_text: cut.slice(0, 8),
        broken_images: broken, min_text_px: minFont, focus,
        scroll_boxes: scrollBoxes, framed: window !== window.top,
        overlap, input_cut: inputCut, squeezed, split_tokens: splitTokens, outside_panel: outside,
        scrolled_on_load: selfScrolls.slice(), scroll_y: Math.round(window.scrollY || 0),
      };
      const pre = document.createElement("pre");
      pre.id = "dk-measure"; pre.hidden = true; pre.textContent = JSON.stringify(out);
      document.body.append(pre);
    }
    let quiet = 0, ticks = 0;
    function tick() {
      ticks++;
      quiet = inflight === 0 ? quiet + 1 : 0;
      if ((quiet >= 6 && ticks >= 8) || ticks >= 120) report(quiet >= 6);
      else setTimeout(tick, 100);
    }
    window.addEventListener("load", () => setTimeout(tick, 100));
  }
})();
