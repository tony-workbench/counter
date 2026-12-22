/* Haggle page: enter what you need and the seller's quote (pasted or typed), see the all-in price against your budget
   with each number tied to the seller's words, decide, and keep, change, delete or save what you entered.
   Uses the shared kit (window.DK). */
(function () {
  "use strict";
  const { el, put, fill, api, money, evidenceList, envelopeFooter, showError } = DK;
  const $ = (id) => document.getElementById(id);
  const out = $("out");
  const form = $("fill");
  const f = form.elements;
  const DRAFT = "haggle";
  let mode = "paste";
  let editing = null;            // {po_id, thread_id, version} while a saved quote is being changed
  let purchases = [];
  const TONE = { blocked: "bad", paused: "warn", within_budget: "ok", needs_input: "warn", rejected: "bad", negotiating: "info",
    asked_terms: "info", approved_advice: "ok", approved_sandbox: "ok", verified: "ok", failed: "bad", stopped: "off" };
  const LABEL = { blocked: "Blocked", paused: "Ask the seller first", within_budget: "Within budget", needs_input: "Needs your input",
    rejected: "Rejected", negotiating: "Counter-offer ready", asked_terms: "Terms asked for", approved_advice: "Approved by you",
    approved_sandbox: "Approved (sandbox)", verified: "Check passed", failed: "Check failed", stopped: "Stopped by you" };
  const badge = (status, label) => el("span", { class: "badge " + (TONE[status] || "info"), role: "status" }, label || LABEL[status] || status);

  DK.header("haggle");
  DK.footer();

  /* ---------- the form ---------- */
  function setMode(m) {
    mode = m;
    $("mode-paste").setAttribute("aria-pressed", String(m === "paste"));
    $("mode-type").setAttribute("aria-pressed", String(m === "type"));
    $("paste-part").classList.toggle("hidden", m !== "paste");
    $("type-part").classList.toggle("hidden", m !== "type");
  }
  $("mode-paste").addEventListener("click", () => { setMode("paste"); saveDraft(); });
  $("mode-type").addEventListener("click", () => { setMode("type"); saveDraft(); });

  function saveDraft() {
    const v = {};
    for (const i of form.elements) if (i.name) v[i.name] = i.value;
    DK.drafts.save(DRAFT, { v, mode, editing });
  }
  function loadDraft() {
    const d = DK.drafts.load(DRAFT);
    if (!d || !d.v) return;
    for (const [k, v] of Object.entries(d.v)) if (f[k]) f[k].value = v;
    setMode(d.mode === "type" ? "type" : "paste");
    editing = d.editing || null;
    showEditing();
  }
  form.addEventListener("input", saveDraft);
  function showEditing() { $("new-quote").classList.toggle("hidden", !editing); }

  const v = (name) => (f[name].value || "").trim();
  const slug = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");

  function purchaseOrder() {
    const must = [];
    if (v("must_version")) must.push({ field: "product_version", op: "eq", value: v("must_version") });
    const cond = v("must_condition").split(",").map((s) => s.trim()).filter(Boolean);
    if (cond.length) must.push({ field: "condition", op: "in", value: cond });
    const po = { title: v("title"), currency: v("currency") || "USD", quantity: parseInt(v("quantity") || "1", 10), budget: v("budget"),
      must_haves: must, acceptance: { method: v("acceptance") || "none" } };
    if (v("renewal")) po.renewal_acceptable = v("renewal") === "yes";
    if (editing) po.po_id = editing.po_id;
    return po;
  }
  function quote() {
    const q = { currency: v("currency") || "USD", item: { title: v("title"), quantity: parseInt(v("quantity") || "1", 10) } };
    if (v("must_version")) q.item.product_version = v("must_version");
    if (v("seller")) q.seller = { seller_id: slug(v("seller")) || v("seller"), display_name: v("seller") };
    if (v("valid")) q.valid_until = v("valid");
    if (mode === "paste") q.text = f.text.value;
    else q.lines = [["Item price", "l_price", true], ["Shipping", "l_shipping", true], ["Sales tax", "l_tax", true], ["Other fees", "l_fee", true]]
      .map(([label, name]) => ({ label, amount: v(name) || "unknown", required: true }));
    if (editing && editing.thread_id) { q.thread_id = editing.thread_id; q.quote_id = editing.thread_id; q.version = editing.version || 1; }
    return q;
  }
  function problem() {
    if (!v("title")) return "Say what you are buying.";
    if (!v("budget")) return "Enter your budget: the most you will pay, all-in.";
    if (mode === "paste" && !f.text.value.trim()) return "Paste the seller's quote, or switch to Type it.";
    if (mode === "type" && !["l_price", "l_shipping", "l_tax", "l_fee"].some((n) => v(n))) return "Type at least the price.";
    return null;
  }

  async function check(ev, confirmBudget) {
    if (ev) ev.preventDefault();
    const bad = problem();
    if (bad) { fill(out, el("div", { class: "notice warn", role: "alert" }, bad)); out.scrollIntoView({ block: "nearest" }); return; }
    const body = { purchase_order: purchaseOrder(), quote: quote() };
    if (confirmBudget) body.buyer_confirmation = { confirmed: true, new_budget: v("budget") };
    fill(out);
    await DK.run($("go"), "Checking\u2026", async () => {
      let r;
      try { r = await api("POST", "/quotes/evaluate", body, "evaluate_quote"); }
      catch (e) {
        if (!/Only the buyer can change the budget/.test(e.message)) throw e;
        fill(out, el("div", { class: "notice warn", role: "alert" }, el("p", {}, "You changed the budget of this purchase to " + v("budget") + "."),
          el("div", { class: "btnrow" }, el("button", { type: "button", onclick: () => check(null, true) }, "Yes, change my budget"))));
        return;
      }
      render(r);
      editing = { po_id: r.data.purchase_order ? r.data.purchase_order.po_id : null, thread_id: (r.data.quote || {}).thread_id, version: (r.data.quote || {}).version };
      showEditing(); saveDraft();
      setAddress(r.result_id);
      loadPurchases(); loadTodos();
    });
  }
  form.addEventListener("submit", check);
  // one marked example (assets/examples.js) goes into the form and is checked like anything typed
  $("example").addEventListener("click", () => {
    editing = null; showEditing(); setMode("paste");
    for (const n of ["l_price", "l_shipping", "l_tax", "l_fee", "valid", "must_version", "must_condition"]) f[n].value = "";
    for (const [k, val] of Object.entries(CounterExamples.haggle())) f[k].value = val;
    saveDraft(); check();
  });
  $("new-quote").addEventListener("click", () => {
    editing = null; showEditing();
    for (const n of ["text", "l_price", "l_shipping", "l_tax", "l_fee", "seller", "valid"]) f[n].value = "";
    saveDraft(); f[mode === "paste" ? "text" : "l_price"].focus();
  });

  function setAddress(id) {
    const u = new URL(location.href);
    if (id) u.searchParams.set("result", id); else u.searchParams.delete("result");
    try { history.replaceState(null, "", u.toString()); } catch (e) { /* ignore */ }
  }

  /* ---------- the answer ---------- */
  function headline(r) {
    const d = r.data;
    if (r.status === "blocked" && d.over_by) return el("p", { class: "answer bad" }, (d.total_known ? "Over by " : "Over by at least ") + d.over_by.display);
    if (r.status === "within_budget" && d.headroom) return el("p", { class: "answer ok" }, d.total.display + " all-in, " + d.headroom.display + " under your budget");
    if (!d.total_known) return el("p", { class: "answer warn" }, "Total not known yet");
    return null;
  }

  function linesTable(r) {
    const d = r.data;
    const rows = d.lines.map((ln) => {
      const e = r.evidence[ln.evidence_index] || {};
      const where = DK.byYou(e) ? "Entered by you" : (e.quote ? "“" + e.quote + "”" : "");
      return el("tr", {},
        el("td", {}, el("span", { class: "nowrap" }, ln.label), ln.required === false ? el("span", { class: "tag" }, "optional") : null,
          ln.corrected ? el("span", { class: "tag" }, "corrected by you") : null, ln.counted_in_total ? null : el("span", { class: "tag" }, "not counted"),
          where ? el("span", { class: "src" }, where) : null),
        el("td", { class: "num" }, (ln.amount && ln.amount.display) || DK.notChecked(null, "the quote gives no amount for this line")));
    });
    rows.push(el("tr", { class: "total" }, el("td", {}, "All-in total"), el("td", { class: "num" }, d.total_known ? d.total.display : DK.notChecked(null, "a required amount is missing: ask the seller for it"))));
    rows.push(el("tr", {}, el("td", {}, "Your budget", el("span", { class: "src" }, "Entered by you")), el("td", { class: "num" }, d.budget.display)));
    return el("table", { class: "lines", "aria-label": "Price lines" }, el("tbody", {}, rows));
  }

  function render(r) {
    const d = r.data || {};
    if (!Array.isArray(d.lines)) { renderOther(r); return; }
    const box = el("div", { class: "panel", id: "result" });
    // the big line is the verdict: a badge beside it would say it twice, so the badge shows only when there is no big line
    const big = headline(r);
    put(box, big && !r.stale ? null : el("p", {}, big ? null : badge(r.status), r.stale ? el("span", { class: "tag" }, "out of date") : null), big);
    const asks = (d.pause_reasons || []).map((p) => p.ask || p.detail).filter((x, i, a) => x && a.indexOf(x) === i);
    if (asks.length) put(box, el("div", { class: "notice warn" }, el("strong", {}, "Ask the seller"), el("ul", { class: "asks" }, asks.map((a) => el("li", {}, a)))));
    const blocks = (d.block_reasons || []).filter((b) => b.code !== "over_budget");
    if (blocks.length) put(box, el("div", { class: "notice bad" }, el("strong", {}, "Why it is blocked"), el("ul", {}, blocks.map((b) => el("li", {}, b.detail)))));
    if (d.counter_offer) put(box, el("div", { class: "notice plain" }, el("div", {}, "You can offer"), el("div", { class: "counter" }, d.counter_offer.text),
      el("div", { class: "small" }, d.counter_offer.message)));
    const pending = (d.pending_approval || []).filter((p) => p.blocking);
    if (pending.length) put(box, el("div", { class: "notice warn" }, el("strong", {}, "Before you approve"), el("ul", {}, pending.map((p) => el("li", {}, p.ask || p.detail)))));
    if ((d.warnings || []).length) put(box, el("div", { class: "notice warn" }, el("strong", {}, "Careful"), el("ul", {}, d.warnings.map((w) => el("li", {}, w)))));
    put(box, linesTable(r), decisions(r), correction(r), trialForm(r),
      el("details", {}, el("summary", {}, "Evidence (" + r.evidence.length + ")"), evidenceList(r.evidence)), envelopeFooter(r),
      (d.quote || {}).thread_id ? el("div", { class: "btnrow" }, el("button", { type: "button", class: "danger", id: "delete-result",
        onclick: () => remove({ thread_id: d.quote.thread_id }, "this quote", "quote", "Its result and its to-dos go with it. The purchase and its other quotes stay.") }, "Delete this quote")) : null);
    fill(out, box);
  }

  function renderOther(r) {
    const d = r.data || {};
    fill(out, el("div", { class: "panel" }, el("p", {}, badge(r.status)), d.summary ? el("p", {}, d.summary) : null,
      d.ranking ? compareCards(d) : null, envelopeFooter(r)));
  }

  function decisions(r) {
    const d = r.data;
    const msg = el("div", { "aria-live": "polite" });
    const decide = (ev, decision, extra) => DK.run(ev.currentTarget, "Saving\u2026", async () => {
      const x = await api("POST", "/haggle/decide", Object.assign({ evaluation_id: r.result_id, decision }, extra || {}), "decide_quote");
      fill(msg, el("div", { class: "notice info" }, badge(x.status), " ", x.data.summary, x.data.message ? el("p", { class: "counter" }, x.data.message) : null));
      loadTodos();
    }, msg);
    const approve = (ev) => DK.run(ev.currentTarget, "Approving\u2026", async () => {
      const x = await api("POST", "/haggle/approve", { evaluation_id: r.result_id, confirm: true }, "approve_quote");
      fill(msg, el("div", { class: "notice ok" }, badge(x.status), " ", x.data.summary));
      loadTodos();
    }, msg);
    const reason = el("input", { id: "reject-reason", placeholder: "Why, in a few words" });
    return el("div", {}, el("h3", {}, "Your decision"),
      el("div", { class: "btnrow" },
        d.approvable ? el("button", { type: "button", onclick: approve }, "Approve") : null,
        d.counter_offer ? el("button", { type: "button", class: d.approvable ? "secondary" : null, onclick: (ev) => decide(ev, "keep_negotiating") }, "Use this counter-offer") : null,
        d.renewal === "possible" || d.renewal === "stated" ? el("button", { type: "button", class: "secondary", onclick: (ev) => decide(ev, "ask_terms") }, "Ask for the service terms") : null),
      el("details", {}, el("summary", {}, "Reject this quote"), el("label", { for: "reject-reason" }, "Reason"), reason,
        el("div", { class: "btnrow" }, el("button", { type: "button", class: "secondary", onclick: (ev) => decide(ev, "reject", { reason: reason.value }) }, "Reject"))),
      msg);
  }

  function correction(r) {
    const sel = el("select", { id: "corr-line" }, r.data.lines.map((ln) => el("option", { value: ln.key }, ln.label + " (" + ln.amount.display + ")")),
      el("option", { value: "__valid_until" }, "Price holds until"));
    const val = el("input", { id: "corr-value", placeholder: "Right amount or date" });
    const msg = el("div", {});
    const send = (ev) => DK.run(ev.currentTarget, "Checking\u2026", async () => {
      const c = {};
      if (sel.value === "__valid_until") c["quote.valid_until"] = val.value; else c["quote.corrections." + sel.value] = val.value;
      {
        const x = await api("POST", "/results/" + r.result_id + "/correct", { corrections: c });
        render(x.result);
        const shown = (v) => (v && typeof v === "object" ? (v.display || JSON.stringify(v)) : String(v));
        out.querySelector("#result").prepend(el("div", { class: "notice info" }, el("strong", {}, "Checked again with your correction"),
          el("ul", { class: "small" }, (x.changes || []).slice(0, 6).map((ch) => el("li", {}, ch.field + ": " + shown(ch.before) + " → " + shown(ch.after))))));
        setAddress(x.result.result_id); loadPurchases();
      }
    }, msg);
    return r.data.lines.length ? el("details", {}, el("summary", {}, "Haggle read a value wrong"),
      el("label", { for: "corr-line" }, "Which value"), sel, el("label", { for: "corr-value" }, "Right value"), val,
      el("div", { class: "btnrow" }, el("button", { type: "button", onclick: send }, "Check again")), msg) : null;
  }

  function trialForm(r) {
    const d = r.data;
    const need = (d.pending_approval || []).some((p) => p.code === "acceptance_not_verified" || p.code === "must_have_claim_only");
    if (!need) return null;
    const method = ((d.purchase_order || {}).acceptance || {}).method || "inspection_on_delivery";
    const passed = el("select", { id: "trial-passed" }, el("option", { value: "true" }, "It passed"), el("option", { value: "false" }, "It failed"));
    const log = el("textarea", { id: "trial-log", placeholder: "What you saw" });
    const msg = el("div", {});
    const send = (ev) => DK.run(ev.currentTarget, "Recording\u2026", async () => {
      const x = await api("POST", "/haggle/verify", { thread_id: d.quote.thread_id, kind: method, passed: passed.value === "true", log: log.value }, "verify_acceptance");
      fill(msg, el("div", { class: "notice " + (x.status === "verified" ? "ok" : "warn") }, badge(x.status), " ",
        el("button", { type: "button", onclick: () => check() }, "Check this quote again")));
    }, msg);
    return el("details", { open: true }, el("summary", {}, "Record your " + method.replace(/_/g, " ").replace("inspection on delivery", "inspection")),
      el("label", { for: "trial-passed" }, "Result"), passed, el("label", { for: "trial-log" }, "What it showed"), log,
      el("div", { class: "btnrow" }, el("button", { type: "button", onclick: send }, "Record it")), msg);
  }

  /* ---------- your purchases ---------- */
  async function loadPurchases() {
    try {
      purchases = (await api("GET", "/haggle/purchases", null, "list_purchases")).purchases;
    } catch (e) { showError($("buys"), e); return; }
    DK.folded($("buys-box"), purchases.length);            // an empty list is not drawn: its sentence stays for a screen reader
    if (!purchases.length) { fill($("buys"), el("p", { class: "muted" }, "None yet. A purchase appears here once you check a quote.")); return; }
    fill($("buys"), purchases.map((p) => el("div", { class: "buy" },
      el("div", { class: "buy-head" }, el("strong", {}, p.title + " · budget " + p.budget.display),
        el("span", { class: "row" },
          p.quotes.length > 1 ? el("button", { type: "button", class: "secondary", onclick: () => compare(p) }, "Compare quotes") : null,
          el("button", { type: "button", class: "danger", "aria-label": "Delete purchase " + p.title, onclick: () => remove({ po_id: p.po_id }, "the purchase \u201c" + p.title + "\u201d", "purchase", "Its quotes, their results and their to-dos go with it. Your other purchases stay.") }, "Delete purchase"))),
      p.quotes.map((q) => el("div", { class: "quote-row" },
        el("span", {}, badge(q.status), " ", q.seller || "Seller not named", " · ", q.total ? q.total.display : "total not known yet"),
        el("span", { class: "row" },
          q.result_id ? el("a", { class: "button secondary", href: "/haggle/?result=" + q.result_id }, "Open") : null,
          el("button", { type: "button", class: "secondary", "aria-label": "Edit the quote from " + (q.seller || "this seller"), onclick: () => edit(p, q) }, "Edit"),
          el("button", { type: "button", class: "danger", "aria-label": "Delete the quote from " + (q.seller || "this seller"), onclick: () => remove({ thread_id: q.thread_id }, "the quote from " + (q.seller || "this seller"), "quote", "Its result and its to-dos go with it. The purchase and its other quotes stay.") }, "Delete quote")))))));
  }

  function edit(p, q) {
    const po = p.purchase_order, e = q.entry || {};
    f.title.value = po.title || ""; f.budget.value = po.budget || ""; f.quantity.value = po.quantity || 1; f.currency.value = po.currency || "USD";
    const mv = (po.must_haves || []).find((m) => m.field === "product_version"), mc = (po.must_haves || []).find((m) => m.field === "condition");
    f.must_version.value = mv ? mv.value : ""; f.must_condition.value = mc ? [].concat(mc.value).join(", ") : "";
    f.renewal.value = po.renewal_acceptable === true ? "yes" : po.renewal_acceptable === false ? "no" : "";
    f.acceptance.value = ((po.acceptance || {}).method || "").replace("none", "");
    f.seller.value = (e.seller || {}).display_name || ""; f.valid.value = (e.valid_until || "").slice(0, 10);
    if (e.lines) {
      setMode("type");
      const by = Object.fromEntries(e.lines.map((l) => [l.label, l.amount === "unknown" ? "" : l.amount]));
      f.l_price.value = by["Item price"] || ""; f.l_shipping.value = by["Shipping"] || ""; f.l_tax.value = by["Sales tax"] || ""; f.l_fee.value = by["Other fees"] || "";
    } else { setMode("paste"); f.text.value = e.text || ""; }
    editing = { po_id: p.po_id, thread_id: q.thread_id, version: q.version };
    showEditing(); saveDraft();
    form.scrollIntoView({ block: "start" }); f.title.focus();
  }

  async function remove(what, thing, button, text) {
    if (!(await DK.confirmDelete({ thing, button, text }))) return;
    try {
      await api("POST", "/haggle/purchases/delete", what, "delete_purchase");
      if (editing && (editing.po_id === what.po_id || editing.thread_id === what.thread_id)) { editing = null; showEditing(); saveDraft(); }
      fill(out); setAddress(null);
      loadPurchases(); loadTodos();
    } catch (e) { showError(out, e); }
  }

  function compareCards(d) {
    return el("div", { role: "list", "aria-label": "Quotes compared" }, d.ranking.map((q, i) => el("div", { class: "compare-card", role: "listitem" },
      el("div", { class: "buy-head" }, el("strong", {}, (i + 1) + ". " + ((q.seller || {}).display_name || "Seller not named")), badge(q.status, q.status_label)),
      el("p", { class: "small" }, q.summary))));
  }

  async function compare(p) {
    try {
      const x = await api("POST", "/haggle/quotes/compare", { po_id: p.po_id, quotes: p.quotes.map((q) => q.entry) }, "compare_quotes");
      fill(out, el("div", { class: "panel" }, el("p", {}, x.data.summary), compareCards(x.data), el("p", { class: "small muted" }, x.data.note)));
      out.scrollIntoView({ block: "start" });
      loadPurchases();
    } catch (e) { showError(out, e); }
  }

  async function loadTodos() {
    try {
      const t = await api("GET", "/todos");
      DK.folded($("todos"), t.today.length);
      fill($("today"), t.today.map((x) => el("li", { class: "todo" }, el("span", {}, el("strong", {}, x.title), el("br"), el("span", { class: "muted small" }, x.detail || "")),
        x.action_link ? el("a", { class: "button secondary", href: x.action_link }, x.action_label || "Open") : null)));
    } catch (e) { /* the list is optional */ }
  }

  /* ---------- save or load a file ---------- */
  $("export").addEventListener("click", async () => {
    try {
      const data = await api("GET", "/haggle/data/export", null, "export_haggle_data");
      const a = el("a", { href: URL.createObjectURL(new Blob([JSON.stringify(data, null, 1)], { type: "application/json" })), download: "haggle.json" }, "haggle.json");
      fill($("file-out"), el("p", {}, "Your file is ready: ", a));
      a.click();
    } catch (e) { showError($("file-out"), e); }
  });
  $("import-file").addEventListener("change", async (ev) => {
    const file = ev.target.files[0];
    if (!file) return;
    try {
      const data = JSON.parse(await file.text());
      const res = await api("POST", "/haggle/data/import", { data }, "import_haggle_data");
      fill($("file-out"), el("p", {}, res.quotes_checked.length + " quote(s) checked again."),
        res.problems.length ? el("ul", { class: "small" }, res.problems.map((p) => el("li", {}, p.what + ": " + p.problem))) : null);
      loadPurchases(); loadTodos();
    } catch (e) { showError($("file-out"), e); }
  });

  /* ---------- start ---------- */
  loadDraft();
  const params = new URLSearchParams(location.search);
  if (params.get("result")) {
    fill(out, el("p", { class: "muted" }, "Opening…"));
    api("GET", "/results/" + encodeURIComponent(params.get("result"))).then(render).catch((e) => showError(out, e));
  }
  loadPurchases();
  loadTodos();
})();
