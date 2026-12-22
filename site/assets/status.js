/* Service status: what is running, and what is switched off. */
(function () {
  const { el, fill, api, header, footer, showError } = DK;
  header("");
  footer();
  const TOOLS = { haggle: "Haggle", fineprint: "Fine Print", policybook: "Store Policy Book", returnby: "Return By", recallcheck: "Recall Check",
    deal: "The counter", quotedesk: "Quote Desk", shopdesk: "Shop Desk", slots: "Slots", scamcheck: "Scam Check", sourcecheck: "Source Check",
    photocheck: "Photo Check", billsplit: "Bill Split", subscriptions: "Subscriptions", memory: "Memory", listing: "Listing",
    captions: "Captions", pitch: "Pitch", testpack: "Test Pack" };
  const SOURCES = { aspca_pet_foods: "ASPCA pet foods list", aspca_plants_cat: "ASPCA plants list for cats", aspca_plants_dog: "ASPCA plants list for dogs",
    cpsc_recalls: "Product recall notices you entered", nhtsa_recalls: "Vehicle recall notices you entered",
    openfda_drug_enforcement: "Drug recall notices you entered", openfda_food_enforcement: "Food recall notices you entered",
    fda_major_allergens: "FDA major food allergens list", scamcheck_brand_domains: "Web addresses of well-known brands" };
  const words = (k) => { const s = String(k || "").replace(/[_-]+/g, " "); return s.charAt(0).toUpperCase() + s.slice(1); };
  const number = (v) => String(v || "").replace(/^.*?-rules-/, "");     // the rules' own number, without the tool's name again
  const STATE = { fresh: "In use", stale: "Out of date", missing: "Not on this computer" };
  const out = document.getElementById("out");
  api("GET", "/status").then((s) => {
    const off = s.switches.filter((w) => w.state !== "on");
    fill(out,
      off.length
        ? [el("p", { class: "answer bad" }, "Switched off or paused"),
          el("ul", { class: "plain" }, off.map((w) => el("li", {}, el("strong", {}, TOOLS[w.target] || SOURCES[w.target] || words(w.target)),
            " \u00b7 " + (w.state === "paused" ? "paused" : "switched off") + (w.reason ? " \u00b7 " + w.reason : ""))))]
        : el("p", { class: "answer ok" }, "Everything is running"),
      el("details", { class: "fold" }, el("summary", {}, "Versions and data sources"),
        el("table", {}, el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Part"), el("th", { scope: "col" }, "Version"))),
          el("tbody", {}, el("tr", {}, el("td", {}, "Counter"), el("td", {}, s.app_version)),
            Object.entries(s.rule_versions).map(([k, v]) => el("tr", {}, el("td", {}, TOOLS[k] || words(k)), el("td", { class: "nowrap" }, number(v)))))),
        s.sources.length ? el("table", {}, el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Data source"), el("th", { scope: "col" }, "State"))),
          el("tbody", {}, s.sources.map((x) => el("tr", {}, el("td", {}, SOURCES[x.source] || words(x.source)), el("td", {}, STATE[x.state] || words(x.state)))))) : null));
  }).catch((e) => showError(out, e));
})();
