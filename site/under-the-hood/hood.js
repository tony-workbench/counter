/* Under the hood: every request this workspace sent off this computer, word for word, newest first; the requests that
   wait for a yes; and the switch "ask me before anything is sent". Reads GET /api/outbound, changes only the switch
   and a waiting request's yes or no. */
(function () {
  "use strict";
  const { el, fill, badge, header, footer } = DK;
  const { request, count, toolName } = CounterRoute;
  header("hood");
  footer();
  const $ = (id) => document.getElementById(id);
  const LIVE = { buyer: "counter.live.buyer", shop: "counter.live.shop" };
  const NAMES = [["tools", "This browser's tools workspace"], ["buyer", "Live: buyer"], ["shop", "Live: shop"]];
  const asked = new URLSearchParams(location.search).get("ws");
  let ws = asked === "buyer" || asked === "shop" ? asked : "tools";
  if (ws !== "tools" && !localStorage.getItem(LIVE[ws])) ws = "tools";

  async function call(method, path, body) {
    let token;
    if (ws === "tools") { await DK.ensureSession(); token = DK.session.token; } else token = localStorage.getItem(LIVE[ws]) || "";
    const opts = { method, headers: { "Content-Type": "application/json", Authorization: "Bearer " + token } };
    if (body !== undefined) opts.body = JSON.stringify(body);
    let res;
    try { res = await DK.ask("/api" + path, opts); } catch (e) { throw new Error("Could not reach the service."); }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.message || "Request failed: " + res.status);
    return data;
  }
  function fail(e) { fill($("error"), el("p", { class: "notice bad", role: "alert" }, e.message || String(e))); }

  // the result a request was made for, opened in place with this workspace's own token
  function resultOf(r) {
    if (!r.result_id) return null;
    const body = el("div", { class: "req-result" }, el("p", { class: "muted small" }, "Opening\u2026"));
    const box = el("details", { class: "req-part" }, el("summary", {}, "The result it was for"), body);
    let opened = false;
    box.addEventListener("toggle", async () => {
      if (!box.open || opened) return;
      opened = true;
      try {
        const res = await call("GET", "/results/" + encodeURIComponent(r.result_id));
        const said = res.data && typeof res.data.summary === "string" ? res.data.summary : "";
        fill(body, el("p", {}, badge(res.status), said ? " " + said : null), DK.missingList(res.missing),
          el("p", { class: "muted small" }, toolName(res.product || r.tool) + " \u00b7 rules " + res.rule_version));
      } catch (e) { fill(body, el("p", { class: "notice bad" }, e.message || String(e))); }
    });
    return box;
  }

  function decide(r, yes) {
    return async () => {
      try { await call("POST", "/outbound/decide", { outbound_id: r.outbound_id, yes }); await load(); } catch (e) { fail(e); }
    };
  }
  function waitingRow(r) {
    if (r.state === "approved") return request(r);
    const row = request(r, el("div", { class: "btnrow" },
      el("button", { type: "button", onclick: decide(r, true) }, "Send this once"),
      el("button", { type: "button", class: "secondary", onclick: decide(r, false) }, "Don't send")));
    const folded = row.querySelector("details.req-part");
    if (folded) folded.open = true;                  // what is being decided is on the page, not behind a click
    return row;
  }

  function draw(d, reader) {
    const n = d.left_this_computer;
    $("count").textContent = count(n, "request", "requests") + " left this computer";
    $("reader").textContent = reader.on ? "A reader is switched on: " + reader.sent_to
      : window.COUNTER_FETCH ? "The online version has no model, so nothing can be sent."      // pages/browser.js: the program runs in this browser
        : "No reader and no live look-up is switched on, so nothing can be sent.";
    $("ask-first").checked = !!d.ask_first;
    $("ask-first").disabled = false;
    const waits = d.requests.filter((r) => r.state === "waiting" || r.state === "approved");
    const stored = d.requests.filter((r) => r.kind === "recorded_reply" && !waits.includes(r));
    const sent = d.requests.filter((r) => !waits.includes(r) && !stored.includes(r));
    $("waiting").hidden = !waits.length;
    fill($("waiting-list"), waits.map(waitingRow));
    $("sent").hidden = !sent.length;
    fill($("sent-list"), sent.map((r) => request(r, resultOf(r))));
    $("stored").hidden = !stored.length;
    fill($("stored-list"), stored.map((r) => request(r, resultOf(r))));
  }

  function picker() {
    const have = NAMES.filter(([k]) => k === "tools" || localStorage.getItem(LIVE[k]));
    $("picker").hidden = have.length < 2;
    fill($("picker"), have.map(([k, name]) => el("button", { type: "button", "aria-pressed": String(k === ws), onclick: () => { ws = k; picker(); load(); } }, name)));
  }

  async function load() {
    fill($("error"));
    try {
      const [d, reader] = await Promise.all([call("GET", "/outbound"), call("GET", "/reader")]);
      draw(d, reader);
    } catch (e) { $("count").textContent = "The list could not be read"; fail(e); }
  }

  $("ask-first").addEventListener("change", async (ev) => {
    try { await call("POST", "/outbound/ask-first", { on: ev.target.checked }); } catch (e) { ev.target.checked = !ev.target.checked; fail(e); }
  });
  picker();
  load();
})();
