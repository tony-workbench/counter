/* Store Policy Book: add a store, check each value beside its sentence, save, look up, compare versions. */
(function () {
  "use strict";
  const { el, fill, api, badge, drafts, header, footer, showError } = DK;
  header("policybook");
  footer();
  const $ = (id) => document.getElementById(id);
  const form = $("add-form"), ask = $("lookup-form"), note = $("note-form");
  drafts.bind("policybook.add", form);

  let stores = [];
  let editing = null;        // version_id of the saved version being edited
  let entered = {};          // the values the buyer typed, by field; everything else stays as the text reads
  let reading = null;        // what the service read from the text last

  const formData = (f) => Object.fromEntries([...f.elements].filter((x) => x.name).map((x) => [x.name, x.value.trim()]));
  const plain = (label) => label.replace(/^\d+\s+/, "");
  const COVERS = (scope) => scope.length > 1 ? "online and in store" : scope[0] === "store" ? "in store" : "online";

  /* ---------- which part of the page is open ---------- */
  let addTitle = "Add a store's policy";
  function show(view) {
    $("page-h").textContent = view === "add" ? addTitle : "What does the store's policy say?";
    $("add-lead").classList.toggle("hidden", view !== "add" || Boolean(editing));
    $("add").classList.toggle("hidden", view !== "add");
    $("book").classList.toggle("hidden", view !== "book");
    $("cancel-add").classList.toggle("hidden", !stores.length);
    $("import-form").classList.toggle("hidden", Boolean(editing));
  }
  async function loadStores() {
    stores = (await api("GET", "/policies/stores", {}, "list_stores")).stores;
    DK.folded($("stores-box"), stores.length);      // an empty list is not drawn; a full one stays folded until asked for
    $("store-names").replaceChildren(...stores.map((s) => el("option", { value: s.name })));
    $("stores").replaceChildren(...stores.map((s) => el("li", { class: "todo" },
      el("button", { type: "button", class: "link", onclick: () => ask4(s.name) }, s.name),
      el("span", { class: "muted small" }, s.versions === 1 ? "1 version" : s.versions + " versions"))));
  }
  function openAdd(values, message) {
    editing = null; entered = {}; reading = null;
    form.reset(); $("review").replaceChildren();
    for (const [k, v] of Object.entries(values || {})) if (form.elements[k]) form.elements[k].value = v || "";
    addTitle = "Add a store's policy";
    $("name").readOnly = false;
    fill($("add-note"), message ? el("p", { class: "notice info" }, message) : null);
    show("add");
    (values && values.name ? form.elements.text : form.elements.name).focus({ preventScroll: true });
  }
  async function openEdit(versionId) {
    try {
      const v = await api("GET", "/policies/version", { version_id: versionId }, "view_policy_version");
      openAdd({ name: v.merchant_name, url: v.source_url, text: v.text, effective_date: v.effective_from_basis === "entered_by_you" ? v.effective_from : "",
                channel: v.channel_scope.length > 1 ? "both" : v.channel_scope[0] });
      editing = versionId;
      addTitle = "Edit " + v.merchant_name;
      for (const f of v.fields) if (f.source === "you" && f.status !== "not_entered") entered[f.group] = { status: f.status, value: f.value };
      show("add");
      await read();
    } catch (e) { showError($("hist-body"), e); }
  }

  /* ---------- read the text, check the values ---------- */
  async function read() {
    reading = await api("POST", "/policies/read", { ...formData(form), fields: entered }, "read_policy_text");
    renderReview();
  }
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    $("review").replaceChildren();
    DK.run($("go"), "Reading\u2026", async () => { await read(); $("review").scrollIntoView({ behavior: "smooth", block: "start" }); });
  });
  // one marked example (assets/examples.js) goes into the form and is read like anything pasted
  $("example").addEventListener("click", () => {
    openAdd(CounterExamples.policybook());
    form.requestSubmit();
  });
  form.elements.text.addEventListener("input", () => { if (reading) { reading = null; $("review").replaceChildren(); } });
  form.elements.effective_date.addEventListener("input", () => { if (reading) renderReview(); });
  $("cancel-add").addEventListener("click", () => { editing = null; drafts.clear("policybook.add"); show("book"); });

  function quotes(f) {
    const q = f.evidence.length ? f.evidence : f.passages;
    return q.map((e) => el("div", { class: "quote small" }, "“" + e.quote + "”"));
  }
  function fieldCard(f, onEdit) {
    const known = f.status === "stated" || f.status === "explicitly_not_offered";
    return el("article", { class: "card field", "aria-label": plain(f.label) },
      el("div", { class: "field-head" }, el("h3", {}, plain(f.label)),
        f.source_text ? el("span", { class: "badge " + (f.source === "you" ? "info" : "ok") }, f.source_text)
          : el("span", { class: "badge warn" }, f.status === "conflicting" ? "Choose one" : "Your turn")),
      el("p", { class: "rule" }, f.summary.replace(/_/g, " ")),
      quotes(f),
      onEdit ? el("button", { type: "button", class: "secondary", onclick: (ev) => onEdit(f, ev.target.closest("article")) }, known ? "Correct it" : "Enter the value") : null);
  }
  const silent = (f) => f.status === "not_entered" || (f.status === "not_stated" && f.source !== "you");
  function fieldList(views, onEdit) {
    const shown = views.filter((f) => !silent(f)), rest = views.filter(silent);
    return [shown.length ? el("div", { class: "fields" }, shown.map((f) => fieldCard(f, onEdit))) : null,
      rest.length ? el("div", { class: "panel" }, el("h3", {}, onEdit ? (rest[0].status === "not_entered" ? "Not entered yet" : "Not found in your text")
        : "Not checked: " + (rest[0].status === "not_entered" ? "not entered yet" : "not found in the policy text")),
        onEdit ? el("div", { class: "fields" }, rest.map((f) => el("article", { class: "gap", "aria-label": plain(f.label) }, el("span", {}, plain(f.label)),
          el("button", { type: "button", class: "secondary", onclick: (ev) => onEdit(f, ev.target.closest("article")) }, "Enter"))))
          : [el("p", {}, rest.map((f) => plain(f.label)).join(" · ")), el("p", { class: "muted small" }, "To add one, use Edit on the version below.")]) : null];
  }
  function dateLine() {
    const typed = form.elements.effective_date.value, t = reading.effective;
    if (typed && typed !== t.date) return el("p", {}, "In effect since " + typed + " ", el("span", { class: "badge info" }, "entered by you"));
    if (t.date) return el("div", {}, el("p", {}, "In effect since " + t.date + " ", el("span", { class: "badge ok" }, "from your text")),
      t.quote ? el("div", { class: "quote small" }, "“" + t.quote + "”") : null);
    return el("p", { class: "notice warn" }, "The text gives no start date. Enter it above, or the lookup cannot tell whether this version applied.");
  }
  function renderReview() {
    const n = reading.fields.filter((f) => f.status === "stated" || f.status === "explicitly_not_offered").length;
    const turn = reading.fields.filter((f) => f.status === "needs_reading" || f.status === "conflicting").length;
    const out = el("div", { "aria-live": "polite" });
    const save = el("button", { type: "button" }, editing ? "Save the changes" : "Save to your book");
    save.addEventListener("click", () => DK.run(save, "Saving\u2026", async () => {
      const r = await api("POST", "/policies/save", { ...formData(form), fields: entered, ...(editing ? { version_id: editing } : {}) }, "save_policy");
      drafts.clear("policybook.add");
      editing = null;
      await loadStores();
      await ask4(r.merchant_name, r.channel_scope[0], r.effective_from);
    }, out));
    fill($("review"), el("h2", {}, (n === 1 ? "1 value" : n + " values") + (turn ? ", " + turn + " for you to read" : "")),
      dateLine(), fieldList(reading.fields, openEditor), el("div", { class: "row acts" }, save), out);
  }

  /* ---------- enter a value by hand ---------- */
  const START = [["", "Not said"], ["purchase", "Purchase"], ["delivery", "Delivery"], ["pickup", "Pickup"], ["ship", "Shipping"]];
  const DAYS = [["", "Not said"], ["calendar", "Calendar days"], ["business", "Business days"]];
  const ACTION = [["", "Not said"], ["request", "Ask for the return"], ["ship", "Send it back"], ["deliver", "Get it to the store"]];
  const FREE = [["", "Not said"], ["free", "Free"], ["fee", "Costs a fee"]];
  const EDITORS = {
    return_window: { parts: [["days", "Days", "int"], ["start_event", "Counted from", START], ["first_day_counts", "Day 1 is", [["", "Not said"], ["true", "That same day"], ["false", "The day after"]]],
      ["final_action", "By the last day you must", ACTION], ["day_type", "Kind of days", DAYS]] },
    category_exceptions: { list: true, parts: [["category", "Item", "text"], ["days", "Days", "int"], ["start_event", "Counted from", START], ["opened", "Applies", [["", "Always"], ["opened", "Once opened"]]],
      ["seller", "Sold by", [["any", "Anyone"], ["third_party", "Independent sellers"]]], ["channel", "Return it", [["any", "Any way"], ["store", "Only in store"], ["online", "Only online"]]], ["condition", "Condition", "text"]] },
    holiday_extension: { parts: [["purchase_from", "Bought from (MM-DD)", "text"], ["purchase_to", "Bought until (MM-DD)", "text"], ["fixed_deadline", "Return by (MM-DD)", "text"],
      ["combine", "With the usual window", [["not_stated", "Not said"], ["later_of", "The later date counts"], ["replace", "This date replaces it"], ["add", "Days are added"]]]] },
    membership_extension: { list: true, parts: [["tier", "Membership", "text"], ["extra_days", "Extra days", "int"], ["total_days", "Or total days", "int"]] },
    non_returnable: { list: true, parts: [["label", "Item", "text"], ["condition", "Only when", "text"], ["exceptions", "Except", "words"]] },
    price_adjustment: { parts: [["window_days", "Days after purchase", "int"], ["compared_against", "Compared with", [["own_price_same_item", "The store's own lower price"], ["competitor_same_item", "A competitor's price"]]],
      ["proof", "Proof", [["", "Not said"], ["receipt", "Receipt"], ["competitor_ad", "Competitor's ad"]]], ["max_claims", "Claims per item", "int"]] },
    refund_method: { parts: [["original_payment", "Original payment", "method"], ["store_credit", "Store credit", "method"], ["gift_card", "Gift card", "method"], ["pdays", "Paid within (days)", "int"], ["ptype", "Kind of days", DAYS]] },
    return_fees: { parts: [["mail_shipping", "By mail", FREE], ["fee", "Mail fee", "money"], ["store", "In store", FREE], ["rcat", "Restocking fee on", "text"], ["rpct", "Restocking fee (%)", "int"]] },
    warranty: { parts: [["responsible", "Who handles a claim", [["manufacturer", "The manufacturer"], ["store_then_manufacturer", "The store first, then the manufacturer"], ["manufacturer_only_store_declines", "Only the manufacturer; the store declines"]]], ["store_days", "Days with the store", "int"]] },
  };
  // the stored value and the flat values of the form
  function toForm(g, v) {
    if (!v) return {};
    if (g === "refund_method") return { ...Object.fromEntries(v.methods.map((m) => [m, true])), pdays: v.processing && v.processing.days, ptype: v.processing && v.processing.day_type };
    if (g === "return_fees") return { ...v, fee: v.mail_fee ? DK.plainAmount(v.mail_fee.minor, v.mail_fee.currency) : "", rcat: v.restocking[0] && v.restocking[0].category, rpct: v.restocking[0] && v.restocking[0].percent };
    return v;
  }
  function fromForm(g, x, old) {
    if (g === "refund_method") return { methods: ["original_payment", "store_credit", "gift_card"].filter((m) => x[m]), processing: x.pdays === null ? null : { days: x.pdays, day_type: x.ptype } };
    if (g === "return_fees") return { mail_shipping: x.mail_shipping, store: x.store, mail_fee: x.fee === null ? null : fee(x.fee, old && old.mail_fee ? old.mail_fee.currency : "USD"),
      restocking: [...(x.rcat || x.rpct !== null ? [{ category: x.rcat, percent: x.rpct }] : []), ...((old && old.restocking) || []).slice(1)] };
    if (g === "return_window") return { ...x, first_day_counts: x.first_day_counts === null ? null : x.first_day_counts === "true" };
    return x;
  }
  // a typed fee, read in its currency's own decimals (assets/app.js): the one the stored fee has, or the one its symbol names
  function fee(text, currency) {
    const a = DK.amount(text, currency);
    if (!a) throw new Error("Mail fee must be an amount such as " + DK.plainAmount(695, currency) + ".");
    return { minor: a.minor, currency: a.currency };
  }
  function inputFor([key, label, kind], value, id) {
    const v = value === null || value === undefined ? "" : String(value);
    let input;
    if (Array.isArray(kind)) input = el("select", { id, "data-key": key }, kind.map(([k, t]) => el("option", { value: k, selected: k === v }, t)));
    else if (kind === "method") input = el("input", { id, "data-key": key, type: "checkbox", checked: value === true });
    else input = el("input", { id, "data-key": key, type: kind === "int" ? "number" : "text", min: kind === "int" ? "0" : null, inputmode: kind === "money" ? "decimal" : null,
      value: kind === "words" ? (value || []).join(", ") : v });
    return el("div", { class: kind === "method" ? "tick" : null }, kind === "method" ? [input, el("label", { for: id }, label)] : [el("label", { for: id }, label), input]);
  }
  function valueOf(input, kind, label) {
    if (kind === "method") return input.checked;
    const v = input.value.trim();
    if (kind === "words") return v ? v.split(",").map((w) => w.trim()).filter(Boolean) : [];
    if (!v) { if (input.validity && input.validity.badInput) throw new Error(label + " must be a whole number."); return null; }
    if (kind === "int") { if (!/^\d+$/.test(v)) throw new Error(label + " must be a whole number."); return Number(v); }
    if (kind === "money") return v;                    // read by fee(), in the currency it belongs to
    return v;
  }
  function openEditor(f, card) {
    const g = f.group, spec = EDITORS[g], out = el("div", { "aria-live": "polite" });
    const what = el("select", { id: "ed-" + g, "aria-label": plain(f.label) }, [["stated", "The store's rule is"], ["explicitly_not_offered", "The store does not offer this"], ["not_stated", "The policy does not say"]]
      .map(([k, t]) => el("option", { value: k, selected: k === (f.status === "explicitly_not_offered" ? k : f.status === "not_stated" && f.source === "you" ? k : "stated") }, t)));
    const old = f.status === "stated" ? f.value : null;
    const items = spec.list ? (old && old.length ? old.slice() : [null]) : [old];
    const rows = el("div", {});
    let count = 0;
    const addRow = (item) => {
      const n = count++;
      const row = el("div", { class: "pair parts" }, spec.parts.map((p) => inputFor(p, toForm(g, item)[p[0]], "ed-" + g + "-" + n + "-" + p[0])),
        spec.list && n ? el("button", { type: "button", class: "link", onclick: () => row.remove() }, "Remove") : null);
      row.item = item;
      rows.append(row);
    };
    items.forEach(addRow);
    const more = spec.list ? el("button", { type: "button", class: "link", onclick: () => addRow(null) }, "Add another") : null;
    const toggle = () => { rows.classList.toggle("hidden", what.value !== "stated"); if (more) more.classList.toggle("hidden", what.value !== "stated"); };
    what.addEventListener("change", toggle);
    const ed = el("form", { class: "card editor", "aria-label": plain(f.label), novalidate: true }, el("h3", {}, plain(f.label)), quotes(f), what, rows, more,
      el("div", { class: "row acts" }, el("button", { type: "submit" }, "Use this"),
        el("button", { type: "button", class: "secondary", onclick: renderReview }, "Cancel"),
        entered[g] ? el("button", { type: "button", class: "secondary", onclick: () => apply(null) }, "Undo my entry") : null), out);
    async function apply(value) {
      const before = entered;
      entered = { ...entered };
      if (value) entered[g] = value; else delete entered[g];
      try { await read(); } catch (e) { entered = before; showError(out, e); }
    }
    ed.addEventListener("submit", (ev) => {
      ev.preventDefault();
      try {
        if (what.value !== "stated") { apply({ status: what.value }); return; }
        const got = [...rows.children].map((row) => {
          const x = { ...(spec.list && row.item ? row.item : {}) };
          for (const p of spec.parts) x[p[0]] = valueOf(row.querySelector('[data-key="' + p[0] + '"]'), p[2], p[1]);
          return fromForm(g, x, row.item);
        });
        apply({ status: "stated", value: spec.list ? got : got[0] });
      } catch (e) { showError(out, e); }
    });
    toggle();
    card.replaceWith(ed);
  }

  /* ---------- look up ---------- */
  async function ask4(name, channel, date) {
    ask.elements.merchant.value = name;
    if (channel) ask.elements.channel.value = channel;
    if (date !== undefined) ask.elements.date.value = date && date > today() ? date : today();
    ask.elements.seller.value = "first_party";
    show("book");
    await lookup();
  }
  const today = () => { const d = new Date(); return new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10); };
  function lookup() {
    clearAnswer();
    return DK.run($("lookup-go"), "Looking up\u2026", async () => { answer(await api("GET", "/policies", formData(ask), "look_up_policy")); });
  }
  ask.addEventListener("submit", (ev) => { ev.preventDefault(); lookup(); });
  function clearAnswer() { for (const id of ["result", "note-result", "hist-body", "diff-body"]) $(id).replaceChildren(); $("note-box").classList.add("hidden"); $("history").classList.add("hidden"); }

  function answer(r) {
    const d = r.data, known = d.fields.find((f) => f.group === "return_window");
    if (d.lookup === "not_in_book" || d.lookup === "empty_book") {
      openAdd({ name: d.add_store }, (d.add_store || "This store") + " is not in your book yet. Add its policy to look it up.");
      return;
    }
    const third = d.query.seller === "third_party";
    const asked = new Set(d.fields.filter((f) => f.status === "needs_reading" || f.status === "conflicting").map((f) => f.group));   // their own cards say so
    const todo = r.missing.filter((m) => !asked.has(m.field));
    fill($("result"), el("section", { class: "panel result" },
      el("h2", {}, d.merchant_name || d.status_text),
      known ? el("p", { class: "headline" }, third && known.status !== "stated" ? "The seller sets the return window"
        : known.status === "needs_reading" ? "The return window needs your reading" : known.summary.split(";")[0]) : d.merchant_name ? el("p", { class: "headline" }, d.status_text) : null,
      r.stale ? el("div", { class: "notice warn" }, "Out of date: " + r.stale_reason) : null,
      known ? el("p", {}, badge(r.status, d.status_text), " ", (d.effective_from ? "In effect since " + d.effective_from : "No start date") + (d.effective_to ? ", replaced on " + d.effective_to : "") + " · " + COVERS(d.channel_scope)) : null,
      (d.suggestions || []).length ? el("div", { class: "row" }, d.suggestions.map((s) => el("button", { type: "button", class: "secondary", onclick: () => ask4(s.name) }, s.name))) : null,
      todo.length ? el("div", { class: "notice warn" }, el("strong", {}, "Not checked"), el("ul", {}, todo.map((m) => el("li", {}, m.ask + ": " + plain(m.reason))))) : null,
      fieldList(d.fields, null),
      d.source_url ? el("p", { class: "small" }, el("a", { href: d.source_url, rel: "noopener noreferrer", target: "_blank" }, "Open the store's policy page")) : null,
      DK.routeChip(r)));
    $("note-box").classList.toggle("hidden", !(third && d.merchant_id));
    if (d.merchant_id) history(d);
  }

  /* ---------- versions ---------- */
  function history(d) {
    $("history").classList.remove("hidden");
    fill($("hist-body"), d.versions.slice().reverse().map((v) => el("div", { class: "panel ver", "aria-current": v.version_id === d.version_id ? "true" : null },
      el("div", {}, el("strong", {}, v.effective_from ? "Since " + v.effective_from : "No start date"), el("span", { class: "muted small" }, " " + COVERS(v.channel_scope) + (v.version_id === d.version_id ? " · shown above" : ""))),
      el("div", { class: "row" },
        v.previous_version_id ? el("button", { type: "button", class: "secondary", onclick: () => diff(d.merchant_id, v.previous_version_id, v.version_id) }, "What changed") : null,
        el("button", { type: "button", class: "secondary", onclick: () => openEdit(v.version_id) }, "Edit"),
        el("button", { type: "button", class: "danger", onclick: () => remove({ version_id: v.version_id }, { thing: "this version", button: "version", text: "Every answer made from it goes with it. The store and its other versions stay." }) }, "Delete this version")))),
      el("div", { class: "row" }, el("button", { type: "button", class: "secondary", onclick: () => openAdd({ name: d.merchant_name, url: d.versions[d.versions.length - 1].source_url }, "Saved as a new version. The earlier one stays.") }, "Add a newer policy"),
        el("button", { type: "button", class: "danger", onclick: () => remove({ merchant: d.merchant_id }, { thing: "the store \u201c" + d.merchant_name + "\u201d", button: "store", text: "Every version of its policy and every answer made from them go with it. Your other stores stay." }) }, "Delete this store")));
  }
  async function remove(which, words) {
    if (!(await DK.confirmDelete(words))) return;
    try {
      const r = await api("POST", "/policies/delete", which, "delete_policy");
      const name = ask.elements.merchant.value;
      await loadStores();
      clearAnswer();
      if (!r.store_gone) await ask4(name); else { ask.elements.merchant.value = ""; if (stores.length) show("book"); else openAdd({}); }
    } catch (e) { showError($("diff-body"), e); }
  }
  async function diff(merchant, from, to) {
    try {
      const d = await api("GET", "/policies/diff", { merchant, from, to }, "compare_policy_versions");
      const row = (c) => el("tr", {}, el("th", { scope: "row" }, plain(c.label)), el("td", { "data-when": d.from_effective || "Before" }, c.before_summary.replace(/_/g, " ")), el("td", { "data-when": d.to_effective || "After" }, c.after_summary.replace(/_/g, " ")));
      const table = (rows) => el("table", { class: "difft" }, el("thead", {}, el("tr", {}, el("th", {}, ""), el("th", { scope: "col" }, d.from_effective || "Before"), el("th", { scope: "col" }, d.to_effective || "After"))),
        el("tbody", {}, rows.map(row)));
      fill($("diff-body"), el("section", { class: "panel" }, el("h3", {}, d.changes.length ? "What changed" : d.not_comparable.length ? "No known change" : "Nothing changed"),
        d.changes.length ? table(d.changes) : null,
        d.not_comparable.length ? [el("h3", {}, "Cannot be compared yet"), table(d.not_comparable)] : null));
    } catch (e) { showError($("diff-body"), e); }
  }

  /* ---------- a seller's own note ---------- */
  note.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const q = formData(ask);
    $("note-result").replaceChildren();
    DK.run($("note-go"), "Reading\u2026", async () => {
      const r = await api("POST", "/policies/seller-note", { merchant: q.merchant, date: q.date, channel: q.channel, note_text: note.elements.note_text.value }, "apply_seller_note");
      const own = r.data.order_specific;
      fill($("note-result"), el("p", { class: "headline" }, own.summary || r.data.status_text), own.evidence.map((e) => el("div", { class: "quote small" }, "“" + e.quote + "”")),
        r.missing.length ? el("div", { class: "notice warn" }, el("strong", {}, "Not checked"), el("ul", {}, r.missing.map((m) => el("li", {}, m.ask + ": " + m.reason)))) : null,
        DK.routeChip(r));
    });
  });

  /* ---------- files ---------- */
  document.querySelectorAll("button[data-export]").forEach((b) => b.addEventListener("click", async () => {
    try {
      const out = await api("GET", "/policies/export", { format: b.dataset.export }, "export_policies");
      const a = el("a", { href: URL.createObjectURL(new Blob([out.content], { type: out.content_type })), download: out.filename });
      document.body.append(a); a.click(); a.remove();
    } catch (e) { showError($("import-out"), e); }
  }));
  $("import-file").addEventListener("change", async (ev) => {
    const f = ev.target.files[0];
    if (!f) return;
    try {
      const r = await api("POST", "/policies/import", { file: JSON.parse(await f.text()) }, "import_policies");
      await loadStores();
      clearAnswer();
      show("book");
      $("import-out").replaceChildren(el("p", { class: "notice ok" }, r.added + " added" + (r.already_there ? ", " + r.already_there + " already there" : "")));
    } catch (e) { showError($("import-out"), e instanceof SyntaxError ? new Error("This file is not JSON.") : e); }
    ev.target.value = "";
  });
  $("add-btn").addEventListener("click", () => openAdd({}));

  /* ---------- start: /?merchant=NAME or /?result=ID open the answer directly ---------- */
  (async function start() {
    const p = new URLSearchParams(location.search);
    try {
      await loadStores();
      ask.elements.date.value = today();
      if (p.get("result")) {
        const r = await api("GET", "/results/" + encodeURIComponent(p.get("result")));
        for (const k of ["merchant", "date", "channel", "seller"]) if (r.data.query && r.data.query[k]) ask.elements[k].value = r.data.query[k];
        show("book");
        if (r.data.lookup) answer(r); else if (r.data.merchant_name) await ask4(r.data.merchant_name);
      } else if (p.get("merchant")) await ask4((stores.find((s) => s.merchant_id === p.get("merchant")) || {}).name || p.get("merchant"));
      else if (stores.length) show("book");
      else { show("add"); if (!form.elements.name.value) form.elements.name.focus({ preventScroll: true }); }
    } catch (e) { show(stores.length ? "book" : "add"); showError($(stores.length ? "result" : "review"), e); }
  })();
})();
