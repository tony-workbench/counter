/* How one result was made, and what left this computer for it. Shared by every page that shows a tool's result:
   the chip ("Rule" or "Read by model, checked by rule"), its small panel, and one request drawn word for word.
   The rows come from GET /api/outbound (counter/core/outbound.py). Nothing here sends anything. */
(function () {
  "use strict";

  // the online version lives under a folder (pages/browser.js sets COUNTER_BASE); the server sets nothing
  const BASE = window.COUNTER_BASE || "";
  const place = (k, v) => ((k === "href" || k === "src") && /^\/(?!\/)/.test(v) ? BASE + v : v);

  function h(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") n.className = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : place(k, v));
    }
    for (const kid of kids.flat(3)) {
      if (kid === null || kid === undefined || kid === false) continue;
      n.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return n;
  }

  if (!document.querySelector("link[data-route]")) {
    const css = document.createElement("link");
    css.rel = "stylesheet"; css.href = BASE + "/assets/route.css"; css.setAttribute("data-route", "");
    document.head.append(css);
  }

  const TOOLS = {
    haggle: "Haggle", fineprint: "Fine Print", policybook: "Store Policy Book", returnby: "Return By", recallcheck: "Recall Check",
    deal: "The counter", quotedesk: "Quote Desk", shopdesk: "Shop Desk", slots: "Slots", scamcheck: "Scam Check", sourcecheck: "Source Check",
    photocheck: "Photo Check", billsplit: "Bill Split", subscriptions: "Subscriptions", memory: "Memory", listing: "Listing",
    captions: "Captions", pitch: "Pitch", testpack: "Test Pack",
  };
  const STATES = {
    sent: ["ok", "Answered"], no_answer: ["off", "No answer came back"], unusable_answer: ["warn", "Answer could not be used"],
    waiting: ["warn", "Waiting for your yes"], approved: ["info", "Yes given, not sent yet"], declined: ["off", "Not sent"],
  };
  const LONG = 320;          // longer than this, the words fold away behind one line

  function toolName(slug) { return TOOLS[slug] || String(slug || "").replace(/_/g, " "); }
  function count(n, one, many) { return n.toLocaleString("en-US") + " " + (n === 1 ? one : many); }
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  // "2026-12-31" (or a timestamp that starts with it) as "Dec 31, 2026": the day as written, never moved to another zone
  function day(iso) {
    const m = /^(\d{4})-(\d\d)-(\d\d)/.exec(String(iso || ""));
    return m && MONTHS[+m[2] - 1] ? MONTHS[+m[2] - 1] + " " + +m[3] + ", " + m[1] : String(iso || "");
  }
  // every ISO day inside a sentence, written the same way
  function days(text) { return String(text === null || text === undefined ? "" : text).replace(/\b\d{4}-\d\d-\d\d(?:T[\d:.]+(?:Z|[+-]\d\d:\d\d)?)?/g, (d) => day(d)); }

  function words(title, text) {
    const pre = h("pre", { class: "req-words", tabindex: "0", "aria-label": title }, text);
    if (text.length <= LONG && text.split("\n").length <= 8) return h("div", { class: "req-part" }, h("span", { class: "req-what" }, title), pre);
    return h("details", { class: "req-part" }, h("summary", {}, title + ", " + count(text.length, "character", "characters")), pre);
  }

  function attachment(a) {
    if (a.kind === "photo") return "Photo, " + count(a.bytes || 0, "byte", "bytes") + ", digest " + String(a.digest || "").slice(0, 23) + "\u2026";
    if (a.kind === "text" && a.kept === false) return count(a.characters || 0, "character", "characters") + ", not kept: this tool stores nothing you paste";
    return String(a.kind || "attachment");
  }

  /* r: one row of GET /api/outbound. extra: what the page adds under it (buttons, the result). */
  function request(r, extra) {
    const [tone, said] = STATES[r.state] || ["info", r.state];
    const web = r.kind === "web";
    const stored = r.kind === "recorded_reply", unsent = r.state === "waiting" || r.state === "approved" || r.state === "declined";
    const kept = !(r.attachments || []).some((a) => a.kind === "text" && a.kept === false);
    // the list is in order, newest first: the tool and how long it took are enough, no date and no clock time
    const facts = [toolName(r.tool), web ? "web look-up" : null, typeof r.ms === "number" ? r.ms.toLocaleString("en-US") + " ms" : null].filter(Boolean);
    return h("li", { class: "req state-" + r.state },
      h("div", { class: "req-head" },
        h("strong", { class: "req-to" }, (stored ? "Answered here from " : unsent ? "Would go to " : "Went to ") + String(r.sent_to || "").replace(/\s*\([^)]*\)\s*$/, "")),
        r.state === "waiting" ? null : h("span", { class: "badge " + tone }, said)),
      h("p", { class: "req-facts" }, facts.join(" \u00b7 ")),
      words(unsent ? "Exact words that would be sent" : "Exact words sent", r.sent || ""),
      (r.attachments || []).length ? h("ul", { class: "req-with" }, r.attachments.map((a) => h("li", {}, attachment(a)))) : null,
      r.reply ? words("Reply", r.reply) : r.state === "sent" && !kept ? h("p", { class: "req-facts" }, "Reply not kept: this tool stores nothing you paste") : null,
      extra || null);
  }

  /* o.facts: short facts of the result (the rules' version), drawn small at the end of the panel; the result's id is
     behind a "Copy result id" button there, and no date is shown. o.more: what else of the answer belongs behind the chip and not on the page.
     o.route: the live answer's route, when there is one. o.resultId and o.load(resultId) -> Promise of the listing:
     the stored rows of that result (or o.rows, when the page has them already). o.hood: address of the page that lists everything. The rule-made answer is on the
     page before this is asked for; a reader's part only adds to the chip. */
  // the result's id is for a support request or the command line: one button copies it, the page never prints it
  function copyId(id) {
    const b = h("button", { type: "button", class: "link small" }, "Copy result id");
    b.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(String(id)); b.textContent = "Result id copied"; }
      catch (e) { b.textContent = "Could not copy the result id"; }
    });
    return h("p", { class: "req-facts" }, b);
  }
  function chip(o) {
    const route = o.route || null, hood = o.hood || "/under-the-hood/";
    const label = h("span", {}), panel = h("div", { class: "route-panel" });
    // the summary is the 44 px target; the pill inside it is what is drawn
    const box = h("details", { class: "route" }, h("summary", { "aria-label": "How this answer was made" }, h("span", { class: "pill" }, label)), panel);
    let rows = o.rows || (route && !route.requests_sent ? [] : null), asked = false, failed = false;

    function draw() {
      // a web look-up fetches a public page for a rule: only a reader's row makes the answer "read by model"
      const read = rows ? rows.filter((r) => r.kind !== "web") : [], web = rows ? rows.length - read.length : 0;
      const model = rows && rows.length ? read.length > 0 : !!(route && route.by === "reader_checked_by_rules");
      const ms = route && typeof route.ms === "number" ? route.ms
        : rows && rows.length && rows.every((r) => typeof r.ms === "number") ? rows.reduce((a, r) => a + r.ms, 0) : null;
      const waits = route ? route.waiting_for_your_yes || 0 : 0;
      box.classList.toggle("model", model);
      label.textContent = (model ? "Read by model, checked by rule" : "Rule") +
        (waits ? " \u00b7 " + count(waits, "request waits", "requests wait") + " for your yes" : "");
      box.querySelector("summary").setAttribute("aria-label", "How this answer was made: " + label.textContent);
      panel.replaceChildren(
        h("p", {}, h("strong", {}, "Why this route"), " ", model
          ? "The rules could not place part of the text, so a reader was asked and its reading was checked by the rules."
          : "The rules settled it alone."),
        ...(waits ? [h("p", { class: "route-waits" }, count(waits, "request waits", "requests wait") + " for your yes. Say yes ",
          h("a", { href: hood }, "under the hood"), ", then run this step again.")] : []),
        h("p", {}, h("strong", {}, "What was sent"), " ",
          rows === null ? (failed ? "The list could not be read." : "Looking\u2026") : !rows.length ? "Nothing was sent"
            : [read.length ? count(read.length, "request to a reader", "requests to a reader") : null, web ? count(web, "web look-up", "web look-ups") : null].filter(Boolean).join(", ")),
        ...(rows && rows.length ? [h("ul", { class: "reqs" }, rows.map((r) => request(r)))] : []),
        ...(rows && rows.length ? [h("p", {}, h("a", { href: hood }, "Everything that left this computer"))] : []),
        ...(o.more ? [].concat(o.more).filter(Boolean) : []),
        ...(ms === null && !(o.facts || []).length ? [] : [h("p", { class: "req-facts" },
          [ms === null ? null : "Took " + ms.toLocaleString("en-US") + " ms", ...(o.facts || [])].filter(Boolean).join(" \u00b7 "))]),
        ...(o.resultId ? [copyId(o.resultId)] : []));
    }
    async function ask() {
      if (asked || rows !== null || !o.load || !o.resultId) return;
      asked = true;
      try { rows = ((await o.load(o.resultId)).requests || []).filter((r) => r.state !== "waiting" && r.state !== "declined" && r.state !== "approved"); }
      catch (e) { failed = true; }
      draw();
    }
    box.addEventListener("toggle", () => { if (box.open) ask(); });
    draw();
    if (!route) ask();                    // a stored result does not carry its route: its rows say whether a reader took part
    else if (rows === null && (!o.load || !o.resultId)) { failed = true; draw(); }
    return box;
  }

  // ------------------------------------------------------------------ two readings that disagree, as two buttons
  function short(text) { text = String(text); return text.length > 120 ? text.slice(0, 117) + "\u2026" : text; }
  function said(v) {
    if (v === null || v === undefined || v === "") return "nothing";
    if (Array.isArray(v)) return v.length ? v.map((x) => (x && typeof x === "object" ? x.name || x.item || JSON.stringify(x) : String(x))).join(", ") : "nothing";
    return typeof v === "object" ? JSON.stringify(v) : String(v);
  }
  /* c: one choice, {value, send}. The reading in a person's words: an amount, a name, the lines of a bill, or the
     values of the fields the two readings differ on. */
  // An amount among the readings is in a currency's smallest unit. It is written the way the question beside it
  // writes it: the question (m.ask) carries the server's own words for both readings, and assets/app.js has the same
  // table of currencies, so the one that appears there is the one meant.
  function amountIn(minor, m, currency) {
    const fmt = window.DK && DK.fmt;
    if (!fmt) return String(minor);
    const all = Object.keys(DK.MINOR_DIGITS), ask = String((m && m.ask) || "");
    const cur = (currency && all.includes(currency) && currency) || all.find((c) => ask.includes(fmt(minor, c)));
    return cur ? fmt(minor, cur) : String(minor);
  }
  function readingLabel(c, m) {
    const v = c.value, fix = c.send && Array.isArray(c.send.fixes) ? c.send.fixes[0] : null;
    if (v === null || v === undefined || v === "") return "None printed";
    if (typeof v === "number") return fix && fix.amount_minor !== undefined ? amountIn(v, m) : String(v);
    if (typeof v !== "object") return short(v);
    if (Array.isArray(v.lines)) {
      const total = v.total_minor !== undefined ? amountIn(v.total_minor, m, v.currency) : v.total;
      return short(count(v.lines.length, "line", "lines") + ": " + v.lines.map((l) => l.item || "no name").join(", ")) + (total !== undefined ? " \u00b7 total " + total : "");
    }
    const parts = Object.entries(v);
    if (parts.length === 1) return short(said(parts[0][1]));
    return short(parts.map(([k, x]) => k.replace(/^.*[.\]]/, "").replace(/_/g, " ") + ": " + said(x)).join("; "));
  }
  /* m: one entry of a result's `missing`, or one of an agent's `questions`, that carries `choices`. pick(send) sends the
     same request again with that reading's fields; without it (a stored result) the readings are shown, not pressable. */
  function readings(m, pick) {
    const list = m && Array.isArray(m.choices) ? m.choices : [];
    if (!list.length) return null;
    return h("div", { class: "readings", role: "group", "aria-label": "Two readings disagree" },
      h("p", { class: "readings-ask" }, "Two readings disagree. Which is right?"),
      h("div", { class: "btnrow" }, list.map((c) => (pick && c.send
        ? h("button", { type: "button", class: "secondary reading", onclick: () => pick(c.send) }, readingLabel(c, m))
        : h("span", { class: "reading" }, readingLabel(c, m))))));
  }
  // the same request with one reading's fields added: fixes add up over several questions, anything else replaces
  function withReading(body, send) {
    const out = Object.assign({}, body, send);
    if (Array.isArray(body.fixes) && Array.isArray(send.fixes)) out.fixes = body.fixes.concat(send.fixes);
    if (send.shows) delete out.photo_base64;            // the reading picked is typed values: the photo is not read again
    return out;
  }

  window.CounterRoute = { chip, request, toolName, count, day, days, STATES, readings, readingLabel, withReading };
})();
