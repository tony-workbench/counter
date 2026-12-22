/* Help: delete everything, and the support form. */
(function () {
  const { el, api, header, footer, showError } = DK;
  header("");
  footer();
  document.getElementById("del").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const box = document.getElementById("del-out");
    try {
      await api("POST", "/me/delete", { confirm: document.getElementById("confirm").value.trim() });
      DK.forget();
      box.replaceChildren(el("div", { class: "notice ok" }, "Your workspace was deleted."));
    } catch (e) { showError(box, e); }
  });
  const support = document.getElementById("support");
  if (support) support.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const box = document.getElementById("support-out");
    try {
      const out = await api("POST", "/support", { topic: document.getElementById("topic").value, message: document.getElementById("message").value });
      box.replaceChildren(el("div", { class: "notice ok" }, "Received, reference " + out.reference + ". " + out.note));
    } catch (e) { showError(box, e); }
  });
})();
