/* Return By page: fill in an order and a store's return rules, see the last day per item with its certainty in words,
   fix or delete what you entered, and save or load it as one file. Uses the shared kit (window.DK). */
(function () {
  "use strict";
  const { el, put, fill } = DK;
  const $ = (id) => document.getElementById(id);
  const out = $("out");
  const form = $("fill");
  const f = form.elements;
  const DRAFT = "returnby";
  let mode = "paste";             // how the order is entered: paste or type
  let editing = null;             // the rules being changed: {rule_id, entry}
  let stores = [];                // the buyer's stores, from GET /returns/stores
  let emailFile = null;           // text of an opened .eml file
  let last = null;                // last result envelope
  let lastPayload = null;         // what was sent for it (to resolve again with an accepted hand-off)
  const query = new URLSearchParams(location.search);
  // a second import counts as "prompted" only when the user came from a reminder or a to-do
  const prompted = ["reminder", "todo"].includes(query.get("from"));

  const ITEM_STATUS = {
    open: ["ok", "Open"], closed: ["off", "Closed"], maybe_closed: ["warn", "Maybe closed"],
    non_returnable: ["bad", "Not returnable"], to_confirm: ["warn", "To confirm"],
  };
  const CERTAINTY_TONE = { confirmed: "ok", conservative: "warn", to_confirm: "warn" };
  const REFUND_STAGES = [["requested", "Return requested"], ["shipped_back", "Shipped back"], ["received", "Received by the store"],
    ["refunded_partial", "Partial refund"], ["refunded_full", "Full refund"]];

  function tone(cls, text) { return el("span", { class: "badge " + cls, role: "status" }, text); }

  DK.header("returnby");
  DK.footer();
  if (query.get("order") || query.get("result")) fill(out, el("p", { class: "muted" }, "Opening…"));

  /* ---------- the form ---------- */
  let ids = 0;
  function field(label, name, attrs, value) {
    const id = "x" + (++ids);
    const input = el("input", Object.assign({ id, "data-name": name, value: value === undefined || value === null ? null : String(value) }, attrs));
    return el("div", {}, el("label", { for: id }, label), input);
  }
  function tick(label, name, on) {
    const id = "x" + (++ids);
    return el("label", { class: "tick wide", for: id }, el("input", { type: "checkbox", id, "data-name": name, checked: on ? true : null }), " " + label);
  }
  function addThing(v) {
    v = v || {};
    const title = field("Item", "title", { type: "text", placeholder: "What you bought" }, v.title);
    title.className = "wide";
    put($("things"), el("div", { class: "thing" }, title,
      field("Delivered on", "delivered_on", { type: "date" }, v.delivered_on),
      field("Kind (optional)", "category", { type: "text", placeholder: "Kind of item" }, v.category),
      tick("Final sale", "final_sale", v.final_sale)));
  }
  function addKind(v) {
    v = v || {};
    put($("kinds"), el("div", { class: "pair kind" }, field("Kind of item", "category", { type: "text", placeholder: "Kind with its own rule" }, v.category),
      field("Days for it", "days", { type: "number", min: "0", max: "3650", inputmode: "numeric" }, v.days)));
  }
  function rows(box) {
    return [...box.children].map((row) => Object.fromEntries([...row.querySelectorAll("[data-name]")].map((i) =>
      [i.dataset.name, i.type === "checkbox" ? i.checked : i.value.trim()])));
  }
  $("add-thing").addEventListener("click", () => { addThing(); $("things").lastChild.querySelector("input").focus(); });
  $("add-kind").addEventListener("click", () => { addKind(); $("kinds").lastChild.querySelector("input").focus(); });
  function setMode(m) {
    mode = m;
    $("mode-paste").setAttribute("aria-pressed", String(m === "paste"));
    $("mode-type").setAttribute("aria-pressed", String(m === "type"));
    $("paste-part").classList.toggle("hidden", m !== "paste");
    $("type-part").classList.toggle("hidden", m !== "type");
  }
  $("mode-paste").addEventListener("click", () => { setMode("paste"); saveDraft(); });
  $("mode-type").addEventListener("click", () => { setMode("type"); saveDraft(); });

  /* what is typed stays in this browser until it is sent, so a failed load loses nothing */
  function saveDraft() {
    const v = {};
    for (const i of form.elements) if (i.name && i.type !== "file") v[i.name] = i.type === "checkbox" ? i.checked : i.value;
    DK.drafts.save(DRAFT, { v, mode, things: rows($("things")), kinds: rows($("kinds")), editing });
  }
  function loadDraft() {
    const d = DK.drafts.load(DRAFT);
    if (d && d.v) {
      for (const [k, v] of Object.entries(d.v)) if (f[k]) { if (f[k].type === "checkbox") f[k].checked = v; else f[k].value = v; }
      (d.things || []).forEach(addThing); (d.kinds || []).forEach(addKind);
      setMode(d.mode === "type" ? "type" : "paste");
      if (d.editing) startEdit(d.editing);
    }
    if (!$("things").children.length) addThing();
    if (!$("kinds").children.length) addKind();
  }
  form.addEventListener("input", saveDraft);
  function clearOrder() {
    for (const k of ["text", "file", "o_store", "o_date", "o_number", "membership", "note"]) f[k].value = "";
    emailFile = null; $("things").replaceChildren(); addThing(); saveDraft();
  }
  function clearRules() {
    for (const i of $("rules-card").querySelectorAll("input, textarea, select")) { if (i.type === "checkbox") i.checked = false; else i.value = ""; }
    $("kinds").replaceChildren(); addKind(); editing = null; showEditing(); knownStore(); saveDraft();
  }
  const norm = (x) => (x || "").toLowerCase().replace(/&/g, " and ").replace(/[^a-z0-9]+/g, " ").trim().replace(/^the /, "");
  function knownStore() {
    const hit = !editing && norm(f.r_store.value) && stores.find((x) => norm(x.store) === norm(f.r_store.value));
    $("known-store").classList.toggle("hidden", !hit);
    $("known-store").textContent = hit ? "You already entered rules for " + hit.store + ". Leave the rest empty to use them." : "";
  }
  f.o_store.addEventListener("change", () => { if (!f.r_store.value.trim()) f.r_store.value = f.o_store.value; knownStore(); saveDraft(); });
  f.r_store.addEventListener("change", () => { if (mode === "type" && !f.o_store.value.trim()) f.o_store.value = f.r_store.value; knownStore(); saveDraft(); });

  f.file.addEventListener("change", async () => {
    const file = f.file.files[0];
    emailFile = null;
    if (!file) return;
    const text = await file.text();
    if (/\.eml$/i.test(file.name)) emailFile = text; else f.text.value = text;
    saveDraft();
  });

  function orderPayload() {
    let p = null;
    if (mode === "paste") {
      const text = f.text.value.trim();
      if (emailFile) p = { source: { kind: "eml", text: emailFile } };
      else if (text) p = { source: { kind: "paste", text } };
    } else {
      const items = rows($("things")).filter((x) => x.title).map((x) => Object.fromEntries(Object.entries(x).filter(([, v]) => v)));
      if (items.length || f.o_store.value.trim() || f.o_date.value) {
        if (!items.length) throw new Error("Add the name of at least one item.");
        const order = { items };
        if (f.o_store.value.trim()) order.store = f.o_store.value.trim();
        if (f.o_date.value) order.order_date = f.o_date.value;
        if (f.o_number.value.trim()) order.order_number = f.o_number.value.trim();
        p = { order };
      }
    }
    if (!p) return null;
    if (prompted) p.prompted = true;
    if (f.membership.value.trim()) p.membership = f.membership.value.trim();
    if (f.note.value.trim()) p.terms = [f.note.value.trim()];
    return p;
  }
  function rulesPayload() {
    const p = { store: f.r_store.value.trim(), policy_text: f.r_text.value.trim(), days: f.r_days.value, start_event: f.r_start.value,
      day_type: f.r_type.value, first_day_counts: { yes: true, no: false }[f.r_first.value], final_action: f.r_action.value,
      effective_from: f.r_since.value, website: f.r_site.value.trim(), final_sale: f.r_final.checked,
      not_returnable: f.r_none.value.split(",").map((x) => x.trim()).filter(Boolean),
      categories: rows($("kinds")).filter((x) => x.category || x.days),
      members: f.m_tier.value.trim() || f.m_days.value ? [{ tier: f.m_tier.value.trim(), extra_days: f.m_days.value }] : [] };
    if (f.h_from.value || f.h_to.value || f.h_last.value) p.holiday = { purchase_from: f.h_from.value.trim(), purchase_to: f.h_to.value.trim(), fixed_deadline: f.h_last.value.trim() };
    const any = p.policy_text || p.days || p.final_sale || p.not_returnable.length || p.categories.length || p.members.length || p.holiday;
    if (!any && !editing) return null;
    if (editing) {                                   // parts of the rule this form has no box for stay as they were
      p.rule_id = editing.rule_id;
      const was = editing.entry;
      p.members = p.members.concat((was.members || []).slice(1));
      if (p.members[0] && was.members && was.members[0]) p.members[0].stacks = was.members[0].stacks;
      if (p.holiday && was.holiday) p.holiday.combine = was.holiday.combine;
      p.categories = p.categories.map((c) => Object.assign({}, (was.categories || []).find((x) => x.category === c.category.toLowerCase()), c));
    }
    return p;
  }

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    let order, rules;
    try { order = orderPayload(); rules = rulesPayload(); } catch (e) { return say(DK.showError, e); }
    if (!order && !rules) return say(DK.showError, new Error("Fill in your order, the store's rules, or both."));
    out.replaceChildren();
    await DK.run($("go"), "Working out\u2026", async () => {
      let saved = null;
      if (rules) {
        saved = await DK.api("POST", "/returns/stores", rules, "save_store_rules");
        clearRules();
        await loadStores();
      }
      if (order) {
        const r = await resolve(order);
        if (r && (r.data.items || []).length) clearOrder();
      } else if (saved) {
        const again = last && (saved.orders_checked || []).find((x) => x.was === last.data.order_key && x.result_id);
        if (again) await openResult(again.result_id);
        else fill(out, el("section", { class: "panel" }, el("h2", {}, "Saved: " + saved.saved.store), rulesView(saved.saved),
          el("p", {}, (saved.orders_checked || []).length ? "Your orders from this store were checked again." : "Now add your order.")));
      }
      loadOrders();
    });
    out.scrollIntoView({ block: "start" });
  });
  function say(how, e) { how(out, e); out.scrollIntoView({ block: "start" }); }
  // one marked example (assets/examples.js) goes into the form and is worked out like anything typed
  $("example").addEventListener("click", () => {
    clearOrder(); clearRules(); setMode("paste");
    for (const [k, val] of Object.entries(CounterExamples.returnby())) f[k].value = val;
    form.requestSubmit();
  });

  /* ---------- your stores ---------- */
  function rulesView(x) {
    return el("div", {}, el("ul", { class: "rules" }, x.rules.map((r) => el("li", {}, el("strong", {}, r.label + ": "), r.text))),
      (x.notes || []).length ? x.notes.map((n) => el("p", { class: "muted small" }, n)) : null,
      el("details", { class: "more" }, el("summary", {}, "The words behind it"), x.rules.map((r) => el("div", {},
        (r.quotes || []).map((q) => q.by_you ? el("p", { class: "said" }, q.text, " ", el("span", { class: "muted" }, "(entered by you)")) : el("div", { class: "quote" }, "“" + q.text + "”")),
        (r.unstated || []).length ? el("p", { class: "muted small" }, r.label + ", not stated: " + r.unstated.join("; ") + ".") : null))));
  }
  async function loadStores() {
    stores = (await DK.api("GET", "/returns/stores", null, "list_store_rules")).stores;
    knownStore();
    const box = $("stores");
    DK.folded($("stores-box"), stores.length);      // an empty list is not drawn; a full one stays folded until asked for
    if (!stores.length) return fill(box, el("p", { class: "muted" }, "None yet. A store appears here once you enter its rules."));
    fill(box, el("ul", { class: "plain" }, stores.map((x) => el("li", {}, el("div", { class: "todo" },
      el("span", {}, el("strong", {}, x.store), x.effective_from ? el("span", { class: "muted" }, " · since " + x.effective_from) : null),
      el("span", { class: "row" }, x.imported ? null : el("button", { type: "button", class: "secondary", "aria-label": "Edit " + x.store, onclick: () => { startEdit({ rule_id: x.rule_id, entry: x.entry }, true); } }, "Edit"),
        el("button", { type: "button", class: "danger", "aria-label": "Delete the rules of " + x.store, onclick: () => removeStore(x) }, "Delete store"))),
      rulesView(x)))));
  }
  function showEditing() {
    $("rules-h").textContent = editing ? "Change the rules of " + editing.entry.store : "2. The store's return rules";
    $("stop-edit").classList.toggle("hidden", !editing);
  }
  function startEdit(e, show) {
    editing = e;
    if (show) {
      const v = e.entry;
      for (const i of $("rules-card").querySelectorAll("input, textarea, select")) { if (i.type === "checkbox") i.checked = false; else i.value = ""; }
      const set = (k, x) => { f[k].value = x === null || x === undefined ? "" : String(x); };
      set("r_store", v.store); set("r_text", v.policy_text); set("r_days", v.days); set("r_start", v.start_event); set("r_type", v.day_type);
      set("r_first", v.first_day_counts === true ? "yes" : v.first_day_counts === false ? "no" : ""); set("r_action", v.final_action);
      set("r_since", v.effective_from); set("r_site", v.website); set("r_none", (v.not_returnable || []).join(", "));
      f.r_final.checked = !!v.final_sale;
      const h = v.holiday || {}; set("h_from", h.purchase_from); set("h_to", h.purchase_to); set("h_last", h.fixed_deadline);
      const m = (v.members || [])[0] || {}; set("m_tier", m.tier); set("m_days", m.extra_days);
      $("kinds").replaceChildren(); (v.categories || []).forEach(addKind); if (!(v.categories || []).length) addKind();
      $("r-more").open = true;
      saveDraft();
      $("rules-card").scrollIntoView({ block: "start" });
      f.r_store.focus({ preventScroll: true });
    }
    showEditing(); knownStore();
  }
  $("stop-edit").addEventListener("click", clearRules);
  async function removeStore(x) {
    if (!(await DK.confirmDelete({ thing: "the rules of " + x.store, button: "rules",
      text: "The dates worked out from them go with them. Your orders and your other stores stay." }))) return;
    try {
      await DK.api("POST", "/returns/stores/delete", { rule_id: x.rule_id }, "delete_store_rules");
      if (editing && editing.rule_id === x.rule_id) clearRules();
      last = null; out.replaceChildren();
      await loadStores(); loadOrders();
    } catch (e) { say(DK.showError, e); }
  }

  /* ---------- which store is this order from? ---------- */
  function storeBox(r) {
    const d = r.data, st = d.store || {};
    const addRules = (name) => el("button", { type: "button", class: stores.length && st.state === "ask" ? "secondary" : null, onclick: () => {
      clearRules(); f.r_store.value = name || ""; knownStore(); saveDraft(); $("rules-card").scrollIntoView({ block: "start" });
      (name ? f.r_text : f.r_store).focus({ preventScroll: true });
    } }, "Add its return rules");
    const pick = () => {
      const names = new Map(stores.map((x) => [x.merchant_id, x.store]));
      const sel = el("select", { id: "pick-store", "aria-label": "Store" }, el("option", { value: "" }, "Choose a store"),
        [...names].filter(([id]) => id !== st.merchant_id).map(([id, n]) => el("option", { value: id }, n)));
      const msg = el("div", { "aria-live": "polite" });
      return el("div", {}, el("div", { class: "row" }, sel, el("button", { type: "button", onclick: async () => {
        if (!sel.value) return;
        try { await correct(r, { "overrides.merchant_id": sel.value }, "store chosen by the user"); } catch (e) { DK.showError(msg, e); }
      } }, "Use its rules")), msg);
    };
    if (st.state === "ask") return el("div", { class: "notice warn", id: "store-ask" }, el("strong", {}, st.question),
      st.seen ? el("p", {}, "The order says “" + st.seen + "”. No store you entered has that name.") : null, pick(), el("div", { class: "btnrow" }, addRules(st.seen)));
    if (st.state === "no_rules") return el("div", { class: "notice warn", id: "store-ask" }, el("strong", {}, st.seen || st.name ? "No return rules for " + (st.name || st.seen) + " yet" : "No store and no return rules yet"),
      el("div", { class: "btnrow" }, addRules(st.name || st.seen)));
    if (st.state === "no_rules_for_order") return el("div", { class: "notice warn", id: "store-ask" }, el("strong", {}, d.items[0].missing[0].ask), " " + d.items[0].missing[0].reason + ".",
      el("div", { class: "btnrow" }, addRules(st.name)));
    if (st.state === "matched") return el("div", { class: "small muted" }, "Compared with your rules for " + st.name + " (" + st.how + ").",
      new Set(stores.map((x) => x.merchant_id)).size > 1 ? el("details", { class: "more" }, el("summary", {}, "Another store?"), pick()) : null);
    return null;
  }
  async function correct(r, corrections, reason) {
    await DK.ensureSession();
    const res = await DK.raw("POST", "/results/" + r.result_id + "/correct", { corrections, reason });
    render(res.result);
    loadOrders();
  }

  // opened from "Your purchases and links": the next order you check uses the fields of that accepted link
  let linkId = query.get("handoff");
  if (linkId) form.before(el("p", { class: "notice info", id: "link-note" },
    "Linked purchase: the next order you check uses the store, channel and order date of the link you accepted, where you leave them out."));

  // work out one order and draw it; a failure is the caller's to show (the form says it beside its button)
  async function resolve(payload) {
    if (linkId && !payload.order_key && !payload.handoff_id) { payload = Object.assign({}, payload, { handoff_id: linkId }); linkId = null; }
    lastPayload = payload;
    const r = await DK.api("POST", "/returns/resolve", payload, "resolve_returns");
    render(r);
    return r;
  }
  async function run(payload) {
    out.replaceChildren(el("p", { class: "muted" }, "Checking…"));
    try { return await resolve(payload); } catch (e) { DK.showError(out, e); return null; }
  }

  /* ---------- result ---------- */
  function itemQuotes(r, item) {
    const ids = new Set(item.evidence_ids || []);
    return (r.evidence || []).filter((e) => ids.has(e.digest) && e.locator && e.locator.merchant_id);
  }

  function dateCell(i) {
    if (i.status === "non_returnable") return el("span", {}, "No return");
    const gap = (i.missing || [])[0];
    if (i.status === "to_confirm") return el("span", {}, !i.check_date ? DK.notChecked(gap, "no date can be worked out yet; add the order date and the store's return rules")
      : ["Check by ", el("span", { class: "date" }, i.check_date), el("div", { class: "muted small" }, "A suggested check date, not a deadline.")]);
    if (!i.last_date) return DK.notChecked(gap, "no date can be worked out yet; add the order date and the store's return rules");
    return el("span", {}, (i.action_text || "") + " ", el("span", { class: "date" }, i.last_date),
      i.ship_by_estimate ? el("div", { class: "muted small" }, "Ship by about " + i.ship_by_estimate.date + ": " + i.ship_by_estimate.note) : null);
  }

  function itemRow(r, i) {
    const [st, stText] = ITEM_STATUS[i.status] || ["info", i.status];
    const quotes = itemQuotes(r, i);
    return el("tr", {},
      el("td", { "data-label": "Item" }, el("strong", {}, i.title), i.seller === "third_party" ? el("div", { class: "muted small" }, "Sold by " + (i.seller_name || "an independent seller")) : null,
        i.delivered_on ? el("div", { class: "muted small" }, "Delivered ", el("span", { class: "nowrap" }, i.delivered_on)) : null),
      el("td", { "data-label": "Status" }, tone(st, stText)),
      el("td", { "data-label": "Last day" }, dateCell(i)),
      el("td", { "data-label": "How sure" }, i.certainty_label || i.certainty ? tone(CERTAINTY_TONE[i.certainty] || "info", i.certainty_label || i.certainty) : DK.notChecked()),
      el("td", { "data-label": "The rule" },
        quotes.length ? quotes.map((q) => DK.byYou(q) ? el("p", { class: "said" }, q.quote, " ", el("span", { class: "muted" }, "(entered by you)")) : el("div", { class: "quote" }, "“" + q.quote + "”"))
          : el("span", { class: "muted small" }, "No rule of the store was used"),
        (i.readings && i.readings.length > 1) ? el("details", {}, el("summary", {}, "Every reading the text allows (" + i.readings.length + ")"),
          el("ul", { class: "readings" }, i.readings.map((x) => el("li", {}, x.date + " - " + x.label)))) : null,
        (i.conflicts && i.conflicts.length) ? el("div", { class: "notice warn small" }, i.conflicts.map((c) => c.note || "Two rules disagree; the earlier date is used.")) : null,
        i.policy_url ? el("div", { class: "small" }, el("a", { href: i.policy_url, rel: "noopener noreferrer", target: "_blank" }, "Open the store's page")) : null));
  }

  function render(r) {
    last = r;
    const d = r.data || {};
    const o = d.order || {};
    const parts = [];
    parts.push(el("div", { class: "row" }, DK.badge(r.status), el("strong", {}, (o.merchant_name || o.store_seen || "Store not recognized") + (o.order_number ? " · order " + o.order_number : ""))));
    if (r.status === "incomplete") parts.push(el("div", { class: "notice warn" }, "Your stores' rules cannot be read right now. Your order is kept and checked again when they can."));
    const box = storeBox(r);
    if (box && d.store.state !== "matched") parts.push(box);
    if ((d.answers || []).length) {
      parts.push(el("ul", { class: "answers" }, d.answers.map((a) => el("li", { class: /^No\b/.test(a.answer) ? "no" : /^Yes\b/.test(a.answer) ? "yes" : "ask" },
        el("strong", {}, a.title), el("span", {}, a.answer)))));
    }
    if ((d.items || []).length) {
      parts.push(el("details", { open: (d.answers || []).length ? null : true }, el("summary", {}, "The words behind each date"), el("div", { class: "scroll-x" }, el("table", { class: "items" },
        el("thead", {}, el("tr", {}, ["Item", "Status", "Last day", "How sure", "The rule"].map((h) => el("th", { scope: "col" }, h)))),
        el("tbody", {}, d.items.map((i) => itemRow(r, i)))))));
    }
    if (box && d.store.state === "matched") parts.push(box);
    if ((d.warnings || []).length) parts.push(el("div", { class: "notice info small" }, el("ul", { class: "rules" }, d.warnings.map((w) => el("li", {}, w)))));
    if (d.link_proposal) parts.push(linkBox(r, d.link_proposal));
    if (d.handoff && d.handoff.reason) parts.push(el("p", { class: "small muted" }, "Linked purchase: " + d.handoff.reason + "."));
    if (d.what_changed) parts.push(changesBox(d.what_changed));
    if ((o.quoted_dates_ignored || []).length) parts.push(el("div", { class: "notice info small" }, "Ignored " + o.quoted_dates_ignored.length +
      " date(s) in quoted older messages: only the newest message's dates are used."));
    if ((d.suspicious || []).length) parts.push(el("div", { class: "notice warn small" }, "The email contains text that looks like an instruction to an assistant. It was ignored; dates come from the rules you entered."));
    const asked = new Set(), shown = box && d.store.state !== "matched";
    const need = (r.missing || []).filter((m) => {
      const what = m.field.split(".").pop(), key = what + m.reason + m.ask;
      if (m.field === "reminder" || (shown && ["merchant_id", "policy"].includes(what)) || asked.has(key)) return false;
      return asked.add(key);
    });
    const miss = DK.missingList(need.filter((m) => m.blocking !== false));
    if (miss) parts.push(miss);
    need.filter((m) => m.blocking === false).forEach((m) => parts.push(el("p", { class: "muted small" }, m.reason.charAt(0).toUpperCase() + m.reason.slice(1) + ". " + (m.ask || ""))));
    if (d.saved && (d.items || []).some((i) => i.last_date)) {
      parts.push(remindersBox(r));
      parts.push(refundBox(r));
    }
    if ((d.items || []).length) parts.push(correctionBox(r));
    if (d.order_key && d.saved) parts.push(evidenceBox(r));
    if (r.status === "incomplete") parts.push(recheckButton());
    if ((d.items || []).some((i) => i.last_date)) parts.push(shareBox(r));
    parts.push(el("details", { class: "more" }, el("summary", {}, "Everything read from what you entered (" + (r.evidence || []).length + ")"), DK.evidenceList(r.evidence)));
    parts.push(el("div", { class: "btnrow" }, el("button", { type: "button", class: "danger", onclick: () => removeOrder({ result_id: r.result_id }) }, "Delete this order")));
    parts.push(DK.envelopeFooter(r));
    fill(out, el("section", { class: "panel", "aria-labelledby": "result-h" }, el("h2", { id: "result-h", class: "sr-only" }, "Result"), ...parts));
  }

  /* ---------- "Link this receipt to <purchase>?" (hand-off; nothing passes until you accept) ---------- */
  function linkBox(r, lp) {
    const msg = el("div", { "aria-live": "polite" });
    const fields = Object.entries(lp.fields || {}).map(([k, v]) => k.replace(/_/g, " ") + ": " + v).join("; ");
    const rerun = () => run(Object.assign({}, lastPayload || {}, { handoff_id: lp.handoff_id }));
    async function decide(accept) {
      try {
        await DK.ensureSession();
        await DK.raw("POST", "/links/" + lp.handoff_id + (accept ? "/accept" : "/decline"), {});
        if (!accept) { msg.replaceChildren(el("p", { class: "small" }, "Not linked. You will not be asked again for this purchase.")); return; }
        if (r.result_id && lp.dossier_id) await DK.raw("POST", "/dossiers/" + lp.dossier_id + "/attach", { result_id: r.result_id, role: "order" });
        rerun();
      } catch (e) { msg.replaceChildren(el("div", { class: "notice bad", role: "alert" }, e.message)); }
    }
    if (lp.state === "accepted") {
      return el("div", { class: "notice info" }, el("strong", {}, "Linked to " + lp.dossier_title + ". "),
        lp.used_now ? "Fields you accepted were used: " + fields + "." : el("button", { type: "button", class: "secondary", onclick: rerun }, "Use the linked fields"), msg);
    }
    return el("div", { class: "notice info" }, el("strong", {}, lp.question), " ",
      el("p", { class: "small" }, "From your " + (lp.from_product === "haggle" ? "Haggle" : "Store Policy Book") + " result. Would pass: " + (fields || "nothing") +
        ((lp.not_carried || []).length ? ". Not passed: " + lp.not_carried.join(", ").replace(/_/g, " ") : "") + "."),
      el("div", { class: "btnrow" }, el("button", { type: "button", onclick: () => decide(true) }, "Link"),
        el("button", { type: "button", class: "secondary", onclick: () => decide(false) }, "Not this one")), msg);
  }

  /* ---------- re-check saved orders (POST /returns/rematch) ---------- */
  function recheckButton() {
    const msg = el("span", { class: "small muted", "aria-live": "polite" });
    async function go() {
      msg.textContent = "Checking…";
      try {
        const res = await DK.api("POST", "/returns/rematch", { all: true }, "rematch_returns");
        const n = (res.rematched || []).length;
        msg.textContent = res.skipped ? res.skipped : (n + " order(s) checked again.");
        loadOrders();
      } catch (e) { msg.textContent = e.message; }
    }
    return el("div", { class: "row" }, el("button", { type: "button", class: "secondary", onclick: go }, "Check my orders again"), msg);
  }

  function changesBox(wc) {
    const rows = [];
    (wc.items || []).forEach((c) => {
      if (c.change) rows.push(el("li", {}, c.title + ": " + c.change));
      Object.entries(c.fields || {}).forEach(([k, v]) => rows.push(el("li", {}, c.title + ": " + k.replace(/_/g, " ") + " " + (v.before ?? "none") + " → " + (v.after ?? "none"))));
    });
    (wc.revoked_reminders || []).forEach((x) => rows.push(el("li", {}, "Reminder “" + x.title + "”: " + (x.outcome || "revoked"))));
    if (wc.reason) rows.unshift(el("li", {}, "Why: " + wc.reason));
    return el("div", { class: "notice info" }, el("strong", {}, "What changed"), rows.length ? el("ul", { class: "changes" }, rows) : el("p", {}, "No date changed."));
  }

  function remindersBox(r) {
    const d = r.data;
    const on = (d.reminders || []).length > 0;
    const days = el("input", { type: "number", min: "0", max: "30", value: String((d.settings && d.settings.days_before) ?? 3), id: "rb-days", class: "days" });
    const msg = el("p", { class: "small muted" });
    async function set(onFlag) {
      try {
        const res = await DK.api("POST", "/returns/reminders", { order_key: d.order_key, on: onFlag, days_before: Number(days.value) }, "set_return_reminders");
        render(res);
      } catch (e) { msg.textContent = e.message; }
    }
    return el("div", { class: "card" }, el("h3", {}, "Reminders"),
      el("p", { class: "small" }, on ? (d.reminders.length + " reminder(s) on: ") : "Reminders are off.",
        on ? el("span", {}, d.reminders.map((x) => x.title + " on " + x.remind_on + " (" + x.label + ")").join("; ")) : null),
      el("div", { class: "row" }, el("label", { for: "rb-days" }, "Days before"), days,
        el("button", { type: "button", onclick: () => set(true) }, on ? "Update reminders" : "Turn reminders on"),
        on ? el("button", { type: "button", class: "secondary", onclick: () => set(false) }, "Turn reminders off") : null),
      el("p", { class: "muted small" }, "Reminders appear under To do on this page. No email is sent."), msg);
  }

  function refundBox(r) {
    const d = r.data;
    const items = (d.items || []).filter((i) => i.status !== "non_returnable");
    if (!items.length) return null;
    const line = el("select", { id: "rf-line" }, items.map((i) => el("option", { value: i.line_key }, i.title)));
    const stage = el("select", { id: "rf-stage" }, REFUND_STAGES.map(([k, t]) => el("option", { value: k }, t)));
    const code = el("input", { type: "text", id: "rf-code", placeholder: "Return code or tracking number" });
    const amount = el("input", { type: "text", id: "rf-amount", placeholder: "Amount" });
    const fee = el("input", { type: "text", id: "rf-fee", placeholder: "Amount" });
    const confirm = el("input", { type: "checkbox", id: "rf-confirm" });
    const msg = el("div", { "aria-live": "polite" });
    async function save() {
      const p = { order_key: d.order_key, line_key: line.value, stage: stage.value };
      if (code.value.trim()) p[/^[A-Z0-9]{10,}$/i.test(code.value.trim()) ? "tracking_number" : "return_code"] = code.value.trim();
      if (amount.value.trim()) p.refund_amount = amount.value.trim();
      if (fee.value.trim()) p.fees = [{ label: "fee", amount: fee.value.trim() }];
      if (stage.value.startsWith("refunded")) p.user_confirmed = confirm.checked;
      try {
        const res = await DK.api("POST", "/returns/refund", p, "track_refund");
        const s = res.data.refund;
        msg.replaceChildren(el("div", { class: "notice " + (res.status === "ok" ? "ok" : "warn") },
          el("strong", {}, s.title + ": "), s.stages.map((x) => (REFUND_STAGES.find((y) => y[0] === x.stage) || [0, x.stage])[1] + " " + x.date).join(" → "),
          s.refunded ? el("div", {}, "Refunded " + DK.money(s.refunded) + (s.expected_refund ? " of " + DK.money(s.expected_refund) : "") + (s.fees ? ", fees " + DK.money(s.fees) : "")) : null,
          (res.data.follow_up || []).map((f) => el("div", {}, f.what + " - " + f.ask)),
          el("div", { class: "muted small" }, res.data.note)));
      } catch (e) { msg.replaceChildren(el("div", { class: "notice bad", role: "alert" }, e.message)); }
    }
    return el("details", { class: "more", id: "refund" }, el("summary", {}, "Track the return and refund"),
      el("div", { class: "side" },
        el("div", {}, el("label", { for: "rf-line" }, "Item"), line), el("div", {}, el("label", { for: "rf-stage" }, "Stage"), stage),
        el("div", {}, el("label", { for: "rf-code" }, "Return code or tracking"), code), el("div", {}, el("label", { for: "rf-amount" }, "Refund received"), amount),
        el("div", {}, el("label", { for: "rf-fee" }, "Fee charged"), fee)),
      el("p", {}, el("label", { for: "rf-confirm", class: "inline" }, confirm, " I confirm the refund is in my account (only confirmed refunds are counted)")),
      el("button", { type: "button", onclick: save }, "Record"), msg);
  }

  function correctionBox(r) {
    const items = (r.data.items || []);
    const line = el("select", { id: "fix-line" }, items.length > 1 ? el("option", { value: "" }, "All items") : null, items.map((i) => el("option", { value: i.line_key }, i.title)));
    const dt = el("input", { type: "date", id: "fix-date" });
    const od = el("input", { type: "date", id: "fix-ordered" });
    const kind = el("input", { type: "text", id: "fix-kind", placeholder: "Kind of item" });
    const msg = el("div", { "aria-live": "polite" });
    async function fix() {
      const c = {}, lines = line.value ? [line.value] : items.map((i) => i.line_key);
      if (dt.value) lines.forEach((k) => { c["overrides.items." + k + ".delivered_on"] = dt.value; });
      if (kind.value.trim()) lines.forEach((k) => { c["overrides.items." + k + ".category"] = kind.value.trim(); });
      if (od.value) c["overrides.order_date"] = od.value;
      if (!Object.keys(c).length) return msg.replaceChildren(el("div", { class: "notice warn" }, "Fill in what to change."));
      try { await correct(r, c, "corrected by the user"); } catch (e) { msg.replaceChildren(el("div", { class: "notice bad", role: "alert" }, e.message)); }
    }
    return el("details", { class: "more", id: "fix", open: items.some((i) => (i.missing || []).some((m) => /delivered_on|order_date|category/.test(m.field))) ? true : null }, el("summary", {}, "Change a date or the kind of item"),
      el("div", { class: "side" }, el("div", {}, el("label", { for: "fix-line" }, "Item"), line), el("div", {}, el("label", { for: "fix-date" }, "Delivered on"), dt),
        el("div", {}, el("label", { for: "fix-kind" }, "Kind"), kind), el("div", {}, el("label", { for: "fix-ordered" }, "Order date"), od)),
      el("div", { class: "btnrow" }, el("button", { type: "button", onclick: fix }, "Work it out again")), msg);
  }

  function evidenceBox(r) {
    const t = el("textarea", { id: "ev-text", placeholder: "Paste the words", class: "short" });
    const msg = el("div", { "aria-live": "polite" });
    async function add() {
      try {
        await DK.api("POST", "/returns/evidence", { order_key: r.data.order_key, kind: "seller_note", text: t.value }, "add_return_evidence");
        await run({ order_key: r.data.order_key });
        loadOrders();
      } catch (e) { msg.replaceChildren(el("div", { class: "notice bad", role: "alert" }, e.message)); }
    }
    return el("details", { class: "more" }, el("summary", {}, "Add what the seller wrote about this order"), el("label", { for: "ev-text" }, "The seller's words"), t,
      el("div", { class: "btnrow" }, el("button", { type: "button", onclick: add }, "Add and check again")), msg);
  }

  function shareBox(r) {
    const msg = el("div", { "aria-live": "polite" });
    async function share() {
      try {
        const s = await DK.api("POST", "/returns/share", { result_id: r.result_id }, "share_return_list");
        const text = el("div", { class: "pre", tabindex: "0" }, s.text);
        msg.replaceChildren(text, el("p", { class: "muted small" }, "Removed: " + s.removed.join(", ") + "."),
          el("button", { type: "button", class: "secondary", onclick: () => navigator.clipboard && navigator.clipboard.writeText(s.text) }, "Copy"));
      } catch (e) { msg.replaceChildren(el("div", { class: "notice bad", role: "alert" }, e.message)); }
    }
    return el("details", { class: "more" }, el("summary", {}, "Share the dates"), el("p", { class: "small muted" }, "Items, dates and how sure they are. No order number, address, prices or codes."),
      el("button", { type: "button", class: "secondary", onclick: share }, "Make a list to share"), msg);
  }

  async function loadOrders() {
    const r = await DK.api("GET", "/returns/orders", null, "list_return_orders");
    loadTodos();
    const box = $("orders");
    DK.folded($("orders-box"), r.orders.length);
    if (!r.orders.length) return fill(box, el("p", { class: "muted" }, "None yet. An order appears here once you check it."));
    fill(box, el("ul", { class: "plain" }, r.orders.map((o) => {
      const name = o.merchant || o.store_seen || "Store not recognized";
      return el("li", { class: "todo" }, el("span", {}, el("strong", {}, name), (o.order_number ? " · " + o.order_number : "") + " · " + o.items + (o.items === 1 ? " item" : " items"),
        el("br"), o.next ? ["First last day: ", el("span", { class: "date" }, o.next.last_date)] : el("span", { class: "muted" }, o.status === "ok" || o.status === "to_confirm" ? "Nothing open" : "No date yet")),
        el("span", { class: "row" }, el("button", { type: "button", class: "secondary", "aria-label": "Open the order from " + name, onclick: async () => { await run({ order_key: o.order_key }); out.scrollIntoView({ block: "start" }); } }, "Open"),
          el("button", { type: "button", class: "danger", "aria-label": "Delete the order from " + name, onclick: () => removeOrder({ order_key: o.order_key }) }, "Delete order")));
    })));
  }
  async function removeOrder(which) {
    if (!(await DK.confirmDelete({ thing: "this order", button: "order", text: "Its dates and its reminders go with it. The store's rules and your other orders stay." }))) return;
    try {
      await DK.api("POST", "/returns/orders/delete", which, "delete_return_order");
      last = null; out.replaceChildren();
      await loadOrders();
    } catch (e) { say(DK.showError, e); }
  }

  async function loadTodos() {
    const t = await DK.api("GET", "/todos");
    DK.folded($("todos"), t.today.length + t.handled.length);
    $("todos").querySelector("summary .count").textContent = t.today.length ? " (" + t.today.length + ")" : "";
    for (const [key, list, none] of [["today", t.today, "Nothing to do today."], ["handled", t.handled, "Nothing yet."]]) {
      fill($(key), list.length ? list.map((x) => el("li", { class: "todo" }, el("span", {}, el("strong", {}, x.title), el("br"), el("span", { class: "muted small" }, x.detail || "")),
        x.action_link ? el("a", { class: "button secondary", href: x.action_link }, x.action_label || "Open") : null)) : el("li", { class: "muted" }, none));
    }
  }

  /* ---------- one file with everything entered ---------- */
  $("export").addEventListener("click", async () => {
    try {
      const data = await DK.api("GET", "/returns/data/export", null, "export_return_data");
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 1)], { type: "application/json" }));
      const a = el("a", { href: url, download: "return-by.json" });
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { DK.showError($("file-out"), e); }
  });
  $("import-file").addEventListener("change", async (ev) => {
    const file = ev.target.files[0], box = $("file-out");
    if (!file) return;
    try {
      let data;
      try { data = JSON.parse(await file.text()); } catch (e) { throw new Error("That file is not JSON."); }
      const res = await DK.api("POST", "/returns/data/import", { data }, "import_return_data");
      fill(box, el("p", {}, res.stores_added.length + " set(s) of rules and " + res.orders_added.length + " order(s) loaded."),
        res.problems.length ? el("div", { class: "notice warn" }, el("ul", { class: "rules" }, res.problems.map((p) => el("li", {}, p.what + ": " + p.problem)))) : null);
      await loadStores(); await loadOrders();
    } catch (e) { DK.showError(box, e); }
    ev.target.value = "";
  });

  /* ---------- open a saved result by id (?result=<id>) ---------- */
  async function openResult(id) {
    out.replaceChildren(el("p", { class: "muted" }, "Opening…"));
    try {
      await DK.ensureSession();
      const r = await DK.raw("GET", "/results/" + encodeURIComponent(id));
      if (r.product && r.product !== "returnby") throw new Error("That result belongs to another tool.");
      lastPayload = r.data && r.data.order_key ? { order_key: r.data.order_key } : null;
      render(r);
    } catch (e) { DK.showError(out, e); }
  }

  /* ---------- batch import (POST /returns/batch) ---------- */
  const batchOut = document.getElementById("batch-out");
  document.getElementById("batch-go").addEventListener("click", async () => {
    const sources = [];
    for (const f of Array.from(document.getElementById("batch-files").files || [])) {
      sources.push({ kind: /\.eml$/i.test(f.name) ? "eml" : "paste", text: await f.text() });
    }
    document.getElementById("batch-text").value.split(/^\s*---\s*$/m).map((t) => t.trim()).filter(Boolean)
      .forEach((t) => sources.push({ kind: "paste", text: t }));
    if (!sources.length) { batchOut.replaceChildren(el("div", { class: "notice warn" }, "Open files or paste emails first.")); return; }
    batchOut.replaceChildren(el("p", { class: "muted" }, "Checking " + sources.length + " order(s)…"));
    try {
      const res = await DK.api("POST", "/returns/batch", { sources, remind: document.getElementById("batch-remind").checked, prompted }, "import_orders_batch");
      batchOut.replaceChildren(el("p", {}, res.imported + " checked, " + res.failed + " not read."),
        el("ul", { class: "plain" }, res.results.map((x) => el("li", { class: "todo" },
          x.error ? el("span", {}, "Order " + (x.index + 1) + ": " + x.error)
            : el("span", {}, DK.badge(x.status), " ", (x.merchant || "Store not recognized") + " · " + x.items + " item(s)" + (x.next ? " · " + x.next : "")),
          x.result_id ? el("button", { type: "button", class: "secondary", onclick: () => openResult(x.result_id) }, "Open") : null))),
        el("p", { class: "muted small" }, res.note));
      loadOrders();
    } catch (e) { DK.showError(batchOut, e); }
  });

  /* ---------- start ---------- */
  loadDraft();
  (async () => {
    try { await loadStores(); await loadOrders(); } catch (e) { DK.showError($("stores"), e); }
    if (query.get("result")) openResult(query.get("result"));
    else if (query.get("order")) run({ order_key: query.get("order") });
  })();
})();
