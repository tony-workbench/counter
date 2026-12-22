/* The tools page: route what the user pasted to one of the five tools, and show the to-do list. */
(function () {
  const { el, api, drafts, header, footer, showError } = DK;
  header("tools");
  footer();
  const form = document.getElementById("capture");
  drafts.bind("home", form);
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const out = document.getElementById("route");
    out.replaceChildren(el("p", { class: "muted" }, "Reading…"));
    try {
      const r = await api("POST", "/route", { text: form.paste.value });
      const kids = [];
      if (r.product) {
        kids.push(el("h2", {}, r.label + " → " + r.product),
          el("ol", {}, r.next.map((s) => el("li", {}, s))),
          el("div", { class: "go-row" }, el("a", { class: "button", href: r.page }, "Open " + r.product)),
          el("p", { class: "muted" }, r.note));
      } else {
        kids.push(el("p", {}, r.ask), el("div", { class: "row" }, r.options.map((o) => el("a", { class: "button secondary", href: o.page }, o.label + ": " + o.product))));
      }
      out.replaceChildren(el("div", { class: "panel" }, kids));
    } catch (e) { showError(out, e); }
  });
  async function loadTodos() {
    try {
      const t = await api("GET", "/todos");
      // a list with nothing in it is not drawn (its "Nothing…" line stays for a screen reader); the whole part shows once either has an entry
      document.getElementById("home").classList.toggle("when-empty", !t.today.length && !t.handled.length);
      for (const [key, list] of [["today", t.today], ["handled", t.handled]]) {
        const ul = document.getElementById(key);
        document.getElementById(key + "-box").classList.toggle("when-empty", !list.length);
        ul.replaceChildren(...(list.length ? list.map((x) => el("li", { class: "todo" },
          el("span", {}, el("strong", {}, x.title), el("br"), el("span", { class: "muted" }, x.detail || "")),
          x.action_link ? el("a", { class: "button secondary", href: x.action_link }, x.action_label || "Open") : null))
          : [el("li", { class: "muted" }, key === "today" ? "Nothing to handle today." : "Nothing handled yet.")]));
      }
    } catch (e) { showError(document.getElementById("today"), e); }
  }
  loadTodos();
})();
