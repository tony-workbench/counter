/* Both sides of one real deal in one browser. Each panel is its own workspace with its own token; everything goes
   through the same routes any other client uses, and no model is needed: the buyer asks in lines of item and quantity,
   and the shop's tools answer from the price sheet, the approved sentences and the crew's hours typed in on this page.
   When the server has a reader switched on (GET /api/reader), the buyer may ask in their own words instead. Every
   check carries its chip (assets/route.js): made by rule, or read by a model and checked by rule. */
(function () {
  "use strict";
  const { h, fill, icon, money, whens, days, sentence, message } = Counter;
  const $ = (id) => document.getElementById(id);
  const KEY = { buyer: "counter.live.buyer", shop: "counter.live.shop", state: "counter.live.state" };
  const toolName = CounterRoute.toolName;
  const phone = window.matchMedia("(max-width: 820px)");

  // ------------------------------------------------------------------ what this page remembers between visits
  let S = {};
  try { S = JSON.parse(localStorage.getItem(KEY.state) || "{}") || {}; } catch (e) { S = {}; }
  function keep() { localStorage.setItem(KEY.state, JSON.stringify(S)); }
  const threads = { buyer: null, shop: null };
  const sent = { buyer: null, shop: null };          // what each workspace sent off this computer (GET /api/outbound)
  let view = "buyer", busy = false, reader = { on: false }, more = null;

  // ------------------------------------------------------------------ the two workspaces
  const checked = {};
  async function raw(token, method, path, body, purpose) {
    const opts = { method, headers: { "Content-Type": "application/json" } };
    if (token) opts.headers.Authorization = "Bearer " + token;
    if (purpose) opts.headers["X-Purpose"] = purpose;
    if (method === "GET" && body) path += "?" + new URLSearchParams(body).toString();
    else if (body !== undefined) opts.body = JSON.stringify(body);
    let res;
    try { res = await Counter.ask("/api" + path, opts); } catch (e) { throw new Error("Could not reach the service."); }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) { const err = new Error(data.message || "Request failed: " + res.status); err.status = res.status; throw err; }
    return data;
  }
  async function token(side) {
    let t = localStorage.getItem(KEY[side]);
    if (t && !checked[side]) {
      try { await raw(t, "GET", "/session"); } catch (e) { if (e.status === 401 || e.status === 403) t = null; }
    }
    if (!t) {
      t = (await raw(null, "POST", "/session/anonymous", {})).token;
      localStorage.setItem(KEY[side], t);
      if (S.deal_id || S.code) { S = {}; keep(); }        // a new workspace knows nothing of an older deal
    }
    checked[side] = true;
    return t;
  }
  async function call(side, method, path, body, purpose) { return raw(await token(side), method, path, body, purpose); }

  // ------------------------------------------------------------------ the example shop: typed in here, sent like any owner's own
  const today = new Date();
  function day(plus) {
    const d = new Date(today.getFullYear(), today.getMonth(), today.getDate() + plus);
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  }
  const EXAMPLE = {
    store: "Bright Home Cleaning (example)",
    items: [["room clean", "room", "$40.00", "$35.00"], ["oven clean", "oven", "$30.00", "$25.00"], ["window wash", "window", "$12.00", "$10.00"]],
    tax: "8.25",
    // [key in the shop's own list, words that call for it, the sentence, what the page calls it]
    rules: [
      ["R-hours", ["open", "hours", "saturday"], "We work Monday to Saturday, 8am to 6pm.", "About opening hours"],
      ["R-redo", ["return", "redo", "unhappy"], "If a room is not clean, tell us within 2 days and we clean it again at no charge.", "About putting work right"],
      ["R-cancel", ["cancel", "reschedule"], "You can cancel or move a booking up to 24 hours before it at no charge.", "About cancelling"]],
    crew: "Crew A",
  };
  // A price sheet has one currency: the one its first price names with a symbol or a code ("\u00a54000", "40 EUR"),
  // dollars when none does. Every price is then read in that currency's own decimals (assets/app.js): yen have none.
  function sheetCurrency(prices) {
    for (const p of prices) {
      const named = /[$\u20ac\u00a3\u00a5]|[A-Za-z]{3}/.test(p) ? DK.amount(p) : null;
      if (named) return named.currency;
    }
    return "USD";
  }
  function minor(text, currency) {
    const a = DK.amount(text, currency);
    if (!a || a.currency !== currency) throw new Error(String(text).trim() ? "\u201c" + String(text).trim() + "\u201d is not a price in " + currency + "." : "A price is missing on the price sheet.");
    return a.minor;
  }
  function zone() { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; } catch (e) { return "UTC"; } }

  async function setUpShop(form) {
    const store = form.store.value.trim() || EXAMPLE.store;
    const lines = EXAMPLE.items.map(([, unit], i) => ({ name: form["item" + i].value.trim(), unit, price: form["price" + i].value.trim(), floor: form["floor" + i].value })).filter((it) => it.name);
    const currency = sheetCurrency(lines.map((it) => it.price));
    const items = lines.map((it) => ({ name: it.name, unit: it.unit, unit_price: DK.plainAmount(minor(it.price, currency), currency), floor_minor: minor(it.floor, currency) }));
    await call("shop", "POST", "/quotedesk/pricesheet", { currency, tax_percent: form.tax.value.trim(), effective_from: day(0), items }, "save_price_sheet");
    await call("shop", "POST", "/shopdesk/rules", { store, channel: "counter", rules: EXAMPLE.rules.map(([id, keywords], i) =>
      ({ id, keywords, answer: form["rule" + i].value.trim(), effective_from: day(0) })).filter((r) => r.answer) }, "publish_shop_rules");
    const open = [["09:00", "17:00"]];
    await call("shop", "POST", "/slots/resources", { name: EXAMPLE.crew, zone: zone(), slot_minutes: 120, buffer_minutes: 30,
      hours: { mon: open, tue: open, wed: open, thu: open, fri: open, sat: open, sun: open } }, "set_slot_resource");
    const counter = await call("shop", "POST", "/deal/counters/open", { title: store }, "open_counter");
    S = { store, code: counter.code, items: items.map((it) => it.name), currency };
    keep();
  }

  // ------------------------------------------------------------------ the buyer's side
  function purchaseOrder() {
    // the budget's own symbol or code names its currency; a bare number is in the currency of the shop's price sheet
    const typed = DK.amount(S.budget, S.currency || "USD");
    if (!typed) throw new Error("\u201c" + S.budget + "\u201d is not an amount. Write the budget like " + DK.fmt(10500, S.currency || "USD") + ".");
    return { po_id: "po-live", title: S.subject || "Purchase", currency: typed.currency, quantity: 1, budget: DK.fmt(typed.minor, typed.currency), must_haves: [], renewal_acceptable: false,
      max_rounds: 2, authority: { mode: "advice_only", may_counter: true }, acceptance: { method: "inspection_on_delivery" } };
  }
  async function join(form) {
    const d = await call("buyer", "POST", "/deal/start", { code: form.code.value.trim(), subject: form.subject.value.trim() }, "start_deal");
    S.deal_id = d.deal_id;
    S.subject = d.subject;
    keep();
  }
  function readRequest(form) {
    S.budget = form.budget.value.trim();
    if (form.wanttext) S.want = form.wanttext.value.trim();
    else if (form.want0) S.want = [0, 1, 2].map((i) => ({ item: form["want" + i].value.trim(), quantity: Number(form["qty" + i].value) })).filter((w) => w.item && w.quantity > 0);
    keep();
  }
  async function buyerStep(form) {
    readRequest(form);
    const body = { deal_id: S.deal_id, purchase_order: purchaseOrder(), may_send: "nothing" };
    if (S.want && S.want.length) body.want = S.want;
    S.rb = await call("buyer", "POST", "/agents/buyer/step", body);
    S.rb.at = lastSeq(await load("buyer"));
    keep();
  }
  async function shopStep() {
    S.rs = await call("shop", "POST", "/agents/shop/step", { deal_id: S.shop_deal, may_send: "nothing", store: S.store,
      slots: { resources: [EXAMPLE.crew], duration_minutes: 120, date_from: day(1), date_to: day(3), show: 3 } });
    S.rs.at = lastSeq(await load("shop"));
    keep();
  }
  async function sendDraft(side, i) {
    const report = side === "buyer" ? S.rb : S.rs, deal = side === "buyer" ? S.deal_id : S.shop_deal;
    await call(side, "POST", "/agents/" + side + "/send", { deal_id: deal, draft: report.drafts[i] });
    report.drafts.splice(i, 1);
    report.needs_you = (report.needs_you || []).filter((n) => n.what !== "send_draft");
    keep();
  }

  // ------------------------------------------------------------------ the deal, read once with each side's own token
  function lastSeq(t) { return t && t.messages.length ? t.messages[t.messages.length - 1].seq : 0; }
  async function load(side) {
    const deal = side === "buyer" ? S.deal_id : S.shop_deal;
    threads[side] = deal ? await call(side, "GET", "/deal/thread", { deal_id: deal }, "view_deal") : null;
    return threads[side];
  }
  async function refresh() {
    if (S.code && !S.shop_deal) {
      const mine = (await call("shop", "GET", "/deal/list", undefined, "list_deals")).deals.filter((d) => d.side === "shop" && d.state === "open");
      if (mine.length) { S.shop_deal = mine[mine.length - 1].deal_id; keep(); }
    }
    await Promise.all([load("buyer"), load("shop"), ...["buyer", "shop"].map(async (side) => {
      try { sent[side] = await call(side, "GET", "/outbound"); } catch (e) { sent[side] = null; }
    })]);
  }

  // ------------------------------------------------------------------ how a check was made: by rule, or read by a model
  // more: what else of the answer belongs behind the chip (the reasons under a one-line result)
  function chipFor(side, resultId, tool, more) {
    const all = sent[side] ? sent[side].requests : [];
    const rows = resultId ? all.filter((r) => r.result_id === resultId) : [];
    const waits = tool ? all.filter((r) => r.state === "waiting" && (tool === "*" || r.tool === tool)).length : 0;   // "*": any tool of this step
    const read = rows.some((r) => r.kind !== "web");             // a web look-up alone leaves the answer made by rule
    return CounterRoute.chip({ route: { by: read ? "reader_checked_by_rules" : "rules", requests_sent: rows.length, waiting_for_your_yes: waits },
      rows, more, hood: "/under-the-hood/?ws=" + side });
  }

  // ------------------------------------------------------------------ whose move it is
  function nextMove() {
    const t = threads.buyer, st = t ? t.stage : null, msgs = t ? t.messages.filter((m) => !m.erased) : [];
    const last = msgs[msgs.length - 1], seq = last ? last.seq : 0;
    const fresh = (r) => r && r.at === seq;
    if (!S.code) return ["shop", "Shop: set up the shop", "setup-go"];
    if (!S.deal_id) return ["buyer", "Buyer: join with the shop's code", "join-go"];
    if (t && t.state !== "open") return [null, "This deal is closed. Start over to try another.", "over"];
    if (S.rb && S.rb.drafts.length) return ["buyer", "Buyer: read the draft and send it", "buyer-send-0"];
    if (S.rs && S.rs.drafts.length) return ["shop", "Shop: read the draft and send it", "shop-send-0"];
    if (fresh(S.rb)) {
      const ask = S.rb.needs_you.find((n) => n.what === "approve" || n.what === "pick_slot");
      if (ask) return ["buyer", ask.what === "approve" ? "Buyer: only you can say yes to this total" : "Buyer: pick one of the offered times", "buyer-decide"];
    }
    if (last && last.from === "buyer" && !fresh(S.rs)) return ["shop", "Shop: let the shop's agent take a step", "shop-step"];
    if (st && st.order && !st.invoice && st.booking) return ["shop", "Owner: mark the work done and send the invoice", "invoice-go"];
    if ((!last || last.from === "shop") && !fresh(S.rb)) return ["buyer", "Buyer: let your agent take a step", "buyer-step"];
    if (st && st.invoice && !msgs.some((m) => m.kind === "return_request")) return ["buyer", "Buyer: ask for a return, or stop here", "return-go"];
    return [null, "Nothing is waiting on either side.", "over"];
  }

  // ------------------------------------------------------------------ drawing
  // Every request of this page goes through here. The button that sent it is busy until both sides are drawn again
  // (DK.run, assets/app.js). When it fails, the page stays as it was, with what was typed, and the reason is said
  // beside that button with "Try again"; a request no button sent says it at the top of its side.
  function act(side, fn, label, from) {
    return async (ev) => {
      if (ev && ev.preventDefault) ev.preventDefault();
      if (busy) return;
      const form = ev && ev.target && ev.target.tagName === "FORM" ? ev.target : null;
      const button = from || (form ? ev.submitter || form.querySelector("[type=submit]") : ev ? ev.currentTarget : null);
      const errors = $(side + "-error");
      fill(errors);
      let made = false;            // "Try again" after the request went through only reads the deal again
      const ok = await DK.run(button, label || "Working\u2026", async () => {
        if (busy) return true;
        busy = true;
        try {
          if (!made) await fn(form || (ev && ev.target));
          made = true;
          await refresh();
        } finally { busy = false; }
        render();
        return true;
      }, button ? null : errors);
      if (!ok && !button) render();
    };
  }
  function field(label, attrs) {
    return h("label", {}, label, h("input", Object.assign({ type: "text", autocomplete: "off" }, attrs)));
  }
  function draftCard(side, d, i, slots) {
    return h("div", { class: "draft" },
      h("ul", {}, message({ seq: 0, from: side, kind: d.kind, fields: d.fields }, { slots })),
      h("button", { type: "button", id: side + "-send-" + i, disabled: i > 0, onclick: act(side, () => sendDraft(side, i), "Sending\u2026") }, "Send this"));
  }
  // one check of one tool: what it found, what it could not check (never left blank), and how the answer was made
  // pick(send): send the same check again with one reading's fields, when the tool asked which of two readings is right
  // what Memory keeps, in a person's words
  const KEPT = { shop_name: "shop name", bought: "what you bought" };
  const kept = (k) => KEPT[k] || String(k).replace(/_/g, " ");
  // Memory's questions ('Save shop_name as "X", from now on?', one for each thing) as the one question they are
  function memoryAsks(open) {
    const parts = (open || []).map((o) => /^Save (\w+) as "(.*)", from now on\?$/.exec(o));
    if (!parts.length || parts.some((m) => !m)) return null;
    return "Remember " + parts.map((m) => (m[1] === "shop_name" ? "the shop \u201c" + m[2].replace(/\s*\(example\)$/, "") + "\u201d" : kept(m[1]))).join(" and ") + "?";
  }
  function summaryOf(c) {
    if (typeof c.summary !== "string" || c.summary === "needs input") return null;
    return sentence(days(c.summary.replace(/^(\d+) of (\d+) claims? kept$/, "$1 of $2 claims match the source")));
  }
  // c.one: a check the buyer asked for under "More checks" shows one line; its reasons are behind the chip
  function checkRow(side, c, pick, one) {
    const said = summaryOf(c);
    const seen = new Map();                           // the same reason given for several parts is said once, with how often
    for (const o of c.open || []) seen.set(o, (seen.get(o) || 0) + 1);
    const reasons = [...seen].map(([o, k]) => sentence(days(o)).replace(/[.]$/, "") + (k > 1 ? " (" + k + " times)" : ""));
    const asks = c.tool === "memory" ? memoryAsks(c.open) : null;
    const known = c.known ? (Object.keys(c.known).length ? sentence(Object.entries(c.known).map(([k, v]) => kept(k) + ": " + v).join("; ")) : "Nothing is remembered yet") : null;
    if (one) {
      const parts = said ? said.split(/(?<=[.?!])\s+(?=[A-Z])/) : [];          // a summary of several sentences: the first is the line
      const first = asks || known || parts[0] || (reasons.length ? "Not checked: " + reasons[0] : "Checked the order");
      const rest = [...(first === parts[0] ? parts.slice(1) : parts), ...(asks ? [] : reasons.filter((r) => first !== "Not checked: " + r))];
      return h("li", { class: "check" }, h("span", { class: "tool" }, toolName(c.tool)),
        h("span", { class: "found" }, first),
        (c.questions || []).map((q) => CounterRoute.readings(q, pick)),
        chipFor(side, c.result_id, c.tool, rest.length ? h("ul", { class: "req-with" }, rest.map((r) => h("li", {}, r))) : null));
    }
    return h("li", { class: "check" }, h("span", { class: "tool" }, toolName(c.tool)),
      said ? h("span", { class: "found" }, said) : null,
      asks ? h("span", { class: "found" }, asks)
        : reasons.length ? h("span", { class: "found open" }, h("strong", {}, "Not checked"), " ", reasons.join(". ")) : said ? null : h("span", { class: "found" }, "Checked the order"),
      (c.questions || []).map((q) => CounterRoute.readings(q, pick)),
      chipFor(side, c.result_id, c.tool));
  }
  function privateBox(side, report) {
    if (!report) return null;
    const rows = (report.checked || []).map((c) => checkRow(side, c));
    for (const d of report.drafts || []) if (!(report.checked || []).some((c) => c.result_id && c.result_id === d.result_id) && d.why) {
      rows.push(h("li", { class: "check" }, h("span", { class: "found" }, sentence(days(d.why.replace(/, job deal_[0-9a-f]+/, "")))),
        d.result_id ? chipFor(side, d.result_id, "*") : null));
    }
    for (const n of report.needs_owner || []) rows.push(h("li", { class: "check" }, h("span", { class: "tool" }, "For the owner"), h("span", { class: "found" }, sentence(days(n.why))),
      n.result_id ? chipFor(side, n.result_id) : null));
    for (const n of report.needs_you || []) {
      if (["wait", "nothing", "read"].includes(n.what)) rows.push(h("li", { class: "check" }, h("span", { class: "found" }, sentence(days(n.why)))));
    }
    if (!rows.length) return null;
    return h("div", { class: "private" }, h("h3", {}, icon("lock"), "Only the " + side + " sees"), h("ul", { class: "checks" }, rows));
  }

  function buyerPanel(next, slots) {
    const t = threads.buyer, st = t ? t.stage : null, out = [];
    if (!S.deal_id) {
      out.push(h("form", { onsubmit: act("buyer", join, "Joining\u2026") },
        field("The shop's code", { name: "code", value: S.code || "", required: true }),
        field("What are you buying?", { name: "subject", value: "House clean", required: true, maxlength: "120" }),
        h("button", { type: "submit", id: "join-go" }, "Join")));
      return out;
    }
    const want = Array.isArray(S.want) ? S.want : (S.items || []).slice(0, 2).map((item, i) => ({ item, quantity: i ? 1 : 2 }));
    const asked = !!t && t.messages.some((m) => m.kind === "quote_request");
    out.push(h("form", { id: "request", onsubmit: act("buyer", buyerStep, "Your agent is working\u2026") },
      asked ? null : reader.on
        ? h("label", {}, "What you want, in your own words", h("textarea", { name: "wanttext", rows: "3", maxlength: "2000", required: true }, typeof S.want === "string" ? S.want : ""))
        : h("div", { class: "block" }, h("span", { class: "why" }, "No reader is on, so one item per line, and how many"),
          [0, 1, 2].map((i) => h("div", { class: "wantrow" },
            h("input", { type: "text", name: "want" + i, "aria-label": "Item " + (i + 1), value: (want[i] || {}).item || "", autocomplete: "off" }),
            h("input", { type: "number", name: "qty" + i, "aria-label": "How many of item " + (i + 1), min: "1", max: "999", value: (want[i] || {}).quantity || 1 })))),
      field("Your budget, all fees included", { name: "budget", id: "budget", value: S.budget || (S.currency && S.currency !== "USD" ? "" : "$105.00"), required: true, inputmode: "decimal" }),
      h("button", { type: "submit", id: "buyer-step" }, "Let my agent take a step")));
    const r = S.rb;
    if (r) {
      out.push(privateBox("buyer", r));
      r.drafts.forEach((d, i) => out.push(draftCard("buyer", d, i, slots)));
      for (const n of r.needs_you) {
        if (n.what === "approve" && r.at === lastSeq(t)) {
          out.push(h("button", { type: "button", class: "yes", id: "buyer-decide", onclick: act("buyer", async () => {
            await call("buyer", "POST", "/agents/buyer/approve", { deal_id: S.deal_id, evaluation_id: n.evaluation_id, confirm: true });
            S.rb = null; keep();
          }, "Approving\u2026") }, icon("person"), "Approve exactly " + money(n.total_minor, n.currency)));
        } else if (n.what === "pick_slot" && r.at === lastSeq(t)) {
          const names = whens(n.slots);
          out.push(h("div", { class: "slotpick", role: "group", "aria-label": "Pick a time" }, n.slots.map((s, i) =>
            h("button", { type: "button", id: i ? null : "buyer-decide", onclick: act("buyer", async () => {
              await call("buyer", "POST", "/agents/buyer/pick", { deal_id: S.deal_id, slot_ref: s.slot_ref });
              S.rb = null; keep();
            }, "Picking\u2026") }, names[i]))));
        } else if (n.what === "decide") {
          out.push(h("div", { class: "draft" }, h("p", { class: "why" }, sentence(days(n.why))), n.shop_said ? h("p", { class: "text" }, n.shop_said) : null,
            h("button", { type: "button", class: "secondary", onclick: () => $("budget").focus() }, "Change my budget")));
        } else if (n.what === "check_recall") {
          out.push(h("p", { class: "why" }, sentence(days(n.why)), " ", h("a", { href: "/recallcheck/" }, "Recall Check")));
        }
      }
    }
    if (reader.on && t && t.state === "open" && !(st && st.invoice)) {
      out.push(h("form", { class: "askshop", onsubmit: act("buyer", async (form) => {
        await call("buyer", "POST", "/agents/buyer/send", { deal_id: S.deal_id, draft: { kind: "ask", fields: { text: form.question.value.trim() } } });
        S.rb = null; keep();
      }, "Asking\u2026") }, field("Ask the shop a question", { name: "question", required: true, maxlength: "1000" }),
        h("button", { type: "submit", class: "secondary", id: "ask-go" }, "Ask")));
    }
    if (st && st.invoice) out.push(moreChecks(t));
    if (st && st.order && !t.messages.some((m) => m.kind === "return_request")) {
      out.push(h("form", { onsubmit: act("buyer", async (form) => {
        await call("buyer", "POST", "/agents/buyer/return", { deal_id: S.deal_id, item: form.item.value.trim(), reason: form.reason.value.trim() });
        S.rb = null; keep();
      }, "Asking\u2026") }, h("h3", {}, "Something not right?"),
        field("Which part", { name: "item", value: (want[want.length - 1] || {}).item || "", required: true, maxlength: "200" }),
        field("What is wrong", { name: "reason", required: true, maxlength: "1000" }),
        h("button", { type: "submit", class: "secondary", id: "return-go" }, "Ask for a return")));
    }
    return out;
  }

  // ------------------------------------------------------------------ the buyer's other checks, only when asked
  function fileBase64(file) {
    return new Promise((done, fail) => {
      const r = new FileReader();
      r.onload = () => done(String(r.result).replace(/^data:[^,]*,/, ""));
      r.onerror = () => fail(new Error("The photo could not be read."));
      r.readAsDataURL(file);
    });
  }
  const list = (text) => String(text || "").split(",").map((x) => x.trim()).filter(Boolean);
  // [key, what it is, the verb on its button, its fields, the request]. One with no verb has nothing to fill in: it runs when its line is pressed.
  const MORE = [
    ["split", "Split this invoice", "Split it", (t) => [field("Who shares it, names with commas", { name: "people", value: "Me, Sam", required: true, maxlength: "300" })],
      async (f) => ["/agents/buyer/split", { people: list(f.people.value) }]],
    ["statement", "Match my bank statement", "Match it", () => [h("label", {}, "Statement lines: date, description, amount",
      h("textarea", { name: "statement", rows: "3", required: true, placeholder: "Date,Description,Amount" }))],
      async (f) => ["/agents/buyer/statement", { statement: f.statement.value }]],
    ["claims", "Check a claim against a source", "Check it", (t) => [
      h("label", {}, "The shop's message", h("select", { name: "seq", required: true }, t.messages.filter((m) => m.from === "shop" && !m.erased && typeof (m.fields || {}).text === "string")
        .map((m) => h("option", { value: m.seq }, m.seq + ". " + (Counter.LABEL[m.kind] || m.kind) + ": " + days(m.fields.text.replace(/\s+/g, " ")).slice(0, 60))))),
      h("label", {}, "The source to check it against", h("textarea", { name: "source", rows: "3", required: true }))],
      async (f) => ["/agents/buyer/claims", { seq: Number(f.seq.value), sources: [f.source.value] }]],
    ["photo", "Check what arrived", "Check it", () => [
      h("label", {}, "It is", h("select", { name: "what" }, h("option", { value: "plant" }, "a plant"), h("option", { value: "ingredients_text" }, "food, with these ingredients"))),
      field("What the label says", { name: "label", maxlength: "2000" }),
      field("Pets at home", { name: "pets", maxlength: "200" }), field("Allergies", { name: "allergies", maxlength: "200" }),
      h("label", {}, "A photo, if you have one", h("input", { type: "file", name: "photo", accept: "image/*" }))],
      async (f) => {
        const body = {}, file = f.photo.files[0];
        if (f.label.value.trim()) body.shows = { [f.what.value]: f.label.value.trim() };
        if (file) body.photo_base64 = await fileBase64(file);
        if (!body.shows && !file) throw new Error("Type what the label says, or add a photo.");
        if (list(f.pets.value).length) body.pets = list(f.pets.value);
        if (list(f.allergies.value).length) body.allergies = list(f.allergies.value);
        return ["/agents/buyer/photo", body];
      }],
    ["remember", "Remember this shop", "Remember it", () => [
      h("label", { class: "tick" }, h("input", { type: "checkbox", name: "yes", required: true }), " Yes, remember this shop's name and what I bought")],
      async () => ["/agents/buyer/remember", { confirm: true }]],
    ["recall", "What is remembered", null, () => [], async () => ["/agents/buyer/recall", {}]],
  ];
  const asked = {};          // the last request of each check, kept on this page only: a statement or a photo is never stored
  async function runMore(key, path, payload) {
    const res = await call("buyer", "POST", path, Object.assign({ deal_id: S.deal_id }, payload));
    asked[key] = { path, payload };
    S.extra = Object.assign({}, S.extra, { [key]: res }); keep();
  }
  function moreChecks(t) {
    const got = S.extra || {};
    return h("details", { class: "morechecks", open: more !== null || null, ontoggle: (ev) => { if (!ev.target.open) more = null; else if (more === null) more = ""; } },
      h("summary", {}, "More checks"),
      MORE.map(([key, title, verb, fields, body]) => h("div", { class: "morecheck" },
        verb
          ? h("button", { type: "button", class: "secondary", id: "more-" + key, "aria-expanded": String(more === key), onclick: () => { more = more === key ? "" : key; render(); document.getElementById("more-" + key).focus(); } }, title)
          : h("button", { type: "button", class: "secondary", id: "more-" + key, onclick: act("buyer", async () => { more = ""; const [path, payload] = await body(); await runMore(key, path, payload); }, "Looking\u2026") }, title),
        verb && more === key ? h("form", { onsubmit: act("buyer", async (form) => {
          const [path, payload] = await body(form);
          await runMore(key, path, payload);
        }, "Checking\u2026") }, fields(t), h("button", { type: "submit", id: "more-" + key + "-go" }, verb)) : null,
        got[key] ? h("ul", { class: "checks" }, checkRow("buyer", got[key], asked[key]
          ? (send) => act("buyer", () => runMore(key, asked[key].path, CounterRoute.withReading(asked[key].payload, send)))() : null, true)) : null)));
  }

  function shopPanel(next, slots) {
    const t = threads.shop, st = t ? t.stage : null, out = [];
    if (!S.code) {
      out.push(h("form", { onsubmit: act("shop", setUpShop, "Setting up\u2026") },
        field("Shop name", { name: "store", value: EXAMPLE.store, required: true, maxlength: "120" }),
        h("div", { class: "sheet", role: "group", "aria-label": "Price sheet" },
          h("span", {}, "Price sheet"), h("span", {}, "Price"), h("span", {}, "Lowest price"),
          EXAMPLE.items.map(([name, , price, floor], i) => [
            h("input", { type: "text", name: "item" + i, value: name, "aria-label": "Line " + (i + 1), autocomplete: "off" }),
            h("input", { type: "text", name: "price" + i, value: price, "aria-label": "Price of line " + (i + 1), inputmode: "decimal", autocomplete: "off" }),
            h("input", { type: "text", name: "floor" + i, value: floor, "aria-label": "Lowest price of line " + (i + 1), inputmode: "decimal", autocomplete: "off" })])),
        field("Tax percent", { name: "tax", value: EXAMPLE.tax, required: true, inputmode: "decimal" }),
        h("details", {}, h("summary", {}, "Approved sentences"),
          EXAMPLE.rules.map(([, , answer, about], i) => field(about, { name: "rule" + i, value: answer, maxlength: "400" }))),
        h("p", { class: "why" }, EXAMPLE.crew + " works 9 to 5 every day, two hours a job."),
        h("button", { type: "submit", id: "setup-go" }, "Set up the shop")));
      return out;
    }
    out.push(h("div", { class: "block" }, h("h3", {}, S.store), h("span", { class: "why" }, "Counter code, for the buyer"), h("p", { class: "code", id: "code" }, S.code)));
    out.push(h("button", { type: "button", id: "shop-step", disabled: !S.shop_deal, onclick: act("shop", shopStep, "The shop's agent is working\u2026") }, "Let the shop's agent take a step"));
    const r = S.rs;
    if (r) {
      out.push(privateBox("shop", r));
      r.drafts.forEach((d, i) => out.push(draftCard("shop", d, i, slots)));
    }
    if (st && st.order && !st.invoice) {
      out.push(h("button", { type: "button", id: "invoice-go", onclick: act("shop", async () => {
        await call("shop", "POST", "/agents/shop/invoice", { deal_id: S.shop_deal, confirm: true });
      }, "Sending the invoice\u2026") }, icon("person"), "Mark done and send invoice"));
    }
    return out;
  }

  function render() {
    const [side, text, target] = nextMove();
    const slots = {};          // filled from the offers on the thread first, so a pick that names a slot can show its time
    const t = threads[view];
    const items = t ? t.messages.filter((m) => !m.erased).map((m) => message(m, { slots, person: m.kind === "accept" ? "approved by " + String(m.fields.approved_by || "the buyer").replace(/^The (buyer|owner|shop)\b/, "the $1") : null })) : [];
    // on a phone the side whose move it is comes first and the deal last: the page itself is put in that order, so
    // reading order and Tab order are what the eye sees
    const stage = $("side-buyer").parentNode, order = phone.matches
      ? [$("side-" + (side === "shop" ? "shop" : "buyer")), $("side-" + (side === "shop" ? "buyer" : "shop")), $("thread").parentNode]
      : [$("side-buyer"), $("thread").parentNode, $("side-shop")];
    if (order.some((n, i) => stage.children[i] !== n)) stage.append(...order);
    fill($("buyer-body"), buyerPanel(side, slots));
    fill($("shop-body"), shopPanel(side, slots));
    fill($("thread"), items.length ? items : h("li", { class: "quiet" }, "No message on the deal yet"));
    $("thread").scrollTop = $("thread").scrollHeight;
    // the buyer's own count is said once there is one; the shop's view always says how many it can read, none included
    fill($("seen"), !t ? "" : view === "buyer" ? (t.checks.length ? "The buyer's own checks on this deal: " + t.checks.length : "") : "The buyer's checks the shop can read: " + t.checks.length);
    $("seen").hidden = !$("seen").textContent;
    $("view").hidden = !items.length && view === "buyer";
    for (const v of ["buyer", "shop"]) {
      $("view-" + v).setAttribute("aria-pressed", String(v === view));
      $("side-" + v).classList.toggle("turn", v === side);
    }
    $("next-text").textContent = text;
    $("next-go").hidden = !document.getElementById(target) || target === "over";
    $("next-go").onclick = () => { const el = document.getElementById(target); if (el) { el.scrollIntoView({ block: "center" }); el.focus(); } };
  }

  async function startOver() {
    for (const side of ["buyer", "shop"]) {
      const t = localStorage.getItem(KEY[side]);
      if (t) { try { await raw(t, "POST", "/me/delete", { confirm: "delete everything" }); } catch (e) { /* already gone */ } }
      localStorage.removeItem(KEY[side]);
      checked[side] = false;
    }
    S = {};
    keep();
    threads.buyer = threads.shop = null;
    sent.buyer = sent.shop = null;
    more = null;
    for (const k of Object.keys(asked)) delete asked[k];
  }

  for (const v of ["buyer", "shop"]) $("view-" + v).addEventListener("click", () => { view = v; render(); });
  // starting over deletes both workspaces of this page: asked first, once there is something to lose
  $("over").addEventListener("click", async () => {
    if (busy) return;
    if (S.code && !(await DK.confirmDelete({ thing: "this purchase", text: "The deal, both sides' checks and the shop set up on this page go with it. What you saved in the tools stays." }))) return;
    act("shop", startOver, "Starting over\u2026", $("over"))({});
  });
  phone.addEventListener("change", render);
  act("shop", async () => {
    try { reader = await raw(null, "GET", "/reader"); } catch (e) { reader = { on: false }; }
    await token("shop"); await token("buyer");
  })();
})();
