/* The online version's stand-in for the server: the same Python program, run by Pyodide inside this browser tab.
   Its data folder lives in this browser's IndexedDB. Nothing a visitor enters is sent anywhere, and no reader
   (model) can be switched on here. */
const TOTAL = Number("__TOTAL_BYTES__"), SKIP = new URL("./", import.meta.url).href;
const HOME = "/counter-data";   // also the name of the IndexedDB database

// real progress: bytes received out of the bytes the build counted
let received = 0;
const plainFetch = self.fetch.bind(self);
self.fetch = async (input, init) => {
  const res = await plainFetch(input, init);
  if (!res.ok || !res.body || !String(res.url).startsWith(SKIP)) return res;
  const counted = res.body.pipeThrough(new TransformStream({
    transform(chunk, out) { received += chunk.byteLength; postMessage({ progress: Math.min(1, received / TOTAL) }); out.enqueue(chunk); },
  }));
  return new Response(counted, { status: res.status, headers: res.headers });
};

let py = null, respond = null, restart = null;

const sync = (load) => new Promise((done) => py.FS.syncfs(load, (err) => done(!err)));   // true when it worked

// one request at a time across every open tab: each reads what the others saved, answers, and saves
const alone = (work) => (navigator.locks ? navigator.locks.request("counter", work) : work());

const START = `
import json, os, shutil, sys
sys.path.insert(0, "/app")
os.environ["COUNTER_HOME"] = "${HOME}"
from counter import server
from counter.core import reminders
from counter.core.ids import now
platform = None

def restart(empty):
    """Open the data folder; with empty, first remove every file in it."""
    global platform
    if empty:
        for name in os.listdir("${HOME}"):
            path = os.path.join("${HOME}", name)
            shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
    kit, platform = server.build()
    kit.db.close()

def respond(method, path, token, raw, purpose, key):
    if not os.path.exists(platform.kit.db.path):   # a new folder, or one whose first save failed
        restart(False)
    kit = platform.kit
    try:
        code, answer = platform.respond(method, path, token, raw, purpose, key)
        if method == "POST":   # what the server's background worker does every few seconds
            try:
                kit.run_queue()
                reminders.deliver_due(kit.db, now().date().isoformat())
            except Exception:
                pass            # tried again after the next request
        return json.dumps([code, answer], default=str)
    finally:
        kit.db.close()          # the whole database is in its file before it is saved
`;

const ready = (async () => {
  const program = getProgram();
  const { loadPyodide } = await import("./__PYODIDE__/pyodide.mjs");
  py = await loadPyodide({ indexURL: new URL("./__PYODIDE__/", import.meta.url).href });
  py.unpackArchive(await program, "zip", { extractDir: "/app" });
  // everything is here: from now on this worker has no way to reach a network
  self.fetch = self.XMLHttpRequest = self.WebSocket = self.EventSource = undefined;
  py.FS.mkdir(HOME);
  py.FS.mount(py.FS.filesystems.IDBFS, {}, HOME);
  py.runPython(START);
  respond = py.globals.get("respond"); restart = py.globals.get("restart");
  await alone(async () => { const loaded = await sync(true); restart(false); if (!loaded || !await sync(false)) postMessage({ saved: false }); });
  postMessage({ ready: true });
})();

async function getProgram() {
  const res = await self.fetch(new URL("./program.zip", import.meta.url));
  if (!res.ok) throw new Error("program.zip: " + res.status);
  return res.arrayBuffer();
}

ready.catch((err) => postMessage({ broken: String(err && err.message || err) }));

const refuse = (message) => [507, { error: "not_saved", message }];

async function answer(d) {
  const loaded = await sync(true);     // false: the browser keeps no data for this page, which then works from memory
  let [status, body] = JSON.parse(respond(d.method, d.path, d.token, d.body || "", d.purpose, d.key));
  const erase = d.everything && d.path === "/me/delete" && status === 200;
  if (erase) restart(true);            // online the folder holds this visitor's data only, so nothing of it stays
  const saved = loaded && await sync(false);
  if (loaded && !saved && d.method === "POST") {   // the next request reads the stored data again, without this change
    [status, body] = refuse("The browser could not save this, so nothing was changed. Its storage may be full.");
  }
  if (erase && !saved) [status, body] = refuse("The browser could not delete the saved data. Clear this site's data in the browser's settings.");
  return { status, body, saved };
}

self.onmessage = async ({ data }) => {
  try { await ready; } catch (err) { return; }       // reported above
  try { postMessage({ id: data.id, ...await alone(() => answer(data)) }); }
  catch (err) { postMessage({ broken: String(err && err.message || err) }); }   // the program itself stopped; it cannot go on
};
