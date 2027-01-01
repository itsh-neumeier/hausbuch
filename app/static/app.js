/* PWA (Service Worker, Installieren-Knopf) und mobiles Menü */
(function () {
  if ("serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
  }
  const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  let deferred = null;
  const buttons = () => document.querySelectorAll("[data-install]");

  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferred = e;
    buttons().forEach((b) => (b.hidden = false));
    const hint = document.getElementById("st-hint");
    if (hint) hint.hidden = true;
  });
  window.addEventListener("appinstalled", () => {
    deferred = null;
    buttons().forEach((b) => (b.hidden = true));
  });
  document.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-install]");
    if (btn && deferred) {
      deferred.prompt();
      await deferred.userChoice;
      deferred = null;
      buttons().forEach((b) => (b.hidden = true));
    }
    const themeBtn = e.target.closest("[data-theme-toggle]");
    if (themeBtn) {  // Automatisch → Hell → Dunkel → Automatisch (gemerkt per Cookie, gilt für dieses Gerät)
      const order = ["auto", "light", "dark"];
      const labels = { auto: "🌓 Automatisch", light: "☀️ Hell", dark: "🌙 Dunkel" };
      const next = order[(order.indexOf(themeBtn.dataset.theme || "auto") + 1) % order.length];
      themeBtn.dataset.theme = next;
      themeBtn.textContent = labels[next];
      if (next === "auto") document.documentElement.removeAttribute("data-theme");
      else document.documentElement.setAttribute("data-theme", next);
      document.cookie = "nk_theme=" + next + ";path=/;max-age=" + 400 * 86400 + ";samesite=lax";
    }
    // Navigationsgruppen: am Desktop nur eine offen, Klick daneben schließt
    const group = e.target.closest(".nav-group");
    if (!window.matchMedia("(max-width: 860px)").matches) {
      document.querySelectorAll(".nav-group[open]").forEach((g) => { if (g !== group) g.removeAttribute("open"); });
    }
    const toggle = e.target.closest(".menu-toggle");
    if (toggle) {
      const nav = toggle.closest("nav");
      const open = nav.classList.toggle("open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    }
  });

  document.addEventListener("DOMContentLoaded", () => {
    if (standalone) document.documentElement.classList.add("standalone");
    // Höhe der (fixierten) Kopfzeile für mitlaufende Tabellenköpfe
    const header = document.querySelector("header");
    const setHead = () => header && document.documentElement.style.setProperty("--head-h", header.offsetHeight + "px");
    setHead();
    window.addEventListener("resize", setHead);
    if (header && window.ResizeObserver) new ResizeObserver(setHead).observe(header);
    // Handy: Gruppe der aktuellen Seite im Menü aufgeklappt
    if (window.matchMedia("(max-width: 860px)").matches) {
      document.querySelectorAll(".nav-group.active").forEach((g) => g.setAttribute("open", ""));
    }
    const set = (id, text) => { const el = document.getElementById(id); if (el) el.textContent = text; };
    set("st-standalone", standalone ? "✔ Läuft als installierte App" : "ℹ Läuft im Browser");
    set("st-sw", "serviceWorker" in navigator
      ? (window.isSecureContext ? "✔ Offline-Hinweis aktiv (Service Worker)" : "✘ Service Worker nur über HTTPS")
      : "✘ Browser unterstützt keine Web-Apps");
    const hint = document.getElementById("st-hint");
    if (hint && window.isSecureContext && !standalone) setTimeout(() => { if (!deferred) hint.hidden = false; }, 1500);
  });

  /* ---- Push-Benachrichtigungen ---- */
  function b64ToBytes(b64) {
    const pad = "=".repeat((4 - (b64.length % 4)) % 4);
    const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  }
  async function pushSetup() {
    const card = document.getElementById("push-card");
    if (!card) return;
    const st = document.getElementById("push-status");
    const on = document.getElementById("push-on"), off = document.getElementById("push-off"),
      test = document.getElementById("push-test");
    const show = (txt, sub) => { st.textContent = txt; on.hidden = !!sub; off.hidden = !sub; test.hidden = !sub; };
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !window.isSecureContext) {
      const ios = /iPhone|iPad/.test(navigator.userAgent);
      st.textContent = ios && !standalone
        ? "Auf dem iPhone/iPad gehen Benachrichtigungen nur in der installierten App (Teilen → Zum Home-Bildschirm)."
        : "Dieser Browser bzw. diese Verbindung (HTTPS nötig) unterstützt keine Benachrichtigungen.";
      return;
    }
    const reg = await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (Notification.permission === "denied") {
      st.textContent = "Benachrichtigungen sind für diese Seite blockiert – in den Browser-/App-Einstellungen erlauben.";
      return;
    }
    show(sub ? "✔ Auf diesem Gerät aktiv." : "Auf diesem Gerät noch nicht aktiv.", sub);
    if (sub) {  // Abo beim Server auffrischen (z. B. nach neuem Login)
      fetch("/api/push/subscribe", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(sub) });
    }
    on.onclick = async () => {
      try {
        const perm = await Notification.requestPermission();
        if (perm !== "granted") { show("Nicht erlaubt – Benachrichtigungen wurden abgelehnt.", null); return; }
        const cfg = await fetch("/api/push/config").then((r) => r.json());
        sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(cfg.publicKey) });
        const r = await fetch("/api/push/subscribe", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(sub) });
        show(r.ok ? "✔ Aktiviert – du bekommst ab jetzt Benachrichtigungen." : "Fehler beim Anmelden am Server.", r.ok ? sub : null);
      } catch (e) { show("Aktivieren fehlgeschlagen: " + e.message, null); }
    };
    off.onclick = async () => {
      if (sub) {
        await fetch("/api/push/unsubscribe", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ endpoint: sub.endpoint }) });
        await sub.unsubscribe();
        sub = null;
      }
      show("Auf diesem Gerät deaktiviert.", null);
    };
    test.onclick = async () => {
      const r = await fetch("/api/push/test", { method: "POST" }).then((x) => x.json()).catch(() => ({ ok: 0 }));
      st.textContent = r.ok ? "Test gesendet – die Benachrichtigung sollte gleich erscheinen."
        : "Test fehlgeschlagen" + (r.errors && r.errors.length ? ": " + r.errors[0] : "");
    };
  }
  document.addEventListener("DOMContentLoaded", () => { pushSetup().catch(() => {}); });
})();

// Text in die Zwischenablage (Wiederherstellungscodes, Schlüssel, Challenge)
document.addEventListener('click', (e) => {
  const b = e.target.closest('[data-copy-text]'); if (!b) return;
  const text = b.dataset.copyText;
  const done = () => { const o = b.textContent; b.textContent = '✔ kopiert'; setTimeout(() => b.textContent = o, 1500); };
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done);
  else { const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select();
         document.execCommand('copy'); ta.remove(); done(); }
});

// Bank-Aktionen: Popup, „AUSFÜHREN“ muss ausdrücklich eingegeben werden (Formulare mit data-confirm="…")
(() => {
  const WORD = 'AUSFÜHREN';
  let dlg = null;
  const build = () => {
    dlg = document.createElement('dialog');
    dlg.className = 'confirm-dialog';
    dlg.innerHTML = '<form method="dialog"><h2>⚠️ Bankauftrag bestätigen</h2><p class="confirm-text"></p>' +
      '<p>Zum Ausführen bitte <b>' + WORD + '</b> eingeben:</p>' +
      '<input type="text" class="confirm-input" autocomplete="off" autocapitalize="characters" spellcheck="false">' +
      '<div class="confirm-actions"><button value="cancel" class="sec" formnovalidate>Abbrechen</button>' +
      '<button value="ok" class="danger confirm-ok" disabled>Ausführen</button></div></form>';
    document.body.appendChild(dlg);
    const inp = dlg.querySelector('.confirm-input'), ok = dlg.querySelector('.confirm-ok');
    const norm = (v) => v.trim().toUpperCase().replace('UE', 'Ü');
    inp.addEventListener('input', () => { ok.disabled = norm(inp.value) !== WORD; });
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter' && ok.disabled) e.preventDefault(); });
  };
  document.addEventListener('submit', (e) => {
    const form = e.target;
    if (!(form instanceof HTMLFormElement) || !form.dataset.confirm || form.dataset.confirmed === '1') return;
    const submitter = e.submitter;
    if (submitter && submitter.hasAttribute('data-no-confirm')) return;
    e.preventDefault();
    if (!dlg) build();
    dlg.querySelector('.confirm-text').textContent = (submitter && submitter.dataset.confirm) || form.dataset.confirm;
    const inp = dlg.querySelector('.confirm-input');
    inp.value = ''; dlg.querySelector('.confirm-ok').disabled = true;
    dlg.onclose = () => {
      if (dlg.returnValue !== 'ok') return;
      let h = form.querySelector('input[name="confirm"]');
      if (!h) { h = document.createElement('input'); h.type = 'hidden'; h.name = 'confirm'; form.appendChild(h); }
      h.value = WORD;
      form.dataset.confirmed = '1';
      if (submitter) form.requestSubmit(submitter); else form.requestSubmit();
    };
    dlg.returnValue = '';
    dlg.showModal();
    inp.focus();
  }, true);
})();

// Reiter innerhalb einer Seite (<nav data-panels> + <section data-panel>): Anker öffnet den passenden Bereich
(() => {
  const nav = document.querySelector('[data-panels]');
  if (!nav) return;
  const panels = [...document.querySelectorAll('[data-panel]')];
  const show = (name) => {
    if (!panels.some((p) => p.dataset.panel === name)) return false;
    panels.forEach((p) => p.classList.toggle('on', p.dataset.panel === name));
    nav.querySelectorAll('a').forEach((a) => {
      const on = a.hash === '#' + name;
      a.classList.toggle('on', on);
      if (on) { a.setAttribute('aria-current', 'true'); nav.scrollLeft = a.offsetLeft - 40; } else a.removeAttribute('aria-current');
    });
    return true;
  };
  const fromHash = () => {
    const id = decodeURIComponent(location.hash.slice(1));
    if (!id || show(id)) return;
    const el = document.getElementById(id), box = el && el.closest('[data-panel]');
    if (box && show(box.dataset.panel)) el.scrollIntoView();
  };
  nav.addEventListener('click', (e) => {
    const a = e.target.closest('a[href^="#"]');
    if (a && show(a.hash.slice(1))) { e.preventDefault(); history.replaceState(null, '', a.hash); }
  });
  window.addEventListener('hashchange', fromHash);
  fromHash();
})();

// Sprung zu einem Umsatz in einem zugeklappten Bündel (z. B. nach dem Speichern einer Bemerkung)
(() => {
  const el = /^#t\d+$/.test(location.hash) && document.getElementById(location.hash.slice(1));
  const box = el && el.closest('.tx-bundle');
  if (box) { box.open = true; el.open = true; el.scrollIntoView({ block: 'center' }); }
})();

// Umsatz aufklappen: Kategorien erst dann einsetzen (hält lange Listen klein)
document.addEventListener('toggle', (e) => {
  const sel = e.target.matches && e.target.matches('details.tx[open]') && e.target.querySelector('select[data-cats]');
  const tpl = document.getElementById('cat-options');
  if (!sel || !tpl || sel.dataset.ready) return;
  sel.replaceChildren(tpl.content.cloneNode(true));
  sel.value = sel.dataset.sel || '';
  sel.dataset.ready = '1';
}, true);

// Überweisung/Umbuchung: PIN-Feld, Empfänger übernehmen, Zusammenfassung im Bestätigungs-Popup
(() => {
  const iban = document.getElementById('rc-iban'), name = document.getElementById('rc-name');
  document.querySelectorAll('.f-rcpt').forEach((b) => b.addEventListener('click', () => {
    name.value = b.dataset.name; iban.value = b.dataset.iban;
    document.getElementById('b-ue').focus();
  }));
  if (name) name.addEventListener('change', () => {
    const hit = [...document.querySelectorAll('#rc-list option')].filter((o) => o.value === name.value);
    if (hit.length === 1 && !iban.value.trim()) iban.value = hit[0].textContent;
  });
  document.querySelectorAll('form[data-pay]').forEach((f) => {
    const from = f.querySelector('[data-from]'), to = f.querySelector('[data-to]'), pin = f.querySelector('[data-pinbox]');
    const upd = () => {
      const src = from.selectedOptions[0];
      if (to && to.value === from.value) {
        const o = [...to.options].find((x) => x.value !== from.value);
        if (o) to.value = o.value;
      }
      if (to) [...to.options].forEach((o) => { o.disabled = o.value === from.value; });
      const need = src && !src.dataset.pin;
      pin.hidden = !need; pin.querySelector('input').required = need;
      const date = f.elements.exec_date.value;
      f.dataset.confirm = `${f.elements.amount.value || '?'} € von „${src ? src.dataset.name : ''}“ an ` +
        (to ? `„${to.selectedOptions[0] ? to.selectedOptions[0].dataset.name : ''}“` : `${name.value} (${iban.value})`) +
        (date ? `, Ausführung am ${date.split('-').reverse().join('.')}` : ', sofort') + '. Danach folgt die TAN-Freigabe.';
    };
    f.addEventListener('input', upd); f.addEventListener('change', upd);
    f.addEventListener('submit', upd, true); upd();
  });
})();

// Handy: „Mehr“ in der unteren Leiste schließt bei Klick daneben
document.addEventListener('click', (e) => {
  document.querySelectorAll('.f-more[open]').forEach((d) => { if (!d.contains(e.target)) d.removeAttribute('open'); });
});

// Ladeanzeige bei Seitenwechsel und Absenden. Downloads und neue Fenster lassen die Seite stehen, dort bleibt sie aus.
const busy = (() => {
  const box = document.createElement('div');
  box.className = 'busy'; box.hidden = true;
  box.innerHTML = '<div class="busy-bar"></div><div class="busy-pill"><progress class="spin" aria-label="Wird geladen"></progress>Wird geladen …</div>';
  document.body.append(box);
  let btn = null, timer = 0;
  const off = () => { clearTimeout(timer); box.hidden = true; if (btn) btn.classList.remove('is-busy'); btn = null; };
  const on = (b) => { off(); box.hidden = false; if (b && b.matches('button')) { btn = b; b.classList.add('is-busy'); } timer = setTimeout(off, 120000); };
  const stays = (url) => /\.(csv|xml|zip|pdf|json|ics)$/i.test(url.pathname) || url.origin !== location.origin;
  window.addEventListener('click', (e) => {
    const a = e.target instanceof Element && e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || a.hasAttribute('download') || (a.target && a.target !== '_self')) return;
    const url = new URL(a.href, location.href);
    if (!/^https?:$/.test(url.protocol) || stays(url)) return;
    if (url.hash && url.pathname === location.pathname && url.search === location.search) return;
    on();
  });
  window.addEventListener('submit', (e) => {
    const f = e.target, b = e.submitter;
    if (e.defaultPrevented || !(f instanceof HTMLFormElement)) return;
    const target = (b && b.getAttribute('formtarget')) || f.target, method = (b && b.getAttribute('formmethod')) || f.getAttribute('method');
    if (method === 'dialog' || (target && target !== '_self') || stays(new URL((b && b.getAttribute('formaction')) || f.getAttribute('action') || '', location.href))) return;
    on(b);
  });
  window.addEventListener('pageshow', off);  // Zurück-Taste: Seite kommt aus dem Zwischenspeicher
  return { on, off };
})();

// Formulare mit data-inplace: speichern ohne Neuladen, nur die eigene Zeile ([data-row]) wird ersetzt
(() => {
  if (!document.querySelector('form[data-inplace]')) return;
  const toast = document.createElement('div');
  toast.className = 'toast'; toast.setAttribute('role', 'status');
  document.body.append(toast);
  let timer = 0;
  const say = (text) => { toast.textContent = text; clearTimeout(timer); timer = setTimeout(() => { toast.textContent = ''; }, 7000); };
  document.addEventListener('submit', async (e) => {
    const f = e.target;
    if (!(f instanceof HTMLFormElement) || !f.matches('[data-inplace]')) return;
    e.preventDefault();
    const row = f.closest('[data-row]');
    if (row.getAttribute('aria-busy') === 'true') return;
    row.setAttribute('aria-busy', 'true');
    busy.on(e.submitter);
    try {
      const r = await fetch(f.action, { method: 'POST', body: new FormData(f) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const doc = new DOMParser().parseFromString(await r.text(), 'text/html');
      if (new URL(r.url).pathname !== location.pathname) { location.href = r.url; return; }  // z. B. abgemeldet
      const fresh = [...doc.querySelectorAll('[data-row]')].find((x) => x.dataset.row === row.dataset.row);
      if (fresh) {
        const src = (el) => (el.querySelector('summary img') || { src: '' }).src;
        fresh.open = !src(fresh) || src(fresh) === src(row);  // zuklappen nur, wenn ein neues Symbol da ist
        row.replaceWith(fresh);
        fresh.querySelector('summary').focus({ preventScroll: true });
      }
      const msg = doc.querySelector('.msg');
      say(msg ? msg.textContent.trim() : 'Gespeichert');
    } catch (err) {
      say(`Nicht gespeichert, bitte noch einmal versuchen (${err.message})`);
    } finally {
      busy.off();
      row.removeAttribute('aria-busy');
    }
  });
})();

// Finanzen mit Fingerabdruck (WebAuthn): einrichten ([data-passkey=create]) und entsperren ([data-passkey=get])
(() => {
  const toBytes = (v) => Uint8Array.from(atob(v.replace(/-/g, '+').replace(/_/g, '/').padEnd(Math.ceil(v.length / 4) * 4, '=')), (c) => c.charCodeAt(0));
  const toText = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  const say = (text) => document.querySelectorAll('[data-passkey-msg]').forEach((el) => { el.textContent = text; });
  const post = async (url, body) => {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(data.error || `Server antwortet mit ${r.status}`), { server: true, status: r.status });
    return data;
  };
  const ids = (list) => (list || []).map((c) => ({ ...c, id: toBytes(c.id) }));

  async function run(kind) {
    const o = await post(`/account/passkey/options?kind=${kind}`);
    o.challenge = toBytes(o.challenge);
    if (kind === 'create') { o.user.id = toBytes(o.user.id); o.excludeCredentials = ids(o.excludeCredentials); } else o.allowCredentials = ids(o.allowCredentials);
    const c = await navigator.credentials[kind]({ publicKey: o });
    const r = c.response, response = { clientDataJSON: toText(r.clientDataJSON) };
    if (kind === 'create') {
      response.attestationObject = toText(r.attestationObject);
      response.transports = r.getTransports ? r.getTransports() : [];
    } else {
      response.authenticatorData = toText(r.authenticatorData);
      response.signature = toText(r.signature);
      if (r.userHandle) response.userHandle = toText(r.userHandle);
    }
    const data = { id: c.id, rawId: toText(c.rawId), type: c.type, response };
    try {
      await post(`/account/passkey/${kind === 'create' ? 'register' : 'verify'}`, data);
    } catch (err) {  // Server kennt den Schlüssel nicht: Passwortmanager darf ihn ausblenden
      const gone = kind === 'create' ? err.server : err.status === 404;
      if (gone && PublicKeyCredential.signalUnknownCredential) {
        await PublicKeyCredential.signalUnknownCredential({ rpId: kind === 'create' ? o.rp.id : o.rpId, credentialId: c.id }).catch(() => {});
      }
      throw err;
    }
    if (kind === 'get') opened();
  }

  const opened = () => { try { sessionStorage.setItem('fin-open', '1'); } catch (e) { /* ohne Speicher gilt nur die Zeitgrenze */ } };
  document.addEventListener('submit', (e) => { if (e.target.matches('form[data-fin-open]')) opened(); });

  async function start(btn, auto) {
    if (btn.disabled) return;
    btn.disabled = true;
    say('');
    try {
      try { await run(btn.dataset.passkey); } catch (err) {
        // schon vorhanden (z. B. vom Handy auf das Tablet übertragen): einmal scannen genügt
        if (btn.dataset.passkey === 'create' && err.name === 'InvalidStateError') await run('get'); else throw err;
      }
      busy.on();
      location.replace(btn.dataset.next);
    } catch (err) {
      btn.disabled = false;
      if (auto && !err.server) return;  // Browser verlangt einen Tipp auf den Knopf, oder abgebrochen
      say(err.server ? err.message : err.name === 'NotAllowedError' ? 'Abgebrochen. Bitte noch einmal versuchen.' : `Fingerabdruck nicht möglich (${err.name}).`);
    }
  }

  document.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-passkey]');
    if (btn) start(btn, false);
    if (e.target.closest('[data-passkey-later]')) {
      localStorage.setItem('pk-later', '1');
      e.target.closest('[data-passkey-hint]').hidden = true;
    }
  });

  const available = async () => !!(window.PublicKeyCredential && navigator.credentials
    && await PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable().catch(() => false));
  const offers = document.querySelectorAll('[data-passkey-offer]');
  if (offers.length) {
    available().then((ok) => {
      offers.forEach((el) => { el.hidden = !ok || (el.hasAttribute('data-passkey-hint') && localStorage.getItem('pk-later') === '1'); });
      document.querySelectorAll('[data-passkey-none]').forEach((el) => { el.hidden = ok; });
    });
  }
  const auto = document.querySelector('[data-passkey][data-auto]');
  if (auto) {
    if (window.PublicKeyCredential) start(auto, true);
    else { auto.disabled = true; say('Dieser Browser unterstützt hier keinen Fingerabdruck.'); }
  }

  // App kommt wieder in den Vordergrund: Ist die Zeit abgelaufen, gleich zur Entsperrseite
  if (document.body.hasAttribute('data-fin-lock')) {
    let last = Date.now(), away = 0, typed = false;
    const here = () => encodeURIComponent(location.pathname + location.search);
    document.addEventListener('input', () => { typed = true; });
    const look = async () => {
      if (document.visibilityState !== 'visible') { away = Date.now(); return; }
      // 2 Minuten weg: sperren. Nicht bei halb ausgefüllten Formularen oder während die Bank auf die TAN wartet
      if (away && Date.now() - away > 120000 && !typed && !document.getElementById('vorgang')) {
        document.documentElement.classList.add('fin-wait');
        location.replace('/account/entsperren?sperren=1&next=' + here());
        return;
      }
      if (Date.now() - last < 60000) return;
      last = Date.now();
      const r = await fetch('/account/entsperren?status=1').then((x) => x.json()).catch(() => null);
      if (r && r.locked) location.replace('/account/entsperren?next=' + here());
    };
    document.addEventListener('visibilitychange', look);
    window.addEventListener('pageshow', (e) => { if (e.persisted) { last = 0; look(); } });
  }
})();
