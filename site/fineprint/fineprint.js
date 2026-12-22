/* Fine Print page: paste your contract, read it with the clause cards beside the text, add a missing page, set a notice
   reminder from your own date, compare two versions, and keep, delete or save what you entered. Uses the shared kit (window.DK). */
(function () {
  "use strict";
  const { el, put, fill, api, raw, evidenceList, missingList, envelopeFooter, showError } = DK;
  const $ = (id) => document.getElementById(id);
  const out = $("out");
  const form = $("paste");
  DK.header("fineprint");
  DK.footer();
  DK.drafts.bind("fineprint", form);

  const LABELS = { to_check: "To check", to_confirm: "To confirm", to_verify: "To verify", partial: "Some pages not read",
    no_flags: "No clause flagged", negated: "Does not apply here", ok: "Done", needs_input: "Needs your input" };
  const TONES = { to_check: "info", to_confirm: "warn", to_verify: "warn", partial: "warn", no_flags: "info", negated: "off", ok: "ok", needs_input: "warn" };
  const sbadge = (status) => el("span", { class: "badge " + (TONES[status] || "info"), role: "status" }, LABELS[status] || status);
  const PAGE_BREAK = /^\s*-{3,}\s*page\s*break\s*-{3,}\s*$/gim;

  let state = { result: null, doc: null, selected: null };
  let documents = [];

  function download(name, text, type) {
    const a = el("a", { href: URL.createObjectURL(new Blob([text], { type })), download: name });
    document.body.append(a); a.click(); a.remove();
  }
  function status(msg) { fill(out, el("p", { class: "muted", role: "status" }, msg)); }
  function top() { out.scrollIntoView({ block: "start" }); }
  // what is missing is said right after the control it belongs to, never in the browser's own box; no message clears it
  const notes = new WeakMap();
  function note(anchor, message, tone) {
    let box = notes.get(anchor);
    if (!box || !box.isConnected) { box = el("div", { class: "field-note", "aria-live": "polite" }); anchor.after(box); notes.set(anchor, box); }
    if (!message) return fill(box);
    fill(box, el("div", { class: "notice " + (tone || "bad"), role: tone ? "status" : "alert" }, message));
  }
  function remember(id) {   // keep the open result in the address, leaving its other parts alone
    const u = new URLSearchParams(location.search);
    u.set("result", id); u.delete("doc"); u.delete("add");
    history.replaceState(null, "", "?" + u.toString());
  }

  /* ---------------- read ---------------- */
  // opened from "Your purchases and links": the next contract you read joins that linked purchase
  let linkId = new URLSearchParams(location.search).get("handoff");
  if (linkId) form.before(el("p", { class: "notice info", id: "link-note" }, "Linked purchase: the next contract you read joins the purchase of the link you accepted."));

  // the button that reads is busy until the result is drawn; a failure is said beside it, with "Try again" (DK.run)
  function review(payload) {
    fill(out);
    if (linkId && payload.text && !payload.handoff_id) { payload = Object.assign({}, payload, { handoff_id: linkId }); linkId = null; }
    return DK.run($("go"), "Reading\u2026", async () => {
      const r = await api("POST", "/clauses/review", payload, "review_clauses");
      await show(r);
      loadDocs(); loadTodos();
    });
  }

  async function show(r, changes, still) {
    const d = await api("POST", "/fineprint/document", { document_ref: r.data.document_ref, version: r.data.document_version }, "read_document");
    state = { result: r, doc: d, selected: null };
    remember(r.result_id);
    render(changes);
    if (!still) top();
  }

  function headline(d) {
    if (d.cards.length) return d.cards.length + (d.cards.length === 1 ? " clause to check" : " clauses to check");
    const secs = d.missing_sections || [];
    if (d.unread_pages.length || secs.length) return "Not all of the contract was given: nothing flagged in the parts read";
    return "None of the eight kinds of clause found";
  }

  function render(changes) {
    const r = state.result, d = r.data;
    // an attachment already named under "Not checked" is not said a second time
    const loose = d.missing_attachments.filter((m) => !(r.missing || []).some((x) => (x.reason || "").includes(m.note.replace(/\.$/, ""))));
    const head = el("section", { class: "panel", id: "result", "aria-labelledby": "res-h" },
      el("p", {}, sbadge(r.status), " ", el("span", { class: "muted" }, d.document_title)),
      el("h2", { id: "res-h", class: "answer" }, headline(d)),
      d.cards.length ? el("p", {}, [...new Set(d.cards.map((c) => c.type_label))].join(" · ")) : null,
      !d.cards.length && d.unread_pages.length ? el("p", {}, "Pages " + d.unread_pages.join(", ") + " were not read. Add their text to check them too.") : null,
      (d.missing_sections || []).length ? el("div", { class: "notice warn" }, el("strong", {}, "Sections referred to but not given: " + d.missing_sections.map((m) => m.section).join(", ")),
        el("ul", {}, d.missing_sections.map((m) => el("li", {}, m.note + " Paste it and read the contract again.")))) : null,
      r.stale ? el("div", { class: "notice warn" }, "This result is out of date: " + (r.stale_reason || "")) : null,
      changes ? changesBox(changes) : null,
      d.unread_pages.length ? addPageForm(d) : null,
      missingList((r.missing || []).filter((m) => !/^(?:page|section)_[\d.]+$/.test(m.field))),   // unread pages and sections are shown above
      loose.length ? el("div", { class: "notice warn" }, loose.map((m) => el("p", {}, m.note + " Paste it and read the contract again."))) : null,
      d.conflicts.length ? el("div", { class: "notice warn" }, el("strong", {}, "Passages that change or contradict each other (both shown on the cards):"),
        el("ul", {}, d.conflicts.map((c) => el("li", {}, c.detail + " Pages " + c.pages.join(" and ") + ".")))) : null);
    const cards = el("div", { class: "cards-pane", role: "group", "aria-label": "Clause cards" },
      d.cards.length ? d.cards.map((c) => cardView(c, false)) : el("p", {}, "No clause of the eight kinds was found in the pages read."),
      d.negated.length ? el("details", {}, el("summary", {}, d.negated.length + " passage(s) that say a clause does not apply"),
        d.negated.map((c) => cardView(c, true))) : null);
    const reader = el("section", { class: "panel" }, el("div", { class: "grid wide-left reader" },
      el("div", {}, el("h3", {}, "Your text"), el("div", { class: "doc", id: "doc", tabindex: "0", "aria-label": "Your contract text" })),
      el("div", {}, el("h3", {}, "Clauses"), cards)));
    fill(out, head, reader, toolsPanel(),
      el("section", { class: "panel" }, el("details", {}, el("summary", {}, "Evidence (" + r.evidence.length + ")"), evidenceList(r.evidence)),
        el("p", { class: "muted small" }, "Every quote is an exact slice of your text, checked again before it is shown."),
        el("p", { class: "muted small" }, d.disclaimer), envelopeFooter(r)));
    renderDoc();
  }

  function changesBox(c) {
    return el("div", { class: "notice info" }, el("strong", {}, "What changed after your correction"),
      el("ul", { class: "changes small" }, (c.changes || []).slice(0, 12).map((x) => el("li", {}, x.field + ": " + JSON.stringify(x.before) + " → " + JSON.stringify(x.after)))));
  }

  function addPageForm(d) {
    const sel = el("select", { id: "addpage-n" }, d.unread_pages.map((n) => el("option", { value: n }, "Page " + n)));
    const text = el("textarea", { id: "addpage-t", placeholder: "Paste the text of this page" });
    return el("div", { class: "notice warn" }, el("strong", {}, "Pages not read: " + d.unread_pages.join(", ") +
      (d.stated_page_count ? " (the contract says it has " + d.stated_page_count + " pages)" : "")),
      el("label", { for: "addpage-n" }, "Page"), sel, el("label", { for: "addpage-t" }, "Its text"), text,
      el("div", { class: "btnrow" }, el("button", { type: "button", onclick: () => {
        if (!text.value.trim()) { text.focus(); return note(text, "Paste the text of the page first."); }
        addPages({ document_ref: d.document_ref, pages: [{ page: Number(sel.value), kind: "text", text: text.value }] });
      } }, "Add the page and read again")));
  }

  async function addPages(payload) {
    status("Adding the page and reading again…");
    try {
      await api("POST", "/fineprint/documents", payload, "register_document");
      await review({ document_ref: payload.document_ref });
    } catch (e) { showError(out, e); }
  }

  function cardView(c, negated) {
    const where = "Page " + c.page + (c.page_end !== c.page ? "–" + c.page_end : "") + (c.section ? ", section " + c.section : "") +
      (c.locator ? ", line " + c.locator.line : "") + (c.attachment ? " (" + c.attachment + ")" : "");
    const btn = el("button", { type: "button", class: "card clause", "data-card": c.card_id,
      "aria-pressed": state.selected === c.card_id ? "true" : "false", onclick: () => select(c) },
      el("div", { class: "head" }, el("strong", {}, c.type_label), negated ? sbadge("negated") : sbadge(c.status), el("span", { class: "where" }, where)),
      el("div", {}, c.summary),
      el("div", { class: "orig" }, "“" + c.quote + "”"),
      el("dl", { class: "kv small" }, el("dt", {}, "Triggered when"), el("dd", {}, c.trigger || DK.notChecked(null, "the clause does not say when; ask the other side")),
        el("dt", {}, "What happens"), el("dd", {}, c.consequence || DK.notChecked(null, "the clause does not say what follows; ask the other side"))),
      c.ask_next.length ? [el("strong", { class: "small" }, "Ask next"), el("ul", { class: "asks small" }, c.ask_next.map((q) => el("li", {}, q)))] : null,
      (c.reasons || []).length ? el("p", { class: "small muted" }, c.reasons.join(" ")) : null,
      (c.exceptions || []).length ? el("p", { class: "small" }, "Exception: " + c.exceptions.map((x) => "“" + x.text + "” (page " + x.page + ")").join("; ")) : null);
    return el("div", {}, btn, negated ? null : cardActions(c));
  }

  function cardActions(c) {
    const rp = c.reminder_plan;
    if (!rp) return null;
    const box = el("div", { class: "row small under-pick" });
    const anchor = ((c.checks.days_ahead || {}).anchor) || "renewal";
    if (rp.status === "needs_date" || rp.status === "needs_confirmation" || rp.status === "invalid_date") {
      const inp = el("input", { type: "date", "aria-label": "Date of the " + anchor });
      put(box, el("label", {}, "Date of the " + anchor + ": ", inp), " ",
        el("button", { type: "button", class: "secondary", onclick: () => correct({ ["anchor_dates." + c.card_id]: inp.value }, box) }, "Use this date"),
        rp.candidate_dates ? el("p", {}, "Dates in the contract: " + rp.candidate_dates.join(", ") + ". Confirm one before a reminder is made.") : null);
    } else if (rp.status === "ready_to_confirm") {
      const ok = el("input", { type: "checkbox", id: "conf-" + c.card_id });
      box.append(el("p", {}, "Send the notice by " + rp.due_date + " (" + anchor + " " + rp.anchor_date + "). Reminder on " + rp.remind_on + "."),
        el("label", { for: "conf-" + c.card_id }, ok, " I checked this date"), " ",
        el("button", { type: "button", onclick: () => remind(c, rp, ok.checked, box) }, "Set reminder"));
    }
    return box;
  }

  async function remind(c, rp, confirmed, row) {
    if (!confirmed) return note(row, "Tick the box once you have checked the date.");
    note(row);
    try {
      const res = await api("POST", "/fineprint/reminders", { result_id: state.result.result_id, card_id: c.card_id, anchor_date: rp.anchor_date, confirm: true }, "set_contract_reminder");
      download(res.data.ics_filename, res.data.ics, "text/calendar");
      loadTodos();
      if (c.type === "cancellation") linkOffer();
    } catch (e) { showError(out, e); }
  }

  function select(c) {
    state.selected = c.card_id;
    document.querySelectorAll(".clause").forEach((b) => { const on = b.dataset.card === c.card_id; b.classList.toggle("selected", on); b.setAttribute("aria-pressed", on ? "true" : "false"); });
    renderDoc();
    const m = document.querySelector("#doc mark.hit");
    if (m) m.scrollIntoView({ block: "center", behavior: "smooth" });
  }

  function renderDoc() {
    const box = $("doc");
    if (!box || !state.doc) return;
    const r = state.result, d = state.doc, text = d.text;
    const marks = [];
    const c = r.data.cards.concat(r.data.negated).find((x) => x.card_id === state.selected);
    if (c) for (const i of c.evidence) { const e = r.evidence[i]; if (e && e.text_range) marks.push({ a: e.text_range[0], b: e.text_range[1], hit: i === c.evidence[0] }); }
    else for (const k of r.data.cards) { const e = r.evidence[k.evidence[0]]; if (e && e.text_range) marks.push({ a: e.text_range[0], b: e.text_range[1], hit: false }); }
    marks.sort((x, y) => x.a - y.a);
    const nodes = [];
    for (const p of d.pages) {
      nodes.push(el("span", { class: "page-break", id: "page-" + p.page }, "Page " + p.page + (p.read ? "" : " · not read")));
      if (!p.read || !p.range) continue;
      let pos = p.range[0];
      const end = p.range[1];
      for (const m of marks) {
        const a = Math.max(m.a, pos), b = Math.min(m.b, end);
        if (b <= a) continue;
        if (a > pos) nodes.push(text.slice(pos, a));
        nodes.push(el("mark", { class: m.hit ? "hit" : null }, text.slice(a, b)));
        pos = b;
      }
      if (pos < end) nodes.push(text.slice(pos, end));
    }
    box.replaceChildren(...nodes);
  }

  /* ---------------- corrections, questions, delete ---------------- */
  async function correct(corrections, row) {
    if (Object.values(corrections).some((v) => v === "" || v === null)) return note(row, "Enter a date first.");
    status("Reading again with your date…");
    try {
      const c = await raw("POST", "/results/" + state.result.result_id + "/correct", { corrections });
      await show(c.result, c);
      loadDocs(); loadTodos();
    } catch (e) { showError(out, e); }
  }

  function toolsPanel() {
    const renewal = el("input", { type: "date", id: "renewal" });
    return el("section", { class: "panel", "aria-labelledby": "tools-h" }, el("h2", { id: "tools-h" }, "Next steps"),
      el("div", { class: "grid two" },
        el("div", {}, el("h3", {}, "Questions before signing"),
          el("div", { class: "btnrow" },
            el("button", { type: "button", onclick: () => exportQ("markdown") }, "Download the questions"),
            el("button", { type: "button", class: "secondary", onclick: () => exportQ("json") }, "As JSON")),
          el("label", { for: "renewal" }, "Renewal date, if you know it"), renewal,
          el("div", { class: "btnrow" }, el("button", { type: "button", class: "secondary", onclick: (ev) => correct({ renewal_date: renewal.value }, ev.currentTarget.parentNode) }, "Use this date"))),
        el("div", {}, el("h3", {}, "Delete this contract"),
          el("p", { class: "small" }, "Deletes your text and every result, quote and reminder made from it."),
          el("button", { type: "button", class: "danger", onclick: () => purge(state.result.data.document_ref, state.result.data.document_title) }, "Delete this contract"))));
  }

  async function exportQ(fmt) {
    try {
      const e = await api("POST", "/fineprint/questions/export", { result_id: state.result.result_id, format: fmt }, "export_questions");
      if (fmt === "markdown") download(e.filename, e.markdown, "text/markdown");
      else download(e.filename.replace(/\.md$/, ".json"), JSON.stringify(e.json, null, 2), "application/json");
    } catch (err) { showError(out, err); }
  }

  async function purge(ref, title) {
    if (!(await DK.confirmDelete({ thing: "the contract \u201c" + title + "\u201d", button: "contract",
      text: "Your text and every result, quote and reminder made from it go with it. Your other contracts stay." }))) return;
    try {
      const p = await api("POST", "/fineprint/purge", { document_ref: ref, confirm: "purge" }, "purge_document");
      if (state.result && state.result.data.document_ref === ref) {
        state = { result: null, doc: null, selected: null };
        history.replaceState(null, "", location.pathname);
      }
      fill(out, el("div", { class: "notice " + (p.complete ? "ok" : "warn"), role: "status" },
        el("strong", {}, p.complete ? "Deleted \u201c" + title + "\u201d and everything made from it." : p.summary)));
      loadDocs(); loadTodos();
    } catch (e) { showError(out, e); }
  }

  /* ---------------- optional: keep the contract with a subscription record you enter ---------------- */
  function linkOffer() {
    if ($("link-box")) return;
    const name = el("input", { type: "text", id: "sub-name", placeholder: "Name of the subscription" });
    const cycle = el("select", { id: "sub-cycle" }, el("option", { value: "monthly" }, "Monthly"), el("option", { value: "yearly" }, "Yearly"));
    const consent = el("input", { type: "checkbox", id: "link-consent" });
    const box = el("section", { class: "panel", id: "link-box", "aria-labelledby": "link-h" }, el("h2", { id: "link-h" }, "Keep this with a subscription record"),
      el("p", { class: "small" }, "Optional. Only the notice period, the notice method and the contract version are kept with it, never the text."),
      el("div", { class: "pair" }, el("div", {}, el("label", { for: "sub-name" }, "Subscription"), name), el("div", {}, el("label", { for: "sub-cycle" }, "Billed"), cycle)),
      el("label", { for: "link-consent" }, consent, " Keep this record here"),
      el("div", { class: "btnrow" }, el("button", { type: "button", onclick: async (ev) => {
        const row = ev.currentTarget.parentNode;
        if (!name.value.trim()) { name.focus(); return note(row, "Enter the name of the subscription."); }
        if (!consent.checked) return note(row, "Tick the box to keep the record.");
        note(row);
        try {
          const imp = await api("POST", "/fineprint/subscriptions/import", { consent: true, record: { service_name: name.value.trim(), billing_cycle: cycle.value } }, "import_subscription_record");
          const prop = await api("POST", "/fineprint/subscriptions/link", { result_id: state.result.result_id, subscription_record_id: imp.subscription_record_id }, "link_subscription");
          const dec = await api("POST", "/fineprint/subscriptions/confirm", { handoff_id: prop.handoff_id, accept: true, subscription_record_id: imp.subscription_record_id }, "confirm_subscription_link");
          box.append(el("div", { class: "notice ok" }, "Kept with " + name.value.trim() + ": contract version " + dec.link.contract_version_kept + "."), proofForm(dec.link_id));
        } catch (e) { showError(box, e); }
      } }, "Keep it")));
    out.append(box);
  }

  function proofForm(linkId) {
    const t = el("textarea", { id: "proof", placeholder: "The notice you sent, or its confirmation" });
    return el("div", {}, el("label", { for: "proof" }, "Proof of your notice"), t,
      el("button", { type: "button", class: "secondary", onclick: async (ev) => {
        const button = ev.currentTarget;
        try { await api("POST", "/fineprint/notice-proof", { link_id: linkId, text: t.value, method: "letter" }, "add_notice_proof"); note(button, "Kept with the record.", "ok"); }
        catch (e) { note(button, e.message); }
      } }, "Keep proof"));
  }

  /* ---------------- your contracts ---------------- */
  async function loadDocs() {
    try {
      documents = (await api("GET", "/fineprint/documents", null, "list_documents")).documents;
    } catch (e) { return showError($("docs"), e); }
    DK.folded($("docs-box"), documents.length);            // an empty list is not drawn: its sentence stays for a screen reader
    if (!documents.length) {
      fill($("docs"), el("p", { class: "muted" }, "None yet. A contract appears here once you read one."));
    } else {
      fill($("docs"), documents.map((x) => el("div", { class: "doc-row" },
        el("span", {}, x.review ? sbadge(x.review.status) : null, " ", el("strong", {}, x.title),
          el("span", { class: "muted small" }, " · " + x.page_count + (x.page_count === 1 ? " page" : " pages") +
            (x.review ? " · " + x.review.clauses + (x.review.clauses === 1 ? " clause" : " clauses") : ""))),
        el("span", { class: "row" },
          el("button", { type: "button", class: "secondary", onclick: () => open(x) }, "Open"),
          el("button", { type: "button", class: "danger", "aria-label": "Delete contract " + x.title, onclick: () => purge(x.document_ref, x.title) }, "Delete contract")))));
    }
    const two = documents.length >= 2;
    $("cmp-box").classList.toggle("hidden", !two);
    if (two) for (const [id, pick] of [["cmp-a", 1], ["cmp-b", 0]]) {
      fill($(id), documents.map((x, i) => el("option", { value: x.document_ref, selected: i === pick ? "" : null }, x.title)));
    }
  }

  async function open(x) {
    if (!x.review) return review({ document_ref: x.document_ref });
    status("Opening…");
    try { await show(await api("GET", "/results/" + encodeURIComponent(x.review.result_id))); }
    catch (e) { showError(out, e); }
  }

  $("cmp-go").addEventListener("click", async () => {
    const a = $("cmp-a").value, b = $("cmp-b").value;
    const row = $("cmp-go").parentNode;
    if (a === b) return note(row, "Pick two different contracts.");
    note(row);
    status("Comparing the two versions…");
    try { showCompare(await api("POST", "/fineprint/compare", { a: { document_ref: a }, b: { document_ref: b } }, "compare_versions")); top(); }
    catch (e) { showError(out, e); }
  });

  function showCompare(r) {
    const side = (s) => s ? el("div", {}, el("div", { class: "small muted" }, "Page " + s.page + (s.section ? ", section " + s.section : "")), el("div", { class: "q" }, "“" + s.quote + "”")) : el("span", { class: "muted" }, "(none)");
    remember(r.result_id);
    fill(out, el("section", { class: "panel", id: "result" }, el("p", {}, sbadge(r.status), " ", el("span", { class: "muted" }, r.data.a.title + " → " + r.data.b.title)),
      el("h2", { class: "answer" }, r.data.headline),
      el("table", { class: "cmp" }, el("thead", {}, el("tr", {}, ["Change", "Older", "Newer"].map((h) => el("th", { scope: "col" }, h)))),
        el("tbody", {}, r.data.clauses.map((row) => el("tr", {}, el("td", { "data-label": "Change" }, el("strong", {}, row.change), el("div", { class: "small" }, row.detail)), el("td", { "data-label": "Older" }, side(row.a)), el("td", { "data-label": "Newer" }, side(row.b)))))),
      el("details", {}, el("summary", {}, "Paragraph changes (" + r.data.text_changes.length + ")"),
        el("ul", { class: "small" }, r.data.text_changes.map((t) => el("li", {}, t.change + ": " + t.a.map((x) => "older p." + x.page + " “" + x.text + "”").join(" ") + " " + t.b.map((x) => "newer p." + x.page + " “" + x.text + "”").join(" "))))),
      el("p", { class: "notice info" }, r.data.next_step), envelopeFooter(r)));
  }

  async function loadTodos() {
    try {
      const t = await api("GET", "/todos");
      DK.folded($("todos"), t.today.length);
      fill($("today"), t.today.map((x) => el("li", { class: "todo" }, el("span", {}, el("strong", {}, x.title), el("br"), el("span", { class: "muted small" }, x.detail || "")),
        x.action_link ? el("a", { class: "button secondary", href: x.action_link }, x.action_label || "Open") : null)));
    } catch (e) { /* the list is optional */ }
  }

  /* ---------------- save or load a file ---------------- */
  $("export").addEventListener("click", async () => {
    try {
      const data = await api("GET", "/fineprint/data/export", null, "export_documents");
      const a = el("a", { href: URL.createObjectURL(new Blob([JSON.stringify(data, null, 1)], { type: "application/json" })), download: "fineprint.json" }, "fineprint.json");
      fill($("file-out"), el("p", {}, "Your file is ready: ", a));
      a.click();
    } catch (e) { showError($("file-out"), e); }
  });
  $("import-file").addEventListener("change", async (ev) => {
    const file = ev.target.files[0];
    if (!file) return;
    try {
      const data = JSON.parse(await file.text());
      const res = await api("POST", "/fineprint/data/import", { data }, "import_documents");
      fill($("file-out"), el("p", {}, res.documents_reviewed.length + " contract(s) read again."),
        res.problems.length ? el("ul", { class: "small" }, res.problems.map((p) => el("li", {}, p.what + ": " + p.problem))) : null);
      loadDocs(); loadTodos();
    } catch (e) { showError($("file-out"), e); }
  });

  /* ---------------- the form ---------------- */
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const f = form.elements;
    const text = f.text.value.replace(PAGE_BREAK, "\f");
    if (!text.trim()) { f.text.focus(); return note(f.text, "Paste the contract text first."); }
    note(f.text);
    const payload = { text, title: f.title.value.trim() || "My contract" };
    if (f.pages.value.trim()) payload.page_range = f.pages.value.trim();
    if (f.renewal_date.value) payload.renewal_date = f.renewal_date.value;
    review(payload);
  });

  // one marked example (assets/examples.js) goes into the form and is read like anything pasted
  $("example").addEventListener("click", () => {
    const f = form.elements;
    f.pages.value = ""; f.renewal_date.value = "";
    for (const [k, val] of Object.entries(CounterExamples.fineprint())) f[k].value = val;
    form.requestSubmit();
  });

  /* ---------------- start ---------------- */
  const params = new URLSearchParams(location.search);
  if (params.get("result")) {
    status("Opening…");
    api("GET", "/results/" + encodeURIComponent(params.get("result"))).then((r) => {
      if (r && r.data && Array.isArray(r.data.cards)) return show(r, null, true);
      if (r && r.data && Array.isArray(r.data.clauses)) return showCompare(r);
      fill(out, el("section", { class: "panel" }, el("p", {}, sbadge(r.status), " ", (r.data && r.data.summary) || ""), envelopeFooter(r)));
    }).catch((e) => showError(out, e));
  } else if (params.get("doc")) {
    review({ document_ref: params.get("doc") });
  }
  loadDocs();
  loadTodos();
})();
