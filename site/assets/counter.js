/* The two-sided purchase: how one message of a deal is drawn (shared by the home page and the live page),
   and the home page's step-by-step play of the recorded purchase in /replay/purchase.json. */
(function () {
  "use strict";

  // ------------------------------------------------------------------ small helpers
  // the online version lives under a folder (pages/browser.js sets COUNTER_BASE); the server sets nothing
  const BASE = window.COUNTER_BASE || "";
  const place = (k, v) => ((k === "href" || k === "src") && /^\/(?!\/)/.test(v) ? BASE + v : v);
  function h(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") n.className = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else if (k === "href" && !/^(\/|#|https?:|blob:)/i.test(String(v))) n.setAttribute(k, "#");   // a link from stored data never runs script
      else n.setAttribute(k, v === true ? "" : place(k, v));
    }
    for (const kid of kids.flat(3)) {
      if (kid === null || kid === undefined || kid === false) continue;
      n.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return n;
  }
  function fill(parent, ...kids) {
    parent.replaceChildren(...kids.flat(3).filter((k) => k !== null && k !== undefined && k !== false));
    return parent;
  }
  const ICONS = {
    person: '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4.4 3.6-7 8-7s8 2.6 8 7"/>',
    agent: '<rect x="5" y="8" width="14" height="11" rx="3"/><path d="M12 8V4"/><circle cx="12" cy="3.5" r="1"/><path d="M9.5 13v1.5M14.5 13v1.5"/>',
    lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    hidden: '<path d="M3 3l18 18"/><path d="M10.6 6.2A9.7 9.7 0 0 1 12 6c5 0 8.5 4 9.5 6a13 13 0 0 1-2.7 3.4M6.3 7.7A13 13 0 0 0 2.5 12c1 2 4.5 6 9.5 6 1.3 0 2.5-.3 3.6-.7"/>',
    check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  };
  function icon(name) {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("class", "ico");
    s.setAttribute("aria-hidden", "true");
    s.setAttribute("focusable", "false");
    s.innerHTML = ICONS[name];
    return s;
  }
  // an amount in its currency's smallest unit, written the way the server writes it (assets/app.js has the table)
  function money(minor, currency) { return DK.fmt(minor, currency || "USD"); }
  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  // "2026-12-15T09:00:00-05:00" is the shop's own wall clock: shown as written there, never moved to another zone.
  // A time is said as the weekday and the part of the day ("Tue morning"), never as a clock time.
  function when(local) {
    const m = /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)/.exec(local || "");
    if (!m) return local || "";
    const day = DAYS[new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).getUTCDay()], at = +m[4] * 60 + +m[5];
    return day + " " + (at < 11 * 60 ? "morning" : at < 13 * 60 ? "midday" : at < 17 * 60 ? "afternoon" : "evening");
  }
  // the names of several times offered together: two in the same part of a day are told apart as first and second
  const NTH = ["first", "second", "third", "fourth", "fifth"];
  function whens(list) {
    const names = list.map((s) => when(s.local_start)), seen = {};
    return names.map((n) => {
      if (names.filter((x) => x === n).length < 2) return n;
      seen[n] = (seen[n] || 0) + 1;
      return n + ", " + (NTH[seen[n] - 1] || "no. " + seen[n]);
    });
  }
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  // a day that is a tool's answer (the last day to return, the day a policy starts) is written "Dec 31, 2026"
  function days(text) {
    return String(text === null || text === undefined ? "" : text).replace(/\b(\d{4})-(\d\d)-(\d\d)(?:T[\d:.]+(?:Z|[+-]\d\d:\d\d)?)?/g,
      (all, y, mo, d) => (MONTHS[+mo - 1] ? MONTHS[+mo - 1] + " " + +d + ", " + y : all));
  }
  // the recording replaces every random id by "<id 7>"; a reader needs no more than a short mark
  function plain(text) { return days(String(text || "").replace(/<id (\d+)>/g, "no. $1")); }
  // a sentence starts with a capital; "The buyer", "The owner" and "The shop" inside one do not
  function sentence(text) {
    const s = String(text || "").trim().replace(/([a-z,;:] )The (buyer|owner|shop)\b/g, "$1the $2");
    return s.charAt(0).toUpperCase() + s.slice(1);
  }

  // ------------------------------------------------------------------ one message of a deal
  const LABEL = {
    ask: "Question", answer: "Answer", quote_request: "Quote request", quote: "Quote", counter_offer: "Counter-offer", accept: "Yes",
    order: "Order", slot_offer: "Times offered", slot_pick: "Time picked", slot_confirm: "Booked", invoice: "Invoice",
    return_request: "Return request", return_answer: "Return answer", policy: "Policy", notice: "Safety notice",
  };
  function quoteLines(text) {
    const rows = [], extra = [];
    for (const line of String(text || "").split("\n")) {
      const item = /^\d+\.\s+(.+?):\s+(.+?)\s+=\s+(\S+)$/.exec(line);
      if (item) { rows.push([item[1], item[2], item[3]]); continue; }
      const sum = /^(Agreed discount|Discount[^:]*|Tax[^:]*):\s+(-?[^\d\s-]?[\d.,]+(?: [A-Z]{3})?)$/.exec(line);   // any currency the server writes
      if (sum && /[1-9]/.test(sum[2])) extra.push([sum[1], sum[2]]);
    }
    return { rows, extra };
  }
  function priced(f) {
    const { rows, extra } = quoteLines(f.text);
    if (!rows.length) return null;
    return h("table", { class: "lines" },
      h("tbody", {}, rows.map(([name, how, amount]) => h("tr", {}, h("th", { scope: "row" }, name), h("td", { class: "how" }, how), h("td", { class: "amt" }, amount))),
        extra.map(([name, amount]) => h("tr", { class: "sum" }, h("th", { scope: "row", colspan: "2" }, name), h("td", { class: "amt" }, amount)))));
  }
  function slotChip(s, picked) { return h("span", { class: "slot" + (picked ? " picked" : "") }, s.said || when(s.local_start)); }

  /* m: {seq, from, kind, fields}. ctx.slots: slot_ref -> slot, filled from the offers seen so far. ctx.person: who of
     the two people put this message there, when a person and not an agent did. */
  function message(m, ctx) {
    const f = m.fields || {}, c = ctx || {}, slots = c.slots || {};
    let label = LABEL[m.kind] || m.kind.replace(/_/g, " "), big = null, body = null;
    if (m.kind === "quote") {
      label += " v" + f.version;
      big = money(f.total_minor, f.currency);
      body = priced(f);
    } else if (m.kind === "counter_offer") {
      big = money(f.offer_total_minor, f.currency);
    } else if (m.kind === "accept" || m.kind === "order") {
      big = money(f.total_minor, f.currency);
    } else if (m.kind === "invoice") {
      label += " " + f.invoice_ref;
      big = money(f.total_minor, f.currency);
      body = priced(f);
    } else if (m.kind === "slot_offer") {
      const said = whens(f.slots || []);
      (f.slots || []).forEach((s, i) => { slots[s.slot_ref] = Object.assign({}, s, { said: said[i] }); });
      body = h("div", { class: "slots" }, (f.slots || []).map((s) => slotChip(slots[s.slot_ref])));
    } else if (m.kind === "slot_pick") {
      body = h("div", { class: "slots" }, slots[f.slot_ref] ? slotChip(slots[f.slot_ref], true) : h("span", { class: "slot picked" }, "one of the offered times"));
    } else if (m.kind === "slot_confirm") {
      body = h("div", { class: "slots" }, slotChip(Object.values(slots).find((s) => s.local_start === f.local_start) || f, true));
    } else if (m.kind === "quote_request" && f.lines) {
      body = h("p", { class: "text" }, f.lines.map((ln) => ln.quantity + " \u00d7 " + ln.item).join(", "));
    } else if (m.kind === "return_request") {
      body = h("p", { class: "text" }, h("strong", {}, f.item), " \u00b7 ", f.reason);
    } else if (f.text) {
      body = h("p", { class: "text" }, (m.kind === "policy" || m.kind === "return_answer" || m.kind === "notice" ? plain(f.text) : String(f.text).replace(/<id (\d+)>/g, "no. $1")).replace(/\s*\[R-[^\]]+\]/g, ""));
    }
    const approved = f.sentences || [];     // the sentence itself is the message; its key in the owner's list is not shown
    return h("li", { class: "msg from-" + m.from + " kind-" + m.kind, "data-seq": m.seq },
      h("div", { class: "head" },
        h("span", { class: "who" }, m.from === "buyer" ? "Buyer" : "Shop"),
        h("span", { class: "label" }, label),
        big ? h("span", { class: "big" }, big) : null),
      body,
      approved.length ? h("p", { class: "tag" }, icon("check"), approved.length === 1 ? "A sentence the owner approved" : approved.length + " sentences the owner approved") : null,
      c.person ? h("p", { class: "by" }, icon("person"), c.person) : null);
  }

  // one API call: answered by the server, or online by the program running in this browser (COUNTER_FETCH)
  const ask = window.COUNTER_FETCH || ((path, opts) => fetch(path, opts));

  window.Counter = { h, fill, icon, money, when, whens, days, plain, sentence, message, LABEL, ask };

  // the same header, coloured top and drawing as every other page (assets/app.js)
  if (window.DK && !document.querySelector("header.top")) DK.header(document.body.classList.contains("live") ? "live" : "home");

  // ------------------------------------------------------------------ the recorded purchase on the home page
  const root = document.getElementById("replay");
  if (!root) return;

  const STAGES = [
    ["asked", ["ask", "quote_request"]], ["quoted", ["quote"]], ["countered", ["counter_offer"]], ["agreed", ["accept"]],
    ["ordered", ["order"]], ["scheduled", ["slot_confirm"]], ["invoiced", ["invoice"]], ["return asked", ["return_request"]],
  ];
  const TOOL = { haggle: "Haggle", returnby: "Return By", fineprint: "Fine Print", policybook: "Store Policy Book" };
  const DESK = { answer: "Shop Desk", return_answer: "Shop Desk", quote: "Quote Desk", order: "Quote Desk", slot_offer: "Slots", slot_confirm: "Slots" };
  const still = window.matchMedia("(prefers-reduced-motion: reduce)");
  const $ = (id) => document.getElementById(id);
  let rec = null, at = 0, timer = null, stageAt = [], auto = null;

  function budgetBar(total, budget, over, cur) {
    const top = Math.max(total, budget) * 1.06;
    return h("div", { class: "meter" + (over ? " over" : ""), role: "img",
      "aria-label": money(total, cur) + (over ? " is over the " : " is within the ") + money(budget, cur) + " budget" },
      h("span", { class: "fill", style: "width:" + (100 * total / top).toFixed(1) + "%" }),
      h("span", { class: "limit", style: "left:" + (100 * budget / top).toFixed(1) + "%" }));
  }

  // what one side's agent looked at on its own side in this step; nothing here is on the deal
  function checksFor(frame, upto) {
    const a = frame.agent || {}, out = [];
    const sent = Object.fromEntries(frame.messages.map((m) => [m.seq, m]));
    const earlier = new Set(rec.frames.slice(0, upto).flatMap((fr) => ((fr.agent || {}).checked || []).map((c) => c.result_id)));
    for (const c of a.checked || []) {
      if (earlier.has(c.result_id)) continue;            // each check is shown in the step that made it
      if (c.tool === "haggle") {
        const quote = [...rec.frames.slice(0, upto + 1)].reverse().flatMap((fr) => [...fr.messages].reverse()).find((m) => m.kind === "quote");
        // the budget as typed ("$105.00"), read in its own currency
        const typed = DK.amount(rec.purchase_order.budget, rec.purchase_order.currency) || { minor: 0, currency: rec.purchase_order.currency };
        const budget = typed.minor, cur = typed.currency, over = c.status === "blocked";
        const counter = frame.messages.find((m) => m.kind === "counter_offer");
        out.push(h("li", { class: "check" }, h("span", { class: "tool" }, TOOL.haggle),
          quote ? budgetBar(quote.fields.total_minor, budget, over, cur) : null,
          h("span", { class: "found" }, quote ? money(quote.fields.total_minor, quote.fields.currency) : "", over ? " is over " : " is within ", money(budget, cur),
            counter ? [" \u2192 counter-offer ", money(counter.fields.offer_total_minor, counter.fields.currency || cur)] : null)));
      } else {
        out.push(h("li", { class: "check" }, h("span", { class: "tool" }, TOOL[c.tool] || c.tool),
          h("span", { class: "found" }, "Checked the order: " + plain(c.summary))));
      }
    }
    for (const d of a.did || []) {
      if (frame.who !== "shop") continue;                 // the buyer's sends are explained by its check above
      const m = sent[d.seq] || { fields: {} };
      let why = plain(d.why);
      if (/^Estimate for/.test(why)) {
        const card = /Rate card: version (\S+)/.exec(m.fields.text || "");
        why = "priced from price sheet" + (card ? " v" + card[1] : "");
      } else if (/^\d+ of \d+ answered$/.test(why)) {
        const n = (m.fields.sentences || []).length;
        if (!n) continue;
        why = n === 1 ? "answered with one sentence the owner approved, word for word" : "answered with " + n + " sentences the owner approved, word for word";
      }
      out.push(h("li", { class: "check" }, h("span", { class: "tool" }, DESK[d.kind] || "Agent"), h("span", { class: "found" }, sentence(why))));
    }
    for (const n of a.needs_you || []) {
      if (n.what === "nothing" || n.what === "read") out.push(h("li", { class: "check" }, h("span", { class: "found" }, sentence(plain(n.why)))));
    }
    return out;
  }

  function decisionFor(frame, side) {
    if (frame.who !== side) return null;
    const a = frame.agent || {};
    if (frame.person) return null;                      // the message itself carries the person's mark
    const ask = (a.needs_you || []).find((n) => n.what === "approve" || n.what === "pick_slot");
    if (ask) {
      // the words are one piece beside the mark: loose in the row, the amount would stand apart as a column of its own
      return h("p", { class: "stamp wait" }, icon("person"), h("span", {},
        ask.what === "approve" ? ["Waits for the buyer's yes to ", h("span", { class: "nowrap" }, money(ask.total_minor, ask.currency))] : "Waits for the buyer to pick a time"));
    }
    if ((a.needs_owner || []).length) return h("p", { class: "stamp wait" }, icon("person"), h("span", {}, "Waits for the owner: only the owner approves a return"));
    return null;
  }

  function show(i, moving) {
    at = Math.max(0, Math.min(rec.frames.length - 1, i));
    const frame = rec.frames[at], slots = {}, thread = $("thread");
    const items = [];
    rec.frames.slice(0, at + 1).forEach((fr, k) => {
      for (const m of fr.messages) {
        const li = message(m, { slots, person: fr.person });
        if (k === at) li.classList.add("now", ...(moving && !still.matches ? ["enter"] : []));
        items.push(li);
      }
    });
    fill(thread, items.length ? items : h("li", { class: "quiet" }, "Nothing sent yet"));
    thread.scrollTop = thread.scrollHeight;
    for (const side of ["buyer", "shop"]) {
      const el = $("side-" + side), active = frame.who === side;
      el.classList.toggle("active", active);
      el.querySelector(".actor.person").classList.toggle("lit", active && !!frame.person);
      el.querySelector(".actor.agent").classList.toggle("lit", active && !frame.person);
      fill($(side + "-checks"), active ? checksFor(frame, at) : []);
      fill($(side + "-decision"), decisionFor(frame, side));
    }
    $("step").textContent = frame.title;
    if (!auto) $("count").textContent = "Step " + frame.n + " of " + rec.frames.length;   // the run on opening is for the eye: a screen reader stays on the finished purchase
    let current = -1;
    stageAt.forEach((f, s) => { if (f !== null && f <= at) current = s; });
    $("stages").querySelectorAll("button").forEach((b, s) => {
      b.classList.toggle("done", stageAt[s] !== null && stageAt[s] <= at);
      if (s === current) b.setAttribute("aria-current", "step"); else b.removeAttribute("aria-current");
    });
    if (!timer) $("play").textContent = at >= rec.frames.length - 1 ? "Play it step by step" : "Play";
    $("back").disabled = at === 0;
    $("next").disabled = at === rec.frames.length - 1;
  }

  function pause() {
    clearTimeout(timer);
    timer = null;
    $("play").textContent = at >= rec.frames.length - 1 ? "Play it step by step" : "Play";
    $("play").setAttribute("aria-pressed", "false");
    $("step").setAttribute("aria-live", "polite");
  }
  function tick() {
    if (at >= rec.frames.length - 1) return pause();
    show(at + 1, true);
    timer = setTimeout(tick, rec.frames[at].person ? 3200 : 2300);
  }
  function play() {
    if (at >= rec.frames.length - 1) show(0, false);
    $("play").textContent = "Pause";
    $("play").setAttribute("aria-pressed", "true");
    $("step").setAttribute("aria-live", "off");          // while it plays by itself a screen reader is not interrupted at every step
    timer = setTimeout(tick, 1800);
  }
  function go(i) { pause(); show(i, true); }

  function build() {
    stageAt = STAGES.map(([, kinds]) => {
      const k = rec.frames.findIndex((fr) => fr.messages.some((m) => kinds.includes(m.kind)));
      return k < 0 ? null : k;
    });
    fill($("stages"), STAGES.map(([name], s) => h("li", {},
      h("button", { type: "button", disabled: stageAt[s] === null, onclick: () => go(stageAt[s]) }, h("span", { class: "dot" }), h("span", { class: "name" }, name)))));
    const sheet = rec.price_sheet || { items: [] };
    fill($("buyer-facts"), h("li", {}, "Budget ", h("strong", {}, rec.purchase_order.budget)));
    fill($("shop-facts"), h("li", {}, "Price sheet, ", sheet.items.length, " lines"),
      sheet.items.some((it) => it.floor_minor !== undefined) ? h("li", {}, "Lowest price for each line") : null,
      h("li", {}, (rec.approved_sentences || []).length, " approved sentences"));
    fill($("shop-blind"), icon("hidden"), "Sees " + rec.buyer_checks_the_shop_can_see + " of the buyer's " + rec.buyer_checks + " checks");
    fill($("source"), "Recorded from one real run with ", h("span", { class: "nowrap" }, rec.model), ". It plays here with no key and no network.");
    $("back").addEventListener("click", () => go(at - 1));
    $("next").addEventListener("click", () => go(at + 1));
    $("play").addEventListener("click", () => (timer ? pause() : play()));
    document.addEventListener("keydown", (ev) => {
      if (ev.altKey || ev.ctrlKey || ev.metaKey || /^(input|textarea|select)$/i.test(ev.target.tagName)) return;
      if (ev.key === "ArrowRight") { ev.preventDefault(); go(at + 1); }
      else if (ev.key === "ArrowLeft") { ev.preventDefault(); go(at - 1); }
    });
    // what the purchase came to, from the recording itself: the invoice (else the accepted total), the first quote, the budget
    const sentAll = rec.frames.flatMap((fr) => fr.messages), find = (k) => [...sentAll].reverse().find((m) => m.kind === k);
    const end = find("invoice") || find("order") || find("accept"), first = sentAll.find((m) => m.kind === "quote");
    const yeses = rec.frames.filter((fr) => fr.person).length;
    fill($("outcome"), end ? [h("span", { class: "how" }, end.kind === "invoice" ? "Bought for" : "Agreed at"), h("strong", {}, money(end.fields.total_minor, end.fields.currency)),
      h("span", {}, yeses + (yeses === 1 ? " decision" : " decisions") + " made by people")] : []);
    root.classList.add("ready");
    show(rec.frames.length - 1, false);       // the finished purchase is what the page rests on
    if (!still.matches) runOnce();
  }

  // On opening, when motion is allowed, the whole purchase runs once by itself in about six seconds and rests on the
  // finished state. Any key, click, touch or wheel ends the run there at once. "Play it step by step" is the slow walk.
  const STOPS = ["keydown", "pointerdown", "wheel", "touchstart"];
  function endRun() {
    if (!auto) return;
    clearTimeout(auto.timer);
    for (const k of STOPS) window.removeEventListener(k, endRun, true);
    auto = null;
    $("step").setAttribute("aria-live", "polite");
    show(rec.frames.length - 1, false);
  }
  function runOnce() {
    const last = rec.frames.length - 1, each = Math.max(120, Math.round(6000 / (last + 1)));
    auto = { timer: null };
    $("step").setAttribute("aria-live", "off");
    for (const k of STOPS) window.addEventListener(k, endRun, { capture: true, passive: true });
    show(0, true);
    (function step() {
      auto.timer = setTimeout(() => {
        if (!auto) return;
        if (at >= last - 1) return endRun();
        show(at + 1, true);
        step();
      }, each);
    })();
  }

  fetch(BASE + "/replay/purchase.json").then((r) => { if (!r.ok) throw new Error(String(r.status)); return r.json(); })
    .then((doc) => {
      if (doc.format !== "counter-recording/1") throw new Error("unknown recording format");
      rec = doc;
      build();
    })
    .catch(() => { $("step").textContent = "The recorded purchase did not load. Reload the page."; });
})();
