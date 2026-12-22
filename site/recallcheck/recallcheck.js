/* Recall Check page: your label, the notices you entered, the result states, corrections, saved labels, batch, your data. */
(function () {
  "use strict";
  const { el, put, fill, api, badge, drafts, evidenceList, missingList, envelopeFooter, showError } = DK;
  DK.header("recallcheck");
  DK.footer();

  const $ = (id) => document.getElementById(id);
  const params = new URLSearchParams(location.search);
  const STATE_TEXT = { met: ["ok", "Met"], missing: ["warn", "Missing"], differs: ["info", "Differs"], near: ["warn", "Near: differs slightly"],
    manual_review: ["warn", "Check by hand"], not_given: ["off", "Not given (optional)"] };
  const KINDS = { child_product: "children's product", consumer_product: "consumer product", child_car_seat: "child car seat", vehicle: "vehicle",
    food: "food", drug: "medicine" };
  let current = null;        // last check result
  let notices = [];          // this workspace's notices
  let pages = [];            // the official search pages
  let editing = null;        // the notice being changed, or null while adding

  // Scroll to a new part only after the person has clicked or typed. A page opened from a link stays at its top.
  let userActed = false;
  for (const t of ["pointerdown", "keydown"]) document.addEventListener(t, () => { userActed = true; }, { capture: true, once: true });
  function bringIntoView(n) { if (userActed) n.scrollIntoView({ behavior: "smooth", block: "start" }); }

  function field(prefix, [name, label, hint, kind]) {
    const id = prefix + name, attrs = { id, name, autocomplete: "off", placeholder: hint || null };
    return el("div", { class: kind === "long" ? "wide" : null }, el("label", { for: id }, label),
      kind === "long" ? el("textarea", Object.assign(attrs, { rows: "3" })) : el("input", Object.assign(attrs, { type: "text" })));
  }

  /* ---------- 1. the label ---------- */
  const F = { brand: ["brand", "Brand"], product: ["product_name", "Product name"], model: ["model", "Model number"], lot: ["lot", "Lot code"],
    serial: ["serial", "Serial number"], date: ["production_date", "Made on", "YYYY-MM-DD or YYYY-MM"], upc: ["upc", "UPC"], best: ["best_by", "Best by", "YYYY-MM-DD"] };
  const LABEL_FIELDS = {
    child_product: [F.brand, F.product, F.model, F.lot, F.serial, F.date, F.upc],
    consumer_product: [F.brand, F.product, F.model, F.lot, F.serial, F.date, F.upc],
    child_car_seat: [F.brand, ["product_name", "Seat name"], F.model, F.date],
    vehicle: [["make", "Make"], ["model", "Model"], ["model_year", "Model year", "YYYY"]],
    food: [F.brand, F.product, F.lot, F.best, F.upc],
    drug: [F.brand, F.product, F.lot, ["best_by", "Expires", "YYYY-MM-DD"], F.upc],
  };
  const labelForm = $("label-form"), category = $("category");
  const values = Object.assign({}, drafts.load("recallcheck-label") || {});      // kept in this browser while you type

  function keep() { drafts.save("recallcheck-label", values); }
  function drawLabel() {
    if (!LABEL_FIELDS[values.category]) values.category = "child_product";
    category.value = values.category;
    $("label_text").value = values.label_text || "";
    if (values.label_text) $("paste-box").open = true;
    fill($("label-fields"), LABEL_FIELDS[values.category].map((f) => field("l-", f)));
    for (const i of $("label-fields").querySelectorAll("input")) i.value = values[i.name] || "";
    drawWhere(); if (notices.length) drawNotices();
  }
  function setLabel(next) {
    for (const k of Object.keys(values)) delete values[k];
    Object.assign(values, next);
    keep(); drawLabel();
  }
  labelForm.addEventListener("input", (ev) => {
    const t = ev.target;
    values[t.name] = t.value;
    if (t === category) { drawLabel(); if (!$("notice-form").classList.contains("hidden") && !editing) openForm(null); }
    if (t.name === "label_text") readLabelText(t.value);
    keep();
  });
  labelForm.addEventListener("submit", (ev) => { ev.preventDefault(); check(); });
  $("clear-label").addEventListener("click", () => setLabel({ category: values.category }));

  // Lines such as "Model: X" or "LOT X" fill the empty boxes; the person sees and can change every one of them.
  const NAMES = [["best_by", "best by|best before|use by|exp(?:iry|ires|iration)?(?: date)?"], ["production_date", "production date|manufactured(?: on)?|date of manufacture|made on|mfd|mfg(?: date)?|dom"],
    ["model_year", "model year|year"], ["model", "model(?: number| no\\.?)?|mod\\."], ["serial", "serial(?: number| no\\.?)?|s\\/n"], ["lot", "lot(?: code| number| no\\.?)?|batch(?: code| no\\.?)?"],
    ["upc", "upc"], ["make", "make"], ["brand", "brand"], ["product_name", "product(?: name)?"]]
    .map(([name, words]) => ({ name, re: new RegExp("^\\s*(?:" + words + ")\\s*(?::|#|\\s)\\s*(\\S.*?)\\s*$", "i") }));
  let filledIn = {};
  function readLabelText(text) {
    const found = {};
    for (const line of text.split(/\n/)) for (const { name: k, re } of NAMES) {
      const m = line.match(re);
      if (m) { if (!found[k]) found[k] = m[1]; break; }
    }
    if (values.category === "vehicle") { if (!found.make && found.brand) found.make = found.brand; }
    else if (!found.brand && found.make) found.brand = found.make;
    for (const i of $("label-fields").querySelectorAll("input")) {
      if (i.value && i.value !== filledIn[i.name]) continue;         // typed by the person: never replaced
      if (found[i.name] || filledIn[i.name]) { i.value = found[i.name] || ""; values[i.name] = i.value; }
    }
    filledIn = found;
  }
  function identifiers() {
    const ids = {};
    for (const [name] of LABEL_FIELDS[values.category]) if ((values[name] || "").trim()) ids[name] = values[name].trim();
    return ids;
  }

  /* ---------- 2. the notices ---------- */
  const PAGES_FOR = { child_product: ["cpsc_recalls_page"], consumer_product: ["cpsc_recalls_page"], vehicle: ["vin_lookup"], child_car_seat: ["nhtsa_car_seats"],
    food: ["fda_recalls", "fsis_recalls"], drug: ["fda_drug_recalls"] };
  const N = { number: ["number", "Notice number"], title: ["title", "Title"], link: ["link", "Link to the notice", "https://"],
    affected: ["affected", "Which ones are affected", "Copy the sentence about lots, dates or serial numbers, word for word", "long"],
    remedy: ["remedy", "Remedy", "Copy what the notice tells you to do", "long"] };
  const PRODUCT = [N.number, N.title, ["brand", "Brand"], ["product_name", "Product name"], ["models", "Models", "Separate with commas"], N.affected, N.remedy, N.link];
  const BACKGROUND = [N.number, ["title", "Reason"], ["brand", "Recalling firm or brand"], ["product_name", "Product"], N.affected, N.link];
  const NOTICE_FIELDS = { child_product: PRODUCT, consumer_product: PRODUCT, food: BACKGROUND, drug: BACKGROUND,
    child_car_seat: [N.number, N.title, ["brand", "Brand"], ["product_name", "Seat name"], ["models", "Models", "Separate with commas"], N.affected, N.remedy, N.link],
    vehicle: [N.number, ["title", "Component"], ["make", "Make"], ["model", "Model"], ["model_year", "Model years", "YYYY or YYYY-YYYY"], ["affected", "Summary", "Copy it word for word", "long"], N.remedy, N.link] };

  function link(p) { return el("a", { href: p.url, target: "_blank", rel: "noopener" }, p.name); }
  function drawWhere() {
    const mine = (PAGES_FOR[values.category] || []).map((k) => pages.find((p) => p.id === k)).filter(Boolean);
    fill($("where"), mine.length ? ["Find one on ", ...mine.flatMap((p, i) => [i ? " or " : null, link(p)]), ", then add it here."] : null);
  }
  async function loadNotices() {
    const out = await api("GET", "/recalls/notices", null, "list_recall_notices");
    notices = out.notices; pages = out.official_pages;
    drawWhere(); drawNotices();
  }
  // The notices for the kind of product chosen above come first: those are the ones the label is compared with.
  const KIND = { vehicle: "vehicle", child_car_seat: "seat", food: "food", drug: "drug" };
  function drawNotices() {
    const fits = (n) => n.kind === (KIND[values.category] || "product"), shown = [...notices.filter(fits), ...notices.filter((n) => !fits(n))];
    $("delete-notices").disabled = !notices.length;
    fill($("notices"), notices.length > 4 ? el("p", { class: "small muted" }, notices.length + " notices. Scroll to see them all.") : null, notices.length ? el("ul", { class: "plain notice-list" }, shown.map((n) => el("li", {},
      el("details", {}, el("summary", {}, n.title, n.gaps.length ? el("span", { class: "tag" }, "incomplete") : null,
        el("div", { class: "muted small" }, n.source_name + " · " + n.number)),
        el("p", { class: "small muted" }, "Read from your entry:"),
        n.reads.length ? el("ul", { class: "small" }, n.reads.map((x) => el("li", {}, x))) : el("p", { class: "small" }, "Nothing to compare."),
        n.gaps.map((g) => el("p", { class: "notice warn" }, g.charAt(0).toUpperCase() + g.slice(1) + ".")),
        el("div", { class: "row" }, n.link ? el("a", { href: n.link, target: "_blank", rel: "noopener" }, "Open the notice") : null,
          el("button", { type: "button", class: "secondary", onclick: () => edit(n) }, "Edit"),
          el("button", { type: "button", class: "danger", onclick: () => remove(n) }, "Delete this notice"))))))
      : el("p", { class: "empty" }, "No notices yet."));
  }
  function close() { editing = null; $("notice-form").classList.add("hidden"); $("json-form").classList.add("hidden"); $("add-row").classList.remove("hidden"); }
  function open(form) { close(); $("add-row").classList.add("hidden"); fill($("notice-msg")); form.classList.remove("hidden"); }
  function openForm(n) {
    const kind = n ? n.form.category : values.category;
    open($("notice-form")); editing = n;
    $("notice-form").dataset.category = kind;
    $("nf-h").textContent = (n ? "Change this notice: " : "New notice: ") + KINDS[kind];
    fill($("notice-fields"), NOTICE_FIELDS[kind].map((f) => field("n-", f)));
    if (n) for (const i of $("notice-fields").querySelectorAll("input, textarea")) i.value = n.form[i.name] || "";
  }
  function openJson(n) {
    open($("json-form")); editing = n;
    $("jf-h").textContent = n ? "Change this notice" : "Add notices from JSON";
    $("json-text").value = n ? JSON.stringify(n.record, null, 1) : "";
    $("json-file").value = "";
  }
  function edit(n) { if (n.form) openForm(n); else openJson(n); const f = $(n.form ? "notice-form" : "json-form"); bringIntoView(f); f.querySelector("input, textarea").focus({ preventScroll: true }); }
  $("add-form").addEventListener("click", () => { openForm(null); $("n-number").focus({ preventScroll: true }); });
  $("add-json").addEventListener("click", () => { openJson(null); $("json-text").focus({ preventScroll: true }); });
  for (const b of document.querySelectorAll("[data-close]")) b.addEventListener("click", () => { close(); fill($("notice-msg")); });

  function send(body, button) {
    const msg = $("notice-msg");
    fill(msg);
    return DK.run(button, "Saving\u2026", async () => {
      let text;
      if (editing) {
        await api("POST", "/recalls/notices/update", Object.assign({ notice_id: editing.notice_id }, body), "update_recall_notice");
        text = "Notice changed.";
      } else text = added(await api("POST", "/recalls/notices", body, "add_recall_notices"));
      close(); await loadNotices(); outdated();
      fill(msg, el("p", { class: "notice ok" }, text));
    }, msg);
  }
  function added(out) {
    const n = (s) => out.notices.filter((x) => x.state === s).length, count = (k, word) => k ? k + " " + word : null;
    const parts = [count(n("added"), "added"), count(n("updated"), "replaced"), count(n("unchanged"), "already here")].filter(Boolean);
    const skipped = out.skipped.map((s) => (s.label ? "saved label " + s.label : "entry " + s.position) + ": " + s.reason).join("; ");
    if (out.labels) parts.push(count(out.labels, "saved label" + (out.labels === 1 ? "" : "s")));
    return (parts.length ? (out.notices.length ? "Notices: " : "Added: ") + parts.join(", ") : "Everything was already here") + "." + (skipped ? " Not read: " + skipped + "." : "");
  }
  $("notice-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const form = { category: ev.target.dataset.category };
    for (const i of $("notice-fields").querySelectorAll("input, textarea")) form[i.name] = i.value.trim();
    send({ form }, $("notice-go"));
  });
  $("json-file").addEventListener("change", async (ev) => { const f = ev.target.files[0]; if (f) $("json-text").value = await f.text(); });
  $("json-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    if ($("json-text").value.trim()) send({ json: $("json-text").value }, $("json-go"));
    else showError($("notice-msg"), new Error("Paste the JSON or choose a file first."));
  });
  async function remove(n) {
    if (!(await DK.confirmDelete({ thing: "the notice \u201c" + n.title + "\u201d", button: "notice",
      text: "The results, alerts and to-dos that came from it go with it. Your label and your other notices stay." }))) return;
    try {
      await api("POST", "/recalls/notices/delete", { notice_id: n.notice_id }, "delete_recall_notice");
      close(); await loadNotices(); dropResult(); loadSaved();
      fill($("notice-msg"), el("p", { class: "notice ok" }, "Notice deleted."));
    } catch (e) { showError($("notice-msg"), e); }
  }
  // a result on the screen was made with the notices as they were
  function outdated() {
    if (!current || $("old-note")) return;
    $("result").prepend(el("p", { class: "notice warn", id: "old-note" }, "Your notices changed after this check. Check again."));
  }
  function dropResult() { current = null; fill($("result")); $("save").classList.add("hidden"); }

  /* ---------- the check and its result ---------- */
  $("check-btn").addEventListener("click", () => check());
  // one marked example (assets/examples.js): its label goes into the form, its notice is added like one typed, then the label is checked
  $("example").addEventListener("click", () => {
    const ex = CounterExamples.recallcheck();
    setLabel(ex.label);
    editing = null;
    check(async () => {
      await api("POST", "/recalls/notices", { form: ex.notice }, "add_recall_notices");
      close(); await loadNotices();
    });
  });
  // first: what has to be there before the label is compared (the example's own notice)
  function check(first) {
    const out = $("result"), ids = identifiers();
    if (!Object.keys(ids).length && !params.get("handoff")) { showError(out, new Error("Enter at least one value from the label.")); return bringIntoView(out); }
    fill(out);
    const body = { category: values.category, identifiers: ids, label_text: values.label_text || "" };
    if (params.get("handoff")) body.handoff_id = params.get("handoff");
    return DK.run($("check-btn"), "Checking\u2026", async () => {
      $("save").classList.add("hidden");
      if (first) await first();
      current = await api("POST", "/recalls/check", body, "check_recalls");
      renderResult(current); loadSaved();
    });
  }

  // The first table of each kind gets an id, so the page check can find it and picture it (?focus=conditions, ?focus=batch-table).
  function scrollTable(label, table, id) {
    const box = el("div", { class: "table-scroll", role: "region", "aria-label": label, tabindex: "0" }, table);
    if (id && !document.getElementById(id)) box.id = id;
    return box;
  }

  function stateBadge(s) { const [tone, text] = STATE_TEXT[s] || ["info", s]; return el("span", { class: "badge " + tone }, text); }
  const ORIGIN = { label_text: "from the text you pasted", handoff: "from a hand-off you accepted", entered: "entered by you" };

  function conditionTable(c, label) {
    return el("table", { class: "conditions" },
      el("thead", {}, el("tr", {}, ["The notice says", "Your label", "In the notice's words", "Result"].map((h) => el("th", { scope: "col" }, h)))),
      el("tbody", {}, c.conditions.map((x) => el("tr", {},
        el("td", {}, x.notice_condition),
        el("td", {}, x.label_value ? [x.label_value, label[x.field] ? el("div", { class: "small muted nowrap" }, ORIGIN[label[x.field].origin] || "") : null] : DK.notChecked(null, "add the " + String(x.field || "value").replace(/_/g, " ") + " from your label")),
        el("td", {}, x.quote ? el("span", { class: "quote small" }, "\u201c" + x.quote + "\u201d") : el("span", { class: "muted" }, "Not stated in the notice")),
        el("td", {}, stateBadge(x.state), x.note ? el("div", { class: "small muted" }, x.note) : null)))));
  }

  function candidateCard(c, label) {
    return el("div", { class: "card" },
      el("div", { class: "row" }, el("strong", {}, c.title),
        el("span", { class: "badge " + (c.verdict === "matches" ? "bad" : c.verdict === "possible" ? "warn" : "info") }, c.verdict_text)),
      el("div", { class: "small muted" }, c.notice_number, c.entered ? (c.entered === "form" ? " · entered by you" : " · imported by you") : null),
      scrollTable("Notice conditions", conditionTable(c, label), "conditions"),
      c.remedy_quote ? el("div", { class: "remedy" }, el("div", { class: "small muted" }, "What the notice tells you to do:"), "\u201c" + c.remedy_quote + "\u201d") : null,
      c.background_note ? el("p", { class: "notice warn" }, c.background_note) : null,
      c.model_level_only ? el("p", { class: "notice warn" }, "This notice covers a model, not your own vehicle. ",
        el("a", { href: c.vin_lookup, target: "_blank", rel: "noopener" }, "Check your VIN with NHTSA"), ".") : null,
      el("p", { class: "small" }, "Confirm at ", el("a", { href: c.official_link, target: "_blank", rel: "noopener" }, c.official_link_title),
        c.notice_url ? [" · ", el("a", { href: c.notice_url, target: "_blank", rel: "noopener" }, "the notice")] : null));
  }

  function renderResult(r) {
    const d = r.data, kids = [];
    // the verdict is the one big line; the sentence that explains it follows in plain size
    const kind = (DK.STATUS[r.status] || [""])[0];
    kids.push(el("p", { class: "answer " + (["ok", "warn", "bad"].includes(kind) ? kind : "") }, d.status_text),
      r.stale ? el("div", { class: "row" }, badge("stale")) : null,
      r.stale && r.stale_reason ? el("p", { class: "notice warn" }, "Out of date: " + r.stale_reason + ".") : null,
      el("p", {}, d.summary));
    for (const w of d.source_warnings || []) kids.push(el("p", { class: "notice warn" }, w.text,
      w.link ? [" ", el("a", { href: w.link, target: "_blank", rel: "noopener" }, "Open the official page")] : null));
    if (d.handoff && Object.keys(d.handoff.prefill || {}).length) {
      kids.push(el("div", { class: "notice info" }, el("strong", {}, "Suggested from your hand-off, not compared yet: "),
        el("ul", { class: "small" }, Object.entries(d.handoff.prefill).map(([k, v]) => el("li", {}, k.replace(/_/g, " ") + ": " + v.value + " · " + v.why))),
        el("button", { type: "button", class: "secondary", onclick: () => {
          for (const [k, v] of Object.entries(d.handoff.prefill)) if (!values[k]) values[k] = v.value;
          keep(); drawLabel(); $("label-h").scrollIntoView({ behavior: "smooth" });
        } }, "Copy into the label")));
    }
    kids.push(missingList(r.missing.filter((m) => m.blocking && m.field !== "notices")));
    if (d.candidates.length) kids.push(el("h3", {}, "The notice next to your label"), d.candidates.map((c) => candidateCard(c, d.label)));
    if (d.sources_unchecked.length) {
      kids.push(el("div", { class: "notice bad" }, el("strong", {}, "Not checked: "),
        el("ul", {}, d.sources_unchecked.map((u) => el("li", {}, u.source + ": " + u.reason))),
        el("button", { type: "button", onclick: () => check() }, "Try again")));
    }
    kids.push(el("p", { class: "small muted" }, d.snapshot_notice));
    if (d.referrals.length && !d.candidates.length) kids.push(el("p", { class: "small" }, "Official pages: ",
      d.referrals.flatMap((x, i) => [i ? " · " : null, el("a", { href: x.url, target: "_blank", rel: "noopener" }, x.title)])));
    if (r.status !== "needs_input") kids.push(correctionForm(r));
    kids.push(el("details", {}, el("summary", {}, "Evidence (" + r.evidence.length + ")"), evidenceList(r.evidence)),
      envelopeFooter(r),
      el("div", { class: "row" }, el("button", { type: "button", class: "danger", onclick: () => deleteResult(r) }, "Delete this result")));
    fill($("result"), el("div", { class: "panel" }, kids.flat().filter(Boolean)));
    renderSave(r);
    bringIntoView($("result"));
  }
  async function deleteResult(r) {
    if (!(await DK.confirmDelete({ thing: "this result", button: "result", text: "Its evidence and its to-dos go with it. Your label and your notices stay." }))) return;
    try { await api("POST", "/recalls/results/delete", { result_id: r.result_id }, "delete_recall_result"); dropResult(); loadSaved(); } catch (e) { showError($("result"), e); }
  }

  /* ---------- correction: a new result; the old one is marked stale; the page shows what changed ---------- */
  function correctionForm(r) {
    const f = el("form", { class: "row" },
      el("label", { for: "corr-field" }, "Correct a value"),
      el("select", { id: "corr-field" }, LABEL_FIELDS[r.data.category].map(([k, name]) => el("option", { value: k }, name))),
      el("input", { type: "text", id: "corr-value", "aria-label": "Corrected value" }), el("button", { type: "submit", class: "secondary" }, "Recheck"));
    f.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const corrections = {}; corrections["identifiers." + $("corr-field").value] = $("corr-value").value.trim();
      DK.run(f.querySelector("button[type=submit]"), "Checking\u2026", async () => {
        const out = await api("POST", "/results/" + r.result_id + "/correct", { corrections });
        values[$("corr-field").value] = $("corr-value").value.trim(); keep(); drawLabel();
        current = out.result;
        renderResult(current); loadSaved();
        $("result").prepend(el("div", { class: "notice info" }, el("strong", {}, "What changed: "), statusText(out.old_status) + " → " + statusText(out.new_status) + ". The earlier result is marked out of date.",
          el("ul", { class: "small" }, out.changes.filter((c) => !c.field.startsWith("label.")).slice(0, 8).map((c) =>
            el("li", {}, c.field + ": " + JSON.stringify(c.before) + " → " + JSON.stringify(c.after))))));
      });
    });
    return f;
  }

  function statusText(s) { return (DK.STATUS[s] || ["", s])[1]; }

  /* ---------- save a label and choose its alerts ---------- */
  const ALERTS = { new_notice: "When I add a notice that fits it", notice_update: "When a notice that fits it changes" };
  function renderSave(r) {
    const box = $("save");
    box.classList.toggle("hidden", r.status === "incomplete" && !r.data.candidates.length);
    const form = el("form", {}, el("label", { for: "nick" }, "Name"), el("input", { type: "text", id: "nick", maxlength: "80" }),
      el("fieldset", {}, el("legend", {}, "Alerts"), Object.entries(ALERTS).map(([k, text]) =>
        el("label", { class: "check" }, el("input", { type: "checkbox", name: "alert", value: k, checked: true }), " " + text))),
      el("div", { class: "row" }, el("button", { type: "submit" }, "Save label")));
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const alerts = [...form.querySelectorAll("input[name=alert]:checked")].map((x) => x.value);
      DK.run(form.querySelector("button[type=submit]"), "Saving\u2026", async () => {
        await api("POST", "/recalls/items", { category: r.data.category, identifiers: r.data.query.identifiers, nickname: $("nick").value.trim(), alerts, result_id: r.result_id }, "save_recall_item");
        box.classList.add("hidden"); await loadSaved(); $("saved").open = true; bringIntoView($("saved"));
      });
    });
    fill(box, el("h2", { id: "save-h" }, "Save this label"), form, shareBox(r));
  }

  /* a text to share: statuses and conditions only; serial numbers and VINs are left out */
  function shareBox(r) {
    const lines = ["Recall Check: " + r.data.status_text];
    for (const c of r.data.candidates.slice(0, 3)) {
      lines.push("- " + c.notice_number + ": " + c.verdict_text);
      for (const x of c.conditions) if (x.field !== "serial" && x.field !== "vin") lines.push("  " + x.field_name + ": " + (STATE_TEXT[x.state] || ["", x.state])[1]);
    }
    lines.push(r.data.snapshot_notice);
    const text = lines.join("\n");
    return el("details", { class: "more" }, el("summary", {}, "Share without serial numbers"), el("pre", { class: "small" }, text),
      el("button", { type: "button", class: "secondary", onclick: () => navigator.clipboard && navigator.clipboard.writeText(text) }, "Copy"));
  }

  async function loadSaved() {
    try {
      const { items } = await api("GET", "/recalls/items", null, "list_recall_items");
      fill($("items"), items.length ? el("ul", { class: "plain" }, items.map((it) => el("li", {},
        el("strong", {}, it.nickname), el("span", { class: "muted small" }, " · " + KINDS[it.category] + " · alerts " + (it.alerts.length ? "on" : "off")),
        el("div", { class: "row" },
          el("a", { class: "button secondary", href: "/recallcheck/?item=" + it.item_id }, "Check"),
          el("button", { type: "button", class: "secondary", onclick: () => setAlerts(it.item_id, it.alerts.length ? [] : Object.keys(ALERTS)) }, it.alerts.length ? "Turn alerts off" : "Turn alerts on"),
          el("button", { type: "button", class: "danger", onclick: () => delItem(it.item_id) }, "Delete this label"))))) : el("p", { class: "muted" }, "No saved labels yet."));
      const t = await api("GET", "/todos");
      DK.folded($("saved"), items.length + t.today.length + t.handled.length);     // not drawn while empty, folded until asked for
      $("saved").querySelector("summary .count").textContent = items.length + t.today.length ? " (" + (items.length + t.today.length) + ")" : "";
      for (const [key, list] of [["today", t.today], ["handled", t.handled]]) {
        fill($(key), list.length ? list.map((x) => el("li", { class: "todo" },
          el("span", {}, el("strong", {}, x.title), el("br"), el("span", { class: "muted small" }, x.detail || "")),
          x.action_link ? el("a", { class: "button secondary", href: x.action_link }, x.action_label || "Open") : null))
          : el("li", { class: "muted" }, key === "today" ? "Nothing to do." : "Nothing yet."));
      }
      return items;
    } catch (e) { showError($("items"), e); return []; }
  }
  async function setAlerts(id, alerts) { try { await api("POST", "/recalls/alerts", { item_id: id, alerts }, "set_recall_alerts"); loadSaved(); } catch (e) { showError($("items"), e); } }
  async function delItem(id) {
    if (!(await DK.confirmDelete({ thing: "this saved label", button: "label", text: "Its results, alerts and to-dos go with it. Your notices stay." }))) return;
    try { await api("POST", "/recalls/items/delete", { item_id: id }, "delete_recall_item"); dropResult(); loadSaved(); } catch (e) { showError($("items"), e); }
  }

  /* ---------- batch: one label per line, one result each; nothing saved unless asked ---------- */
  const BATCH_COLS = ["ref", "category", "brand", "model", "lot", "serial", "production_date", "product_name"];
  function parseBatch(text) {
    const items = [];
    for (const line of text.split(/\n/)) {
      if (!line.trim()) continue;
      const cells = line.split(",").map((c) => c.trim());
      const it = { identifiers: {} };
      cells.forEach((v, i) => {
        if (!v) return;
        const m = v.match(/^([a-z_]+)=(.*)$/);
        if (m) { it.identifiers[m[1] === "year" ? "model_year" : m[1]] = m[2].trim(); return; }
        const col = BATCH_COLS[i]; if (!col) return;
        if (col === "ref" || col === "category") it[col] = v; else it.identifiers[col] = v;
      });
      if (it.category === "vehicle" && it.identifiers.brand) { it.identifiers.make = it.identifiers.brand; delete it.identifiers.brand; }
      items.push(it);
    }
    return items;
  }
  const batchForm = $("batch-form");
  drafts.bind("recallcheck-batch", batchForm);
  batchForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const out = $("batch-out"), body = { items: parseBatch($("batch-text").value) };
    if ($("batch-save").checked) Object.assign(body, { save: true, alerts: Object.keys(ALERTS) });
    fill(out);
    DK.run($("batch-go"), "Checking\u2026", async () => {
      const b = await api("POST", "/recalls/batch", body, "check_recalls_batch");
      fill(out, el("p", { class: "small" }, b.saved ? "Every label was saved." : "Nothing was saved. Tick the box above to keep the labels."),
        scrollTable("Batch results", el("table", {}, el("thead", {}, el("tr", {}, ["Label", "Result", "Notices", "Not checked", "Saved"].map((h) => el("th", { scope: "col" }, h)))),
          el("tbody", {}, b.items.map((it) => el("tr", {},
            el("td", { class: "nowrap" }, it.ref),
            el("td", { class: it.status === "input_error" ? null : "wide-cell" }, it.status === "input_error" ? "Not checked: " + it.error : it.status_text,
              (it.source_warnings || []).map((w) => el("div", { class: "small muted" }, w.text))),
            el("td", { class: "nowrap" }, (it.matched_notice_numbers || []).join(", ") || (it.candidates || []).map((c) => c.notice_number).join(", ") || (it.status === "input_error" ? "Not checked" : "None matched")),
            el("td", {}, (it.missing || []).map((m) => m.ask || m.reason).join("; ") || (it.status === "input_error" ? "The whole label: correct it and compare again" : "Nothing left out")),
            el("td", {}, it.saved ? el("a", { href: "/recallcheck/?result=" + it.result_id }, "saved") : "no"))))), "batch-table"));
      if (body.save) loadSaved();
    }, out);
  });

  /* ---------- your data: one file with the label and the notices ---------- */
  $("export").addEventListener("click", async () => {
    try {
      const doc = await api("GET", "/recalls/notices/export", null, "export_recall_notices");
      const label = { category: values.category, identifiers: identifiers(), label_text: values.label_text || "" };
      const blob = new Blob([JSON.stringify(Object.assign({ format: doc.format, label }, { notices: doc.notices, saved_labels: doc.saved_labels }), null, 1) + "\n"], { type: "application/json" });
      const a = el("a", { href: URL.createObjectURL(blob), download: "recall-check.json" });
      document.body.append(a); a.click(); a.remove();
      fill($("data-msg"), el("p", { class: "notice ok" }, "Saved as recall-check.json."));
    } catch (e) { showError($("data-msg"), e); }
  });
  $("import").addEventListener("change", async (ev) => {
    const f = ev.target.files[0], msg = $("data-msg"); if (!f) return;
    ev.target.value = "";
    try {
      let doc;
      try { doc = JSON.parse(await f.text()); } catch (e) { throw new Error("This file is not JSON."); }
      const mine = String((doc && doc.format) || "").startsWith("recallcheck-data/"), said = [];
      if (!mine || (doc.notices || []).length || (doc.saved_labels || []).length) said.push(added(await api("POST", "/recalls/notices", { json: doc }, "add_recall_notices")));
      if (mine && doc.label && LABEL_FIELDS[doc.label.category]) {
        const next = { category: doc.label.category, label_text: String(doc.label.label_text || "") };
        for (const [k, v] of Object.entries(doc.label.identifiers || {})) if (typeof v === "string") next[k] = v;
        setLabel(next); said.push("Label opened.");
      }
      await loadNotices(); await loadSaved(); outdated();
      fill(msg, el("p", { class: "notice ok" }, said.join(" ") || "Nothing in this file."));
    } catch (e) { showError(msg, e); }
  });
  $("delete-notices").addEventListener("click", async () => {
    if (!(await DK.confirmDelete({ thing: "every notice", button: "all notices", title: "Delete all notices?",
      text: "The results, alerts and to-dos that came from them go with them. Your label and your saved labels stay." }))) return;
    try {
      await api("POST", "/recalls/notices/delete", { all: true }, "delete_recall_notice");
      close(); await loadNotices(); dropResult(); loadSaved();
      fill($("data-msg"), el("p", { class: "notice ok" }, "All notices deleted."));
    } catch (e) { showError($("data-msg"), e); }
  });

  const EVAL_TITLES = { "eval-200": "200 labels", "two-way": "Words only, next to words checked by rules", injections: "Planted faults and earlier bugs" };
  async function loadEvaluation() {
    const box = $("eval-lines");
    try {
      const ev = await api("GET", "/recalls/evaluation", null, "recall_evaluation_summary");
      fill(box, Object.entries(ev.batches).map(([name, b]) => el("div", {}, el("strong", {}, (EVAL_TITLES[name] || name) + ": "),
        b.state !== "measured" ? "Pending evaluation" : el("ul", {}, b.lines.map((x) => el("li", {},
          (x.numerator == null ? "Pending evaluation" : x.numerator + " of " + x.denominator) + " · " + x.label))))));
    } catch (e) { box.textContent = "Pending evaluation"; }
  }

  /* ---------- entry points: ?result=<id>, ?item=<id>, ?handoff=<id>, ?item_title= ---------- */
  (async function init() {
    if (params.get("item_title") && !values.product_name) { values.product_name = params.get("item_title").slice(0, 120); keep(); }
    drawLabel();
    try { await loadNotices(); } catch (e) { showError($("notices"), e); return; }
    loadEvaluation();
    const items = await loadSaved();
    if (params.get("result")) {
      try {
        current = await api("GET", "/results/" + encodeURIComponent(params.get("result")));
        setLabel(Object.assign({ category: current.data.category, label_text: current.data.query.label_text || "" }, current.data.query.identifiers));
        renderResult(current);
      } catch (e) { showError($("result"), e); }
    } else if (params.get("item")) {
      const it = items.find((x) => x.item_id === params.get("item"));
      if (!it) return showError($("result"), new Error("This saved label is not in your workspace."));
      setLabel(Object.assign({ category: it.category }, it.identifiers));
      await check();
    } else if (params.get("handoff")) await check();
  })();
})();
