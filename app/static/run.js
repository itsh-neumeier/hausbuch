/* Rechnungslauf: Sonderpositionen, Live-Vorschau und Rückfrage „in die Vorlage?“ */
(function () {
  const list = document.querySelector("[data-extras]");
  const form = document.getElementById("run-form");
  let next = 1000;

  let timer = 0, seq = 0;
  const refresh = () => {
    if (!form) return;
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const my = ++seq;
      try {
        const r = await fetch("/admin/billings/run/preview", { method: "POST", body: new FormData(form) });
        const html = await r.text();
        if (r.ok && !r.redirected && my === seq) document.getElementById("run-preview").innerHTML = html;
      } catch (e) { /* offline: letzte Vorschau bleibt stehen */ }
    }, 250);
  };

  document.addEventListener("click", (e) => {
    if (list && e.target.closest("[data-extra-add]")) {
      const box = document.createElement("div");
      box.innerHTML = document.getElementById("extra-tpl").innerHTML.replaceAll("__i__", next++);
      const row = box.firstElementChild;
      list.append(row);
      narrow();
      row.querySelector("[data-name]").focus();
    }
    const del = e.target.closest("[data-extra-del]");
    if (del) { del.closest("[data-extra]").remove(); refresh(); }
  });

  // „Rechnung an“: nicht gewählte Parteien in Tabelle und Sonderpositionen ausblenden
  const to = document.querySelector("[data-run-to]");
  const narrow = () => {
    if (!to) return;
    const ids = [...to.querySelectorAll("input:checked")].map((i) => i.value);
    document.querySelectorAll("[data-party]").forEach((el) => { el.hidden = ids.length > 0 && !ids.includes(el.dataset.party); });
  };
  if (to) { to.addEventListener("change", narrow); narrow(); }
  if (!form) return;

  form.addEventListener("input", refresh);
  const head = document.getElementById("run-head");
  head.addEventListener("change", (e) => {
    if (e.target.name !== "month") head.elements.month.disabled = true;  // passenden Monat neu vorschlagen
    head.requestSubmit();
  });

  const dialog = document.getElementById("keep-dialog");
  let asked = false;
  form.addEventListener("submit", (e) => {
    const btn = e.submitter;
    if (!asked && form.elements.save_template.checked) {
      const rows = [...form.querySelectorAll("[data-extra]")].filter(
        (r) => r.querySelector("[data-name]").value.trim() && r.querySelector("[data-tpl]").value !== "1");
      if (rows.length) {
        e.preventDefault();
        const box = dialog.querySelector("[data-keep-list]");
        box.replaceChildren(...rows.map((r) => {
          const label = document.createElement("label"), cb = document.createElement("input");
          label.className = "check";
          cb.type = "checkbox";
          cb.checked = r.querySelector("[data-keep]").value === "1";
          label.append(cb, " " + r.querySelector("[data-name]").value.trim());
          return label;
        }));
        dialog.returnValue = "cancel";
        dialog.addEventListener("close", () => {
          if (dialog.returnValue !== "ok") return;
          box.querySelectorAll("input").forEach((cb, i) => { rows[i].querySelector("[data-keep]").value = cb.checked ? "1" : ""; });
          asked = true;
          form.requestSubmit(btn);
          asked = false;
        }, { once: true });
        dialog.showModal();
        return;
      }
    }
    if (btn && btn.dataset.ask) {
      const total = form.querySelector("[data-run-total]");
      if (!confirm(btn.dataset.ask + (total ? "\nSumme: " + total.textContent : ""))) e.preventDefault();
    }
  });
})();
