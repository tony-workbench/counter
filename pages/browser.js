/* Loaded first on every page of the online version only: COUNTER_BASE is the folder the site is served under, and
   COUNTER_FETCH answers the pages' API calls from worker.js. The program is fetched at the first API call, so the
   first page, which only plays the recorded purchase, starts without it. */
(function () {
  "use strict";
  const here = document.currentScript.src;
  window.COUNTER_BASE = "__BASE__";
  const LIVE = ["counter.live.buyer", "counter.live.shop"];   // the live page's two workspaces (site/live/live.js)
  const waiting = new Map();
  let worker = null, next = 1, broken = null, loading = true, share = 0, closed = "", slow = null;

  // one notice at the bottom of the page: loading with its progress, or a problem that can be closed
  const box = document.createElement("div"), words = document.createElement("span"), bar = document.createElement("progress"), close = document.createElement("button");
  box.className = "engine"; box.hidden = true;
  words.setAttribute("role", "status");
  bar.max = 1; bar.setAttribute("aria-label", "Loading");
  close.type = "button"; close.textContent = "Close"; close.onclick = () => { closed = words.textContent; box.hidden = true; };
  box.append(words, bar, close);
  function show(text, progress) {
    if (text === closed) return;
    if (!box.isConnected) document.body.append(box);
    box.hidden = false;
    bar.hidden = progress === undefined; close.hidden = !bar.hidden;
    if (progress !== undefined) bar.value = progress;
    if (words.textContent !== text) words.textContent = text;
  }
  const LOADING = "Getting Counter ready in your browser";
  const UNSAVED = "This browser does not let the page save data. What you enter is lost when you leave the page.";

  function stop() {
    show(loading ? "Counter could not start in this browser. Reload the page, or run it on your own computer."
      : "Counter stopped working on this page. Reload it to go on; what was saved is still there.");
    loading = false; clearTimeout(slow);
    broken = new Error("Counter is not running on this page. Reload it to go on.");
    for (const { no } of waiting.values()) no(broken);
    waiting.clear();
  }

  function start() {
    worker = new Worker(new URL("worker.js", here), { type: "module" });
    slow = setTimeout(() => { if (loading) show(LOADING, share); }, 700);
    worker.onerror = stop;
    worker.onmessage = ({ data }) => {
      if (data.broken !== undefined) { console.warn(data.broken); return stop(); }
      if (data.progress !== undefined) { share = data.progress; if (loading && !box.hidden) show(LOADING, share); }
      if (data.ready) { loading = false; clearTimeout(slow); if (words.textContent === LOADING) { box.hidden = true; words.textContent = ""; } }
      if (data.saved === false && data.status !== 507) show(UNSAVED);
      const call = waiting.get(data.id);
      if (!call) return;
      waiting.delete(data.id);
      if (call.changes && data.status === 200 && navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});
      call.yes(new Response(JSON.stringify(data.body), { status: data.status, headers: { "Content-Type": "application/json" } }));
    };
  }

  // a change still being worked out would be lost with the page
  window.addEventListener("beforeunload", (e) => { if ([...waiting.values()].some((c) => c.changes)) e.preventDefault(); });

  window.COUNTER_FETCH = (path, opts) => new Promise((yes, no) => {
    if (broken) return no(broken);
    if (!worker) start();
    const h = opts.headers || {}, id = next++, token = (h.Authorization || "").replace(/^Bearer /, "");
    path = path.replace(/^\/api/, "");
    waiting.set(id, { yes, no, changes: opts.method !== "GET" && !/^\/(session\/|route$)/.test(path) });
    // "delete everything" on the help page empties the whole data folder; the live page's "start over" deletes its two workspaces only
    const everything = path === "/me/delete" && !LIVE.some((k) => localStorage.getItem(k) === token);
    worker.postMessage({ id, method: opts.method, path, token, body: opts.body, purpose: h["X-Purpose"], key: h["Idempotency-Key"], everything });
  });
})();
