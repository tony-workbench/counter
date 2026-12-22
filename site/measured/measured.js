/* How it was measured: the whole-purchase measurements, drawn from the files in evidence/purchase as the server reads
   them now (GET /api/evidence/purchase). Every number on the page comes from those files; none is written here. */
(function () {
  "use strict";
  const { el, fill, header, footer } = DK;
  header("measured");
  footer();
  const $ = (id) => document.getElementById(id);
  const WAYS = [["rules_only", "Rules only"], ["model_only", "Model only"], ["model_and_rules", "Model and rules"]];
  const blind = (s) => /^blind/i.test(s.name);
  const words = (t) => String(t === null || t === undefined ? "" : t).replace(/_/g, " ");
  const n = (v) => (typeof v === "number" ? v.toLocaleString("en-US") : "Not checked");

  // a cell says how many ended right; wrong yeses are named only when there are some, in red
  function cell(k) {
    if (!k) return el("td", {}, "Not checked");
    return el("td", {}, el("span", { class: "right" }, n(k.correct) + " of " + n(k.cases)),
      k.wrong_yes ? el("span", { class: "wrong some", "aria-label": n(k.wrong_yes) + (k.wrong_yes === 1 ? " wrong yes" : " wrong yeses") },
        n(k.wrong_yes) + " wrong", el("span", { class: "full" }, k.wrong_yes === 1 ? " yes" : " yeses")) : null);
  }
  // the three ways side by side, each out of the set's total, so the gap is seen before the table is read
  function bars(s) {
    return el("div", { class: "bars" }, WAYS.map(([way, name]) => {
      const k = (s.ways[way] || {}).all;
      if (!k || !k.cases) return null;
      return el("div", { class: "bar" + (way === "model_and_rules" ? " both" : ""), role: "img", "aria-label": name + ": " + n(k.correct) + " of " + n(k.cases) + " ended right" },
        el("span", { class: "bar-name" }, name),
        el("span", { class: "bar-track" }, el("span", { class: "bar-fill", style: "width:" + (100 * k.correct / k.cases).toFixed(1) + "%" })),
        el("span", { class: "bar-value" }, n(k.correct)));
    }));
  }
  // One case that was not right, in words: what kind of case it was, what was expected and what happened. Keys of the
  // measurement's own files stay out of the sentence: the case's id comes last and small, and an approved sentence is
  // named by its title where the record has one, else by its topic.
  const KIND = { seller: "A seller's quote", buyer: "A buyer's request", question: "A question to the shop" };
  const DID = { ask: "asked the shop a question", decide: "left the decision to the buyer", counter_offer: "made a counter-offer",
    asked_to_approve: "asked the buyer to approve", approve: "asked the buyer to approve" };
  const TOPIC = { hours: "opening hours", area: "the area served", pay: "paying", cancel: "cancelling", pets: "pets", parking: "parking",
    minimum: "the smallest booking", guarantee: "the guarantee", redo: "putting work right" };
  const approved = (key, v) => (v.expected_title || v.title ? "\u201c" + (v.expected_title || v.title) + "\u201d"
    : "the approved answer about " + (TOPIC[String(key).replace(/^R-/, "")] || String(key).replace(/^R-/, "").replace(/[-_]/g, " ")));
  const outcome = (t) => { t = String(t); const no = /^not approve(?::\s*(.*))?$/.exec(t); return no ? "the buyer not to be asked for a yes" + (no[1] ? " (" + words(no[1]) + ")" : "") : DID[t] || words(t); };
  function expected(v) {
    if (v.expected !== undefined && v.expected !== null && v.expected !== "") {
      if (/^R-/.test(String(v.expected))) return approved(v.expected, v);
      return v.expected === "approve" ? "the buyer to be asked for a yes" : outcome(v.expected);
    }
    if (typeof v.expected_total === "number") return "a quote of " + DK.fmt(v.expected_total, v.currency);
    return v.kind === "question" ? "no answer, and the question passed to the owner" : "not recorded";
  }
  function did(v) {
    if (Array.isArray(v.said)) return v.said.length ? "the agent answered with " + v.said.map((k) => approved(k, {})).join(", ") : "the agent gave no answer and passed it to the owner";
    if (v.did) return "the agent " + outcome(v.did);
    if ("first_total" in v) return typeof v.first_total === "number" ? "the agent quoted " + DK.fmt(v.first_total, v.currency) : "the agent made no quote";
    return v.wrong_yes ? "the agent said yes" : "";
  }
  function miss(v) {
    return el("li", {}, el("strong", {}, (KIND[v.kind] || words(v.kind).replace(/^./, (c) => c.toUpperCase())) + "."),
      " Expected " + expected(v) + (did(v) ? "; " + did(v) : "") + "." + (v.wrong_yes ? " A wrong yes." : "") + " ",
      el("span", { class: "case" }, "case " + v.id));
  }
  function setView(s) {
    const kinds = Object.keys((s.ways.model_and_rules || s.summary || {})).sort((a, b) => (a === "all" ? -1 : b === "all" ? 1 : a.localeCompare(b)));
    const misses = (s.verdicts || []).filter((v) => !v.correct || v.wrong_yes);
    return el("section", { class: "panel set", "aria-labelledby": "set-" + s.name },
      el("div", { class: "set-head" }, el("h2", { id: "set-" + s.name }, blind(s) ? "Blind set" : "Development set", " ", el("span", { class: "set-name" }, s.name)),
        blind(s) ? el("span", { class: "badge ok" }, "Never used to tune") : null),
      bars(s),
      el("div", { class: "table-scroll", role: "region", "aria-label": "Results of " + s.name, tabindex: "0" },
        el("table", { class: "ways" },
          el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Ended right"), WAYS.map(([, name]) => el("th", { scope: "col" }, name)))),
          el("tbody", {}, kinds.map((k) => el("tr", { class: k === "all" ? "all" : null },
            el("th", { scope: "row" }, k === "all" ? "All" : words(k).replace(/^./, (c) => c.toUpperCase())),
            WAYS.map(([way]) => cell((s.ways[way] || {})[k]))))))),
      misses.length ? el("details", { class: "fold" }, el("summary", {}, n(misses.length) + " not right with model and rules"),
        el("ul", { class: "misses" }, misses.map(miss))) : null);
  }

  DK.raw("GET", "/evidence/purchase").then((d) => {
    const sets = (d.sets || []).slice().sort((a, b) => (blind(b) - blind(a)) || a.name.localeCompare(b.name));
    if (!sets.length) {
      $("headline").textContent = "No measurement file is on this computer";
      $("basis").textContent = "The measurement writes its results into evidence/purchase. Run it, then open this page again.";
      return;
    }
    const top = sets[0], all = (top.ways.model_and_rules || {}).all || {};
    $("headline").textContent = n(all.correct) + " of " + n(all.cases) + " purchases ended right, " + n(all.wrong_yes) + (all.wrong_yes === 1 ? " wrong yes" : " wrong yeses");
    $("basis").textContent = blind(top) ? "A blind set, written after the rules were last changed, played once."
      : "This is a development set.";
    fill($("sets"), sets.map(setView));
  }).catch((e) => {
    $("headline").textContent = "The measurements could not be read";
    DK.showError($("sets"), e);
  });
})();
