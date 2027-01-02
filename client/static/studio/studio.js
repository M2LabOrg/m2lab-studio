/* M2Lab Studio: a small, dependency-free single-page app.
 *
 * Security notes
 *  - Every piece of text from the server or from files is escaped with h()
 *    before it goes into innerHTML. Markdown is rendered from escaped text.
 *  - No inline handlers or inline styles (the page has a strict CSP).
 *  - State-changing requests send the X-M2Lab header (CSRF guard on the server).
 */
(() => {
  "use strict";

  // ── tiny helpers ──────────────────────────────────────────────────────────
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const main = $("#main");
  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const h = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
  const enc = encodeURIComponent;

  async function api(path, opts = {}) {
    const init = { method: opts.method || "GET", headers: { "X-M2Lab": "1" }, credentials: "same-origin" };
    if (opts.body instanceof FormData) init.body = opts.body;
    else if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    const res = await fetch("/api/studio" + path, init);
    let data = null;
    try { data = await res.json(); } catch { /* not json */ }
    if (!res.ok) throw new Error((data && data.error) || `Request failed (${res.status})`);
    return data;
  }

  let toastTimer;
  function toast(msg, ms = 3200) {
    const t = $("#toast");
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove("show"), ms);
  }
  const announce = (msg) => { $("#sr").textContent = msg; };

  function ago(ts) {
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 60) return "just now";
    if (s < 3600) return `${Math.floor(s / 60)} min ago`;
    if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
    return new Date(ts * 1000).toLocaleDateString();
  }
  const clock = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const bytes = (n) => (n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

  /* Safe, small markdown: escape first, then add a few tags (headings, lists, tables, quotes, links). */
  function md(text, cite) {
    const lines = (cite ? cite(h(text)) : h(text)).split(/\r?\n/);
    let out = "", list = null;
    const inline = (s) => s
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>")
      .replace(/\[([^\]<>]{1,120})\]\((https?:\/\/[^\s()<>"]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
      .replace(/\[(G?\d+)\]/g, '<button class="cite" data-cite="$1" type="button">$1</button>');
    const close = () => { if (list) { out += `</${list}>`; list = null; } };
    const item = (ln) => /^\s*(?:[-*•]|\d{1,3}[.)])\s+/.exec(ln);
    const cells = (ln) => ln.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => inline(c.trim()));
    for (let i = 0; i < lines.length; i++) {
      const ln = lines[i];
      if (/^\s*\|.*\|\s*$/.test(ln) && /^\s*\|?\s*:?-{3,}/.test(lines[i + 1] || "")) {
        close();
        const head = cells(ln);
        const rows = [];
        for (i += 2; i < lines.length && /^\s*\|/.test(lines[i]); i++) rows.push(cells(lines[i]));
        i--;
        out += `<div class="md-table"><table><thead><tr>${head.map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
        continue;
      }
      const ul = /^(\s*)[-*•]\s+(.*)$/.exec(ln), ol = /^(\s*)(\d{1,3})[.)]\s+(.*)$/.exec(ln);
      if (ul || ol) {
        const kind = ul ? "ul" : "ol", sub = (ul || ol)[1].length >= 2;
        if (list !== kind && !(list && sub)) { close(); out += kind === "ol" && +ol[2] > 1 ? `<ol start="${+ol[2]}">` : `<${kind}>`; list = kind; }
        out += `<li${sub ? ' class="sub"' : ""}>${inline(ul ? ul[2] : ol[3])}</li>`;
        continue;
      }
      if (!ln.trim()) {  // a blank line inside a list keeps the list going when another item follows
        if (list) { let k = i + 1; while (k < lines.length && !lines[k].trim()) k++; if (k < lines.length && item(lines[k])) continue; }
        close();
        continue;
      }
      close();
      const hd = /^(#{1,4})\s+(.*)$/.exec(ln);
      if (hd) { out += hd[1].length <= 2 ? `<h3>${inline(hd[2])}</h3>` : `<h4>${inline(hd[2])}</h4>`; continue; }
      if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(ln)) { out += "<hr>"; continue; }
      const bq = /^\s*&gt;\s?(.*)$/.exec(ln);
      if (bq) { out += `<blockquote>${inline(bq[1])}</blockquote>`; continue; }
      const lead = /^\s*(?:\*\*)?([^*]{2,60}?):(?:\*\*)?\s*$/.exec(ln);  // "Key points:" on its own line
      out += lead ? `<p class="md-lead">${inline(ln.trim())}</p>` : `<p>${inline(ln)}</p>`;
    }
    close();
    return out;
  }

  // ── app state, polling, routing ───────────────────────────────────────────
  const app = { state: null, timers: [], view: "" };
  const every = (ms, fn) => { const id = setInterval(() => { if (!document.hidden) fn(); }, ms); app.timers.push(id); return id; };  // no polling in a hidden tab
  const stopTimers = () => { app.timers.forEach(clearInterval); app.timers = []; };

  const isPhone = () => !!app.state && app.state.access === "phone";

  async function loadState() {
    app.state = await api("/state");
    document.body.classList.toggle("phone-mode", isPhone());
    if (isPhone()) return app.state;  // a paired phone is a scanner: no settings, stats or files
    drawExtNav();
    const n = app.state.stats.needs_review || 0;
    const b = $("#badge-review");
    b.hidden = !n;
    b.textContent = n;
    b.setAttribute("aria-label", `${n} waiting for review`);
    return app.state;
  }

  // ── spend ring: this month's approximate AI spend against the cap ─────────
  const cash = (v) => v == null ? "–" : `$${v < 10 ? v.toFixed(2) : v.toFixed(0)}`;
  const near = (pct) => pct >= 100 ? " l100" : pct >= 75 ? " l75" : "";
  // one circle for each figure, the first outermost
  function ring(pcts, big = false) {
    const one = (pct, i) => {
      const r = 15.9 - i * 5.3, c = 2 * Math.PI * r, p = Math.max(0, Math.min(pct || 0, 100));
      return `<circle class="track" cx="18" cy="18" r="${r}"/><circle class="fill s${i}${near(pct)}" cx="18" cy="18" r="${r}" stroke-dasharray="${(p / 100 * c).toFixed(2)} ${c.toFixed(2)}"${p ? "" : ' opacity="0"'}/>`;
    };
    return `<svg class="ring${big ? " big" : ""}" viewBox="0 0 36 36" aria-hidden="true">${pcts.slice(0, 3).map(one).join("")}</svg>`;
  }
  function spendWords(sp) {
    if (!sp.cap) return `About ${cash(sp.spent)} spent this month. No monthly cap is set.`;
    return `About ${cash(sp.spent)} of your ${cash(sp.cap)} monthly cap (${Math.round(sp.pct)}%).`;
  }
  const otherWords = (o) => `About ${cash(o.spent)}${o.cap ? ` of your ${cash(o.cap)} limit (${Math.round(o.pct)}%)` : " spent"}${o.renews ? `, renews ${o.renews}` : ""}.`;
  // what can cost money now: the model in Settings, and any connection an extension added. Each has its own limit
  function spendRows(sp) {
    const own = { id: "", name: sp.provider === "openrouter" ? "OpenRouter" : "Studio", spent: sp.spent, cap: sp.cap, pct: sp.pct, level: sp.level, period: sp.month,
      words: spendWords(sp), under: "this month, approx.", href: "#/settings?spend=1" };
    return [...(sp.active ? [own] : []), ...(sp.others || []).map((o) => ({ ...o, period: o.renews, words: otherWords(o),
      under: `${o.name}, approx.`, href: o.open ? `#/settings?open=${enc(o.open)}` : own.href }))];
  }
  const SPEND_NOTES = {
    50: "Heads up: you've used about half of this month's AI budget.",
    75: "You've used about 75% of this month's AI budget.",
    100: "You've reached this month's AI budget. You can raise the cap in Settings.",
  };
  const spendNote = (x) => !x.id ? SPEND_NOTES[x.level]
    : x.level === 100 ? `You've reached your ${x.name} limit. You can change it in Settings.` : `You've used about ${x.level === 50 ? "half" : "75%"} of your ${x.name} limit.`;
  // a gentle notice once per level per month (kept in this browser)
  function noteSpend(x) {
    const key = `m2lab.spend.noticed${x.id ? `.${x.id}` : ""}`;
    let seen = "";
    try { seen = localStorage.getItem(key) || ""; } catch (e) { /* private mode */ }
    const [m, lvl] = seen.split(":");
    if (!x.level || x.level <= (m === x.period ? +lvl || 0 : 0)) return "";
    try { localStorage.setItem(key, `${x.period}:${x.level}`); } catch (e) { /* private mode */ }
    return spendNote(x);
  }
  function drawSpend(sp) {
    app.spend = sp;
    const link = $("#spend-link");
    if (!link) return;
    const rows = spendRows(sp), [x] = rows;
    link.hidden = !rows.length;
    if (!x) return;
    const words = rows.length === 1 ? x.words : rows.map((r) => `${r.name}: ${r.words}`).join("\n");
    link.innerHTML = ring(rows.map((r) => r.pct)) + (rows.length === 1
      ? `<span>${x.cap ? `${cash(x.spent)} of ${cash(x.cap)}` : `${cash(x.spent)} spent`}<small>${h(x.under)}</small></span>`
      : `<span class="spend-rows">${rows.map((r, i) => `<span><i class="s${i}${near(r.pct)}"></i>${h(r.name)}<b>${cash(r.spent)}</b></span>`).join("")}</span>`);
    link.href = rows.length === 1 ? x.href : "#/settings?spend=1";
    link.setAttribute("aria-label", `${words} Open spending settings.`);
    link.title = words;
    const notes = rows.map(noteSpend).filter(Boolean);
    if (notes.length) setTimeout(() => toast(notes.join(" "), 6000), 600);
  }
  async function refreshSpend(opts = "") {
    if (isPhone()) return null;
    try { const sp = await api(`/spend${opts}`); drawSpend(sp); return sp; } catch (e) { return null; }
  }
  setInterval(() => { if (!document.hidden && app.state && !isPhone()) refreshSpend(); }, 5 * 60 * 1000);

  // ── "needs your review" notifications: opt-in, per browser, while a Studio tab is open ──
  // Everything stays on this computer: the page asks its own Studio for the list and the browser shows the note.
  const NOTIFY_ON = "m2lab.notify", NOTIFY_SEEN = "m2lab.notify.seen";
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },  // private mode
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  const canNotify = () => "Notification" in window && window.isSecureContext;
  const notifyOn = () => canNotify() && Notification.permission === "granted" && store.get(NOTIFY_ON) === "1";
  function notifySeen() {  // null: nothing remembered yet, so what waits now is not news
    try { const x = JSON.parse(store.get(NOTIFY_SEEN)); return Array.isArray(x) ? x : null; } catch { return null; }
  }
  function notifyUser(title, body, hash, tag) {
    let n;
    try { n = new Notification(title, { body, tag, icon: "/static/studio/icon-180.png" }); } catch { return; }
    n.onclick = () => { window.focus(); location.hash = hash; n.close(); };
  }
  async function checkWaiting() {
    if (!notifyOn() || !app.state || isPhone()) return;
    let jobs;
    try { jobs = await api("/jobs"); } catch { return; }
    const waiting = collapseRepeats(jobs).map((g) => g.job).filter((j) => j.status === "needs_review");
    const seen = notifySeen();  // read after the wait: another tab may have shown them meanwhile
    store.set(NOTIFY_SEEN, JSON.stringify(waiting.map((j) => j.id)));
    const fresh = seen ? waiting.filter((j) => !seen.includes(j.id)) : [];
    if (!fresh.length) return;
    const b = $("#badge-review");
    b.hidden = false; b.textContent = waiting.length;
    if (document.hasFocus()) return;  // already looking at Studio: the badge is enough
    if (fresh.length > 2) return notifyUser(`${fresh.length} files need your review`, "Open the Inbox to see them.", "#/inbox", "m2lab-review");
    fresh.forEach((j) => notifyUser(`${docTitle(j.name, j.doc && j.doc.title)} needs your review`, j.status_detail || "It waits for you in the Inbox.", `#/job/${enc(j.id)}`, `m2lab-${j.id}`));
  }
  setInterval(checkWaiting, 20 * 1000);

  const notifyHelp = () => !canNotify() ? "This browser can't show notifications here. Open Studio on this computer at localhost."
    : Notification.permission === "denied" ? "This browser blocks notifications from Studio. Allow them in the browser's settings for this site, then come back."
    : notifyOn() ? "On in this browser, while a Studio tab is open. It shows the file's title, also on a locked screen if your computer allows that."
    : "A note from your browser while a Studio tab is open, even behind other windows.";
  function bindNotify() {
    const box = $("#notify"), note = $("#notify-note");
    const draw = () => { box.checked = notifyOn(); box.disabled = !canNotify(); note.textContent = notifyHelp(); };
    draw();
    box.addEventListener("change", async () => {
      if (!box.checked) { store.set(NOTIFY_ON, "0"); draw(); return; }
      let ok = Notification.permission;
      if (ok === "default") { try { ok = await Notification.requestPermission(); } catch { ok = "default"; } }
      store.set(NOTIFY_ON, ok === "granted" ? "1" : "0");
      draw();
      if (!notifyOn()) return;
      store.set(NOTIFY_SEEN, "");
      checkWaiting();  // remember what waits already
      notifyUser("Notifications are on", "Studio will tell you when a file needs your review.", "#/inbox", "m2lab-test");
      note.textContent = "On. A test notification was just sent. If you don't see it, allow notifications for this browser in your computer's settings.";
    });
  }

  function route() {
    const raw = location.hash.replace(/^#\/?/, "") || "inbox";
    const [path, query = ""] = raw.split("?");
    const parts = path.split("/");
    return { name: parts[0], arg: parts.slice(1).join("/"), q: new URLSearchParams(query) };
  }

  // ── extensions: owner-only pages added by packages named in M2LAB_EXTENSIONS ──
  const extViews = {}, extSettings = [], extProjects = [], extAsks = [];
  function drawExtNav() {
    const box = $("#ext-nav");
    if (!box) return;
    const want = (app.state.extensions || []).filter((x) => extViews[x.route]);
    if (box.dataset.k === JSON.stringify(want)) { $$("a", box).forEach((a) => a.toggleAttribute("aria-current", a.dataset.route === route().name)); return; }
    box.dataset.k = JSON.stringify(want);
    box.textContent = "";
    for (const x of want) {
      const a = document.createElement("a");
      a.className = "nav desk"; a.href = `#/${x.route}`; a.dataset.route = x.route;
      if (route().name === x.route) a.setAttribute("aria-current", "page");
      a.innerHTML = '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M9 4h6v4h4v6h-4v6H9v-6H5V8h4z"/></svg>';
      const label = document.createElement("span"); label.textContent = x.label; a.append(label);
      box.append(a);
    }
  }
  /* narrow windows: the bar at the bottom holds the everyday pages, More holds the rest (extension pages too) */
  function toggleMore(open) {
    const btn = $("#nav-more"), menu = $("#more-menu");
    if (!btn || !menu) return;
    if (open) {
      menu.replaceChildren(...$$(".rail > .nav.desk, #ext-nav .nav").map((a) => { const c = a.cloneNode(true); c.classList.remove("desk"); return c; }));
    }
    menu.hidden = !open;
    btn.setAttribute("aria-expanded", String(open));
    if (open) $("a", menu)?.focus();
  }
  const moreOpen = () => $("#nav-more")?.getAttribute("aria-expanded") === "true";
  document.addEventListener("click", (e) => {
    if (e.target.closest("#nav-more")) toggleMore(!moreOpen());
    else if (moreOpen()) toggleMore(false);  // a page was picked, or the person tapped elsewhere
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && moreOpen()) { toggleMore(false); $("#nav-more").focus(); }
  });
  function bootExtensions() {
    const studio = { api, h, md, enc, toast, announce, ago, $, $$, main,
      refreshSpend: () => refreshSpend(),  // after a change to what a connection may spend
      registerView(name, fn) { if (/^[a-z][a-z0-9-]{0,30}$/.test(name) && typeof fn === "function") extViews[name] = fn; },
      // a section of its own in Settings, below Model; #/settings?open=<name> goes to it
      registerSettings(name, title, fn) { if (/^[a-z][a-z0-9-]{0,30}$/.test(name) && typeof fn === "function") extSettings.push({ name, title, fn }); },
      // a line of its own about one project, on the project's page and beside its chats
      registerProject(fn) { if (typeof fn === "function") extProjects.push(fn); },
      // a tick box in the New project window; fn(project) runs when it is ticked, before anything can be put in the project
      registerProjectOption(label, hint, fn) { if (typeof fn === "function") extAsks.push({ label, hint, fn }); }, modelName: (id) => modelName(id) };
    for (const init of window.M2LabExt || []) {
      try { init(studio); } catch (e) { console.error("Studio extension failed", e); }
    }
  }

  // what extensions say about a project: one element each, and nothing at all when they have nothing to say
  function drawProjectNotes(box, p) {
    if (!box || p.builtin) return;
    extProjects.forEach(async (fn) => {
      const el = document.createElement("div");
      box.append(el);
      try { await fn(el, p); } catch (e) { console.error("Studio extension failed", e); }
    });
  }

  async function render() {
    stopTimers();
    main.classList.remove("is-studio", "is-ws", "is-wide");
    studioJob = null;
    const r = route();
    $$(".nav, .gear").forEach((a) => a.toggleAttribute("aria-current", false));
    const navName = r.name === "job" ? "inbox" : r.name === "expenses" ? "scan" : r.name;
    $$(`.nav[data-route="${navName}"], .gear[data-route="${navName}"]`).forEach((a) => a.setAttribute("aria-current", "page"));
    try {
      await loadState();
    } catch (e) {
      main.innerHTML = `<div class="empty"><h1>Can't reach ${h("the Studio")}</h1><p>${h(e.message)}</p></div>`;
      return;
    }
    if (isPhone()) {
      if (r.name !== "scan") history.replaceState(null, "", "#/scan");
      $$(".nav").forEach((a) => a.toggleAttribute("aria-current", a.dataset.route === "scan"));
      drawScan();
      document.title = `Scan · ${app.state.product}`;
      return;
    }
    if (!app.spendLoaded) { app.spendLoaded = true; refreshSpend(); }
    const skipped = localStorage.getItem("m2lab.setup") === "skipped";
    if (!app.state.setup_done && !skipped && r.name !== "settings") return viewSetup();
    const views = new Map(Object.entries({ inbox: viewInbox, job: viewJob, scan: viewScan, expenses: viewExpenses, ask: viewAsk, graph: viewGraph, recipes: viewRecipes, settings: viewSettings, projects: viewProjects, ...extViews }));
    const view = views.get(r.name); // a Map: names such as "constructor" find nothing
    (typeof view === "function" ? view : viewInbox)(r);
    document.title = `${({ job: "Result", inbox: "Inbox", expenses: "Scan" })[r.name] || r.name[0].toUpperCase() + r.name.slice(1)} · ${app.state.product}`;
  }
  window.addEventListener("hashchange", () => { render(); main.focus({ preventScroll: true }); window.scrollTo(0, 0); });

  // Global click delegation for citation chips, prompt chips, etc.
  document.addEventListener("click", (ev) => {
    const ask = ev.target.closest("[data-ask]");
    if (ask) { location.hash = `#/ask?q=${enc(ask.dataset.ask)}`; }
  });

  // ── first-run setup ───────────────────────────────────────────────────────
  function viewSetup() {
    const s = app.state.settings;
    const st = { step: 1, provider: s.provider === "none" || !s.agent_enabled ? "openrouter" : s.provider };
    const draw = () => {
      const dots = [1, 2, 3].map((i) => `<span class="dot ${i <= st.step ? "done" : ""}"></span>`).join(" ");
      let body = "";
      if (st.step === 1) {
        body = `
          <h1>Welcome to ${h(app.state.product)}</h1>
          <p class="lede">Drop any file (drawings, PDFs, spreadsheets, documents, images) and an AI agent reads it, checks it and makes it searchable. First, pick the brain.</p>
          <div class="choice" role="group" aria-label="Model">
            <button type="button" data-p="openrouter" aria-pressed="${st.provider === "openrouter"}"><strong>OpenRouter</strong><small>Your own key, hundreds of models. Recommended.</small></button>
            <button type="button" data-p="ollama" aria-pressed="${st.provider === "ollama"}"><strong>A model on this computer</strong><small>Ollama or any OpenAI-compatible server. Nothing leaves your machine.</small></button>
            <button type="button" data-p="none" aria-pressed="${st.provider === "none"}"><strong>No AI for now</strong><small>Extraction and rule checks only. You can connect a model later.</small></button>
          </div>
          <div class="stack" id="pfields">${providerFields(st.provider, s)}</div>
          <p class="notice">${h(app.state.product)} is free software, provided as is: use it at your own risk. You are responsible for the data you send to third-party AI providers. Personal data and secrets are hidden before anything is sent, and every call is logged on this computer.</p>
          <div class="row"><span class="spacer"></span><button class="btn primary" id="next" type="button">Continue</button></div>`;
      } else if (st.step === 2) {
        body = `
          <h1>Your inbox folder</h1>
          <p class="lede">Anything you put in this folder is processed automatically. You can also drag files onto the Studio, or send photos from your phone.</p>
          ${s.inbox_label
            ? `<p>Your inbox is <strong>${h(s.inbox_label)}</strong>. Put files there, or drop them here.</p><input type="hidden" id="inbox" value="">`
            : `<label class="field">Folder on this computer<input type="text" id="inbox" value="${h(s.inbox)}" autocomplete="off" spellcheck="false"></label>`}
          ${s.inbox_label ? "" : `<p class="small muted">Results are saved in <span class="mono">${h(s.outbox)}</span>.</p>`}
          <div class="row"><button class="btn ghost" id="back" type="button">Back</button><span class="spacer"></span><button class="btn primary" id="next" type="button">Continue</button></div>`;
      } else {
        body = `
          <h1>You're set</h1>
          <p class="lede">Want to see it work? Add a few sample files: a drawing with a revision mix-up, a pump assembly whose BOM disagrees with the drawing, a DXF, and a note that tries to trick the AI.</p>
          <div class="row"><button class="btn primary" id="samples" type="button">Try with sample files</button><button class="btn" id="own" type="button">I'll use my own files</button></div>`;
      }
      main.innerHTML = `<section class="setup" aria-labelledby="setup-h"><div class="row small muted" aria-hidden="true">${dots}</div><div class="card stack" id="setup-h">${body}</div></section>`;
      $$("[data-p]").forEach((b) => b.addEventListener("click", () => { st.provider = b.dataset.p; draw(); }));
      bindModelChoice(); bindAgentMode();
      $("#back")?.addEventListener("click", () => { st.step--; draw(); });
      $("#next")?.addEventListener("click", async (ev) => {
        ev.target.disabled = true;
        try {
          if (st.step === 1) { const r = await api("/setup", { method: "POST", body: collectProvider(st.provider) }); if (r.note) toast(r.note); }
          if (st.step === 2) await api("/setup", { method: "POST", body: { provider: app.state.settings.provider, inbox: $("#inbox").value } });
          await loadState();
          st.step++;
          draw();
        } catch (e) { toast(e.message); ev.target.disabled = false; }
      });
      $("#samples")?.addEventListener("click", async (ev) => {
        ev.target.disabled = true;
        ev.target.textContent = "Adding samples…";
        try { await api("/samples", { method: "POST" }); localStorage.setItem("m2lab.setup", "done"); location.hash = "#/inbox"; render(); }
        catch (e) { toast(e.message); ev.target.disabled = false; }
      });
      $("#own")?.addEventListener("click", () => { localStorage.setItem("m2lab.setup", "done"); location.hash = "#/inbox"; render(); });
      $("h1", main)?.focus?.();
    };
    draw();
  }

  function providerFields(p, now) {
    // each side shows its own remembered choices, whichever one is in use now
    const side = p === "openrouter" ? "openrouter" : "local", was = (now.choices || {})[side] || {};
    const s = { ...now, chosen: !!was.model, model: was.model || "", vision_model: was.vision_model || "", fallback_models: was.fallback_models || [] };
    if (p === "openrouter") {
      return `
        <label class="field">OpenRouter API key
          <input type="password" id="api_key" placeholder="${s.openrouter_key_hint ? h(s.openrouter_key_hint) + " (saved)" : "sk-or-…"}" autocomplete="off"></label>
        ${s.openrouter_key_saved
          ? `<div class="row small muted"><span>Your key stays saved on this computer when you switch to a local model.</span><button type="button" class="btn sm" id="keydel">Delete saved key</button></div>`
          : `<p class="small muted">Get one at openrouter.ai/keys. It is stored only on this computer and never shown again.</p>`}
        ${modelChoice(s)}
        <details class="more">
          <summary>More options<span class="muted small">: backup models, how the review runs</span></summary>
          <div class="stack">
            ${fallbackFields(s)}
            ${agentModeFields(s)}
          </div>
        </details>`;
    }
    if (p === "ollama" || p === "openai-compatible") {
      return `
        ${localChoice(s)}
        <p class="small muted" id="lstate" role="status"></p>
        <ul class="mcheck" id="lcheck" aria-label="Check of your choice" aria-live="polite"></ul>
        <details class="more" id="lmore">
          <summary>More options<span class="muted small">: server address, a second model for pictures, how the review runs</span></summary>
          <div class="stack">
            <label class="field">Server address<input type="url" id="base_url" value="${h(was.base_url || "http://localhost:11434")}" spellcheck="false">
              <span class="small muted">Ollama, LM Studio, vLLM and llama.cpp servers work.</span></label>
        <div class="field eyes" role="group" aria-labelledby="eyes-h">
          <span id="eyes-h">Who looks at pictures, scans and figures?</span>
          <div class="seg" role="group" aria-label="Who looks at pictures">
            <button type="button" data-eyes="one" aria-pressed="${!s.vision_model}">The main model</button>
            <button type="button" data-eyes="two" aria-pressed="${!!s.vision_model}">A second model</button>
          </div>
          <div class="field" id="eyesf"${s.vision_model ? "" : " hidden"}><label for="vmodel">Model for pictures</label>
            <input type="text" id="vmodel" value="${h(s.vision_model)}" autocomplete="off" spellcheck="false" placeholder="For example qwen3-vl:8b">
            <div class="row lpick" data-lpick="#vmodel"></div></div>
        </div>
            ${agentModeFields(s)}
          </div>
        </details>`;
    }
    return "";
  }
  // How the review runs: one agent, its subagents all at once, or a swarm that hands the job on
  const AGENT_MODES = [
    ["single", "Single agent", "One agent plans the review and calls its helpers when needed. The most thorough in our tests."],
    ["parallel", "Parallel subagents", "The helpers review every file at the same time. Faster on packages of several files."],
    ["swarm", "Swarm", "Three agents hand the job on: intake, reviewer, cross-checker. Fastest, cheapest and quietest in early tests, but it can miss an issue."],
  ];
  let agentModeChoice = "single";
  const agentModeNote = (v) => (AGENT_MODES.find(([x]) => x === v) || AGENT_MODES[0])[2];
  function agentModeFields(s) {
    agentModeChoice = AGENT_MODES.some(([v]) => v === s.agent_mode) ? s.agent_mode : "single";
    return `
        <div class="field" role="group" aria-labelledby="am-h">
          <span id="am-h">How the review runs</span>
          <div class="seg" role="group" aria-label="How the review runs">${AGENT_MODES.map(([v, label]) =>
            `<button type="button" data-amode="${v}" aria-pressed="${v === agentModeChoice}">${label}</button>`).join("")}</div>
          <p class="small muted" id="am-note">${h(agentModeNote(agentModeChoice))}</p>
        </div>`;
  }
  function bindAgentMode() {
    $$("[data-amode]").forEach((b) => b.addEventListener("click", () => {
      agentModeChoice = b.dataset.amode;
      $$("[data-amode]").forEach((x) => x.setAttribute("aria-pressed", x === b));
      const n = $("#am-note");
      if (n) n.textContent = agentModeNote(agentModeChoice);
    }));
  }
  // Ready-made model choices, so nobody has to know model names. The notes say only what Studio's own
  // benchmark measured (benchmark/reviewer and benchmark/pdf_speed, 18 and 19 Dec 2026).
  const EYES_DEFAULT = "deepseek/deepseek-v4.1-flash";
  const PRESETS = [
    { id: "everyday", name: "Everyday", tag: "Recommended", model: "deepseek/deepseek-v4.1-flash", eyes: "",
      note: "Fast and very low cost. One model reads the text and looks at the pictures. It can flag things that turn out to be fine." },
    { id: "careful", name: "Careful", model: "deepseek/deepseek-v4-pro-0813", eyes: EYES_DEFAULT,
      note: "Fewer false alarms in our tests, but slower and it costs more. A second, low-cost model looks at the pictures." },
  ];
  const presetNames = { "deepseek/deepseek-v4.1-flash": "DeepSeek V4.1 Flash", "deepseek/deepseek-v4-pro-0813": "DeepSeek V4 Pro 0813" };
  let modelPreset = "everyday";
  const catalog = () => (modelCache && modelCache.models) || [];
  const findModel = (id) => catalog().find((m) => m.id === id);
  const modelName = (id) => (findModel(id) || {}).name || presetNames[id] || id;
  const isBatch = (m) => /:batch$/.test(typeof m === "string" ? m : m.id);
  // What a 30-page PDF used in our speed test (tokens in and out), plus four pictures for the model that looks at pages
  const COST_TEXT = [398000, 10400], COST_PICS = [8000, 3600];
  function pdfCost(main, eyes) {
    const part = (m, [i, o]) => (!m || m.in_price == null || m.out_price == null ? null : (i * m.in_price + o * m.out_price) / 1e6);
    const a = part(main, COST_TEXT), b = part(eyes || (main && main.vision ? main : null), COST_PICS);
    return a == null || (eyes && b == null) ? null : a + (b || 0);
  }
  const costWords = (v) => (v === 0 ? "free" : v < 0.01 ? "less than 1 cent" : v < 0.995 ? `about ${Math.round(v * 100)} cent${Math.round(v * 100) === 1 ? "" : "s"}` : `about $${v.toFixed(2)}`);
  function modelChoice(s) {
    const mine = s.chosen;
    const model = mine ? s.model : PRESETS[0].model, eyes = mine ? s.vision_model || "" : PRESETS[0].eyes;
    const hit = PRESETS.find((p) => p.model === model && p.eyes === eyes);
    modelPreset = hit ? hit.id : "own";
    const card = (id, name, tag, note, foot) => `<button type="button" data-preset="${id}" aria-pressed="${id === modelPreset}">
        <span class="pr-top"><strong>${name}</strong>${tag ? `<span class="mbadge see">${tag}</span>` : ""}</span>
        <small>${note}</small>${foot}</button>`;
    return `
        <div class="field presets" role="group" aria-labelledby="pr-h">
          <span id="pr-h">Which AI should read your files?</span>
          <div class="pr-grid">
            ${PRESETS.map((p) => card(p.id, p.name, p.tag, p.note, `<small class="pr-cost" data-cost="${p.id}"></small><small class="pr-ids">${h([p.model, p.eyes].filter(Boolean).map((x) => presetNames[x]).join(" + "))}</small>`)).join("")}
            ${card("own", "Choose my own", "", "Pick any model from OpenRouter by name.", "")}
          </div>
        </div>
        <div id="ownf" class="stack"${modelPreset === "own" ? "" : " hidden"}>
          <div class="field mpick">
            <label for="model">Main model</label>
            <div class="mbox"><input type="text" id="model" role="combobox" aria-expanded="false" aria-controls="mlist" aria-autocomplete="list" aria-describedby="mhint" autocomplete="off" spellcheck="false"
              data-id="${h(model)}" value="${h(modelName(model))}" placeholder="Search by name, for example DeepSeek, Claude or GPT">
            <ul id="mlist" class="mlist" role="listbox" aria-label="OpenRouter models" hidden></ul></div>
            <p class="small muted" id="mhint">Type to search OpenRouter's models by name.</p>
          </div>
          ${eyesFields(eyes)}
        </div>
        <ul class="mcheck" id="mcheck" aria-label="Check of your choice" aria-live="polite"></ul>`;
  }
  function setModel(sel, id) {
    const i = $(sel), m = findModel(id);
    if (!i) return;
    i.dataset.id = id; i.value = id ? modelName(id) : "";
    const hint = $(sel === "#model" ? "#mhint" : "#vhint");
    if (hint) hint.textContent = m ? modelFacts(m) : "";
  }
  function setEyesMode(two) {
    $$("[data-eyes]").forEach((x) => x.setAttribute("aria-pressed", String((x.dataset.eyes === "two") === two)));
    if ($("#eyesf")) $("#eyesf").hidden = !two;
  }
  // Local models Studio's own test covered: 11 questions about four published papers, each answer checked
  // against the paper, on a 16 GB MacBook Pro, 22 Dec 2026. Anything else is called untested.
  const LOCAL_TESTED = [
    { id: "gemma", name: "Gemma 4 12B", tag: "Best we tried", is: /^gemma4:12b/, get: "gemma4:12b", mac: "gemma4:12b-mlx", gb: 16,
      note: "The most reliable local model we tried, but not perfect: check its sources. Slow, about a minute for each answer.", foot: "8 GB to download. Needs 16 GB of memory." },
    { id: "qwen", name: "Qwen3.5 9B", warn: "It made up some answers in our test, so check its sources before you rely on them.", tag: "Check its answers", is: /^qwen3\.5:9b/, get: "qwen3.5:9b", gb: 16,
      note: "Quicker, about 40 seconds, but 2 of 11 answers were wrong. It made up results a paper never mentions.", foot: "7 GB to download. Needs 16 GB of memory." },
  ];
  const testedLocal = (id) => LOCAL_TESTED.find((t) => t.is.test(id || ""));
  const inCloud = (id) => /[:-]cloud$/.test(id || "");
  let localPreset = "gemma", localPc = {};
  function localChoice(s) {
    const id = s.model || LOCAL_TESTED[0].get, hit = testedLocal(id);
    localPreset = hit ? hit.id : "own";
    const card = (t) => `<button type="button" data-lcard="${t.id}" aria-pressed="${t.id === localPreset}">
        <span class="pr-top"><strong>${t.name}</strong>${t.tag ? `<span class="mbadge${t.id === "gemma" ? " see" : ""}">${t.tag}</span>` : ""}</span>
        <small>${t.note}</small><small class="pr-ids" data-lfoot="${t.id}">${t.foot || ""}</small></button>`;
    return `
        <div class="field presets" role="group" aria-labelledby="lp-h">
          <span id="lp-h">Which model should read your files on this computer?</span>
          <div class="pr-grid">
            ${LOCAL_TESTED.map(card).join("")}
            ${card({ id: "own", name: "Choose another model", note: "Studio has not tested the others, and some local models make things up." })}
          </div>
          <details class="more"><summary class="muted">How we tested</summary>
            <p class="small muted">We asked each model the same 11 questions about four published papers on a MacBook Pro with 16 GB of memory, and checked every answer against the papers (22 December 2026). Gemma got them all right that day, but missed one when we asked it again, and Qwen3.5 got 2 wrong. DeepSeek V4.1 Flash, on OpenRouter, got them all right in about 8 seconds each. It is a small test, so always check the sources. We have not tested local models on reviews of document packages.</p></details>
        </div>
        <div id="lownf" class="field"${localPreset === "own" ? "" : " hidden"}><label for="model">Main model</label>
          <input type="text" id="model" value="${h(id)}"${s.chosen ? "" : " data-default"} autocomplete="off" spellcheck="false">
          <div class="row lpick" data-lpick="#model"></div></div>`;
  }
  // The tested model as this server has it, or the name to download
  const localId = (t) => ((localModels || []).find((m) => t.is.test(m.id) && !inCloud(m.id)) || {}).id || (localPc.mac && t.mac) || t.get;
  function pickLocal(id) {
    localPreset = id;
    $$("[data-lcard]").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.lcard === id)));
    $("#lownf").hidden = id !== "own";
    const t = LOCAL_TESTED.find((x) => x.id === id), i = $("#model");
    if (t && !(t.is.test(i.value.trim()) && findLocal(i.value.trim()))) i.value = localId(t);
    if (!t && testedLocal(i.value)) i.value = "";
  }
  const findLocal = (id) => (localModels || []).find((m) => m.id === id || m.id === `${id}:latest`);
  // Offer what the server has installed, and say what is missing before anything is saved
  let localModels = null;
  function drawLocal() {
    if (!$("#lcheck")) return;
    const two = eyesMode() === "two", main = $("#model").value.trim(), eyes = $("#vmodel").value.trim();
    $$("[data-lpick]").forEach((box) => {
      const sel = box.dataset.lpick, fits = (localModels || []).filter((m) => (sel === "#model" ? m.tools !== false && !testedLocal(m.id) : m.vision !== false));
      box.innerHTML = fits.map((m) => `<button type="button" class="btn sm" data-lm="${h(m.id)}" aria-pressed="${$(sel).value.trim() === m.id}">${h(m.id)}${m.vision ? ' <span class="muted">sees images</span>' : ""}</button>`).join("");
      $$("[data-lm]", box).forEach((b) => b.addEventListener("click", () => { $(sel).value = b.dataset.lm; $(sel).removeAttribute("data-default"); drawLocal(); }));
    });
    const rows = [], add = (ok, text, extra = "") => rows.push(`<li class="${ok ? "ok" : "warn"}"><span aria-hidden="true">${ok ? "✓" : "!"}</span><span><span class="sr-only">${ok ? "Good: " : "Check: "}</span>${h(text)}${extra}</span></li>`);
    const find = findLocal, tested = testedLocal(main);
    LOCAL_TESTED.forEach((t) => {
      const el = $(`[data-lfoot="${t.id}"]`);
      if (el) el.textContent = (localModels || []).some((m) => t.is.test(m.id) && !inCloud(m.id)) ? "Ready to use. Needs 16 GB of memory." : t.foot;
    });
    if (!main) add(false, "Pick a model from the list, or type its name.");
    else if (inCloud(main)) add(false, `${main} runs on Ollama's servers, not on this computer, so your text would leave it.`);
    else if (!tested) add(false, `Studio has not tested ${main}, so it may make things up. Try it on a paper you know well, and ask something the paper does not answer.`);
    if (two && inCloud(eyes)) add(false, `${eyes} runs on Ollama's servers, not on this computer, so your pictures would leave it.`);
    if (tested && tested.warn) add(false, tested.warn);
    if (tested && localPc.memory_gb && localPc.memory_gb < tested.gb - 1) add(false, `This computer has ${localPc.memory_gb} GB of memory, so ${tested.name} would be very slow or not start. OpenRouter would suit it better.`);
    if (localModels) {
      (two ? [main, eyes] : [main]).filter(Boolean).forEach((id) => { if (!find(id)) add(false, `${(testedLocal(id) || {}).name || id} is not on this computer yet. With Ollama, open Terminal and run: ollama pull ${id}`, ` <button type="button" class="btn sm" data-pull="${h(id)}">Copy the command</button>`); });
      const m = find(main), v = find(eyes);
      if (m && m.tools === false) add(false, `${main} cannot use tools, which Studio's agent needs. Pick another model.`);
      if (!two && m && m.vision) add(true, "Reads text and pictures.");
      if (!two && m && m.vision === false) add(false, `${main} reads text only, so scans, photos and figures would be missed.`, ` <button type="button" class="btn sm" data-ladd>Add a model that sees pictures</button>`);
      if (two && v && v.vision === false) add(false, `${eyes} reads text only, so it cannot look at pictures.`);
      if (m && m.tools != null && !inCloud(main) && localPc.memory_gb) add(true, "Studio frees the model's memory after 2 minutes without a question.");
      if (two && m && v && v.vision && eyes !== main) add(true, `Reads text with ${main}, and ${eyes} looks at the pictures.`);
    }
    if (two && !eyes) add(false, "Pick a model to look at the pictures under More options, or choose The main model there.");
    if (two && eyes && eyes !== main) add(true, "If both models do not fit in memory together, the server swaps between them, which is slower.");
    $("#lcheck").innerHTML = rows.join("");
    $$("[data-pull]").forEach((b) => b.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(`ollama pull ${b.dataset.pull}`); toast("Copied. Paste it in Terminal, then come back here."); }
      catch { toast(`Type this in Terminal: ollama pull ${b.dataset.pull}`); }
    }));
    $("[data-ladd]")?.addEventListener("click", () => { $("#lmore").open = true; $('[data-eyes="two"]').click(); $("#vmodel").focus(); });
  }
  async function loadLocal() {
    const url = $("#base_url").value.trim(), state = $("#lstate");
    localModels = null; drawLocal();
    if (!/^https?:\/\//.test(url)) return;
    state.textContent = "Looking for models on this server…";
    let r = {};
    try { r = await api("/local-models", { method: "POST", body: { base_url: url } }); } catch { /* shown below */ }
    if (!document.body.contains(state) || $("#base_url").value.trim() !== url) return;
    localModels = r.ok ? r.models : null; localPc = r;
    state.textContent = r.ok ? "" : "No model server answered. Start Ollama or LM Studio, or change the address under More options.";
    // nothing chosen before: start from the model that did best, even when another one is already here
    if ($("#model").hasAttribute("data-default")) pickLocal(LOCAL_TESTED[0].id);
    drawLocal();
  }
  function bindLocal() {
    if (!$("#lcheck")) return;
    $$("[data-eyes]").forEach((b) => b.addEventListener("click", () => { setEyesMode(b.dataset.eyes === "two"); drawLocal(); }));
    ["#model", "#vmodel"].forEach((sel) => $(sel).addEventListener("input", () => { $(sel).removeAttribute("data-default"); drawLocal(); }));
    $("#base_url").addEventListener("change", loadLocal);
    $$("[data-lcard]").forEach((b) => b.addEventListener("click", () => {
      $("#model").removeAttribute("data-default"); pickLocal(b.dataset.lcard); drawLocal();
      $("#mres") && ($("#mres").textContent = "");
    }));
    // a model installed while this page was in the background is found on the way back
    window.addEventListener("focus", function again() {
      if (!$("#lcheck")) return window.removeEventListener("focus", again);
      if (localModels && !findLocal($("#model").value.trim())) loadLocal();
    });
    loadLocal();
  }
  function bindModelChoice() {
    bindLocal();
    $("#keydel")?.addEventListener("click", async (ev) => {
      if (!confirm("Delete the saved OpenRouter key from this computer? You will need to paste it again to use OpenRouter.")) return;
      ev.target.disabled = true;
      try { await api("/openrouter-key", { method: "DELETE" }); await loadState(); toast("The OpenRouter key was deleted from this computer."); render(); }
      catch (e) { toast(e.message); ev.target.disabled = false; }
    });
    if (!$("[data-preset]")) return;
    $$("[data-preset]").forEach((b) => b.addEventListener("click", () => {
      modelPreset = b.dataset.preset;
      $$("[data-preset]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      $("#ownf").hidden = modelPreset !== "own";
      const p = PRESETS.find((x) => x.id === modelPreset);
      if (p) { setModel("#model", p.model); setModel("#vmodel", p.eyes); setEyesMode(!!p.eyes); }
      drawModelCheck();
      $("#mres") && ($("#mres").textContent = "");
    }));
    drawModelCheck();
    bindModelPicker({ only: (m) => m.tools !== false, onChange: drawModelCheck }).then(drawModelCheck);
    bindEyes(); bindFallbacks();
  }
  /* Says in plain words whether the choice makes sense, before anything is saved or paid for. */
  function drawModelCheck() {
    const box = $("#mcheck");
    if (!box) return;
    PRESETS.forEach((p) => {
      const el = $(`[data-cost="${p.id}"]`), c = pdfCost(findModel(p.model), p.eyes ? findModel(p.eyes) : null);
      if (el) el.textContent = c == null ? "" : `${costWords(c)[0].toUpperCase()}${costWords(c).slice(1)} for a 30-page PDF`;
    });
    drawFallbacks();
    const id = $("#model").dataset.id, main = findModel(id), two = eyesMode() === "two";
    const eyesId = two ? $("#vmodel").dataset.id : "", eyes = findModel(eyesId);
    const rows = [], add = (ok, text, extra = "") => rows.push(`<li class="${ok ? "ok" : "warn"}"><span aria-hidden="true">${ok ? "✓" : "!"}</span><span><span class="sr-only">${ok ? "Good: " : "Check: "}</span>${h(text)}${extra}</span></li>`);
    if (!id && catalog().length) add(false, "Pick a main model from the list.");
    [["#model", id], ["#vmodel", eyesId]].forEach(([sel, x]) => {
      if (x && isBatch(x)) add(false, `${modelName(x)} is made for jobs that can wait: answers can take up to 24 hours, and your data is kept for 30 days.`,
        ` <button type="button" class="btn sm" data-unbatch="${sel}">Use the normal version</button>`);
    });
    if (main && !isBatch(id)) {
      if (main.tools === false) add(false, `${main.name} cannot use tools, which Studio's agent needs. Pick another model.`);
      if (main.vision && !two) add(true, "Reads text and pictures.");
      else if (two && !eyesId) add(false, "Pick a model to look at the pictures, or choose The main model above.");
      else if (two) add(true, main.vision ? `${modelName(eyesId)} looks at the pictures. Your main model can see them too, so one model would also work.` : `Reads text, and ${modelName(eyesId)} looks at the pictures.`);
      else add(false, `${main.name} reads text only, so scans, photos and figures would be missed.`, ` <button type="button" class="btn sm" data-addeyes>Add a model that sees pictures</button>`);
      const c = pdfCost(main, two ? eyes : null);
      if (c != null && !(two && !eyesId) && !(eyesId && isBatch(eyesId))) add(c < 0.5, `Costs ${costWords(c)} for a 30-page PDF.${c < 0.5 ? "" : " That is a lot for everyday files."}`);
    }
    // the ready-made choices already say all this on their card
    box.innerHTML = modelPreset === "own" ? rows.join("") : "";
    $$("[data-unbatch]", box).forEach((b) => b.addEventListener("click", () => {
      setModel(b.dataset.unbatch, $(b.dataset.unbatch).dataset.id.replace(/:batch$/, "")); drawModelCheck();
    }));
    $("[data-addeyes]", box)?.addEventListener("click", () => $('[data-eyes="two"]').click());
  }
  function eyesFields(eyes) {
    return `
        <div class="field eyes" role="group" aria-labelledby="eyes-h">
          <span id="eyes-h">Who looks at pictures, scans and figures?</span>
          <div class="seg" role="group" aria-label="Who looks at pictures">
            <button type="button" data-eyes="one" aria-pressed="${!eyes}">The main model</button>
            <button type="button" data-eyes="two" aria-pressed="${!!eyes}">A second model</button>
          </div>
          <div class="mpick" id="eyesf"${eyes ? "" : " hidden"}>
            <label for="vmodel">Model for pictures</label>
            <div class="mbox"><input type="text" id="vmodel" role="combobox" aria-expanded="false" aria-controls="vlist" aria-autocomplete="list" aria-describedby="vhint" autocomplete="off" spellcheck="false"
              data-id="${h(eyes)}" value="${h(eyes ? modelName(eyes) : "")}" placeholder="Search models that see images">
            <ul id="vlist" class="mlist" role="listbox" aria-label="Models that see images" hidden></ul></div>
            <p class="small muted" id="vhint"></p>
          </div>
        </div>`;
  }
  // Backup models: tried in order when the main model does not answer. Off until the user adds one.
  let fallbackIds = [];
  function fallbackFields(s) {
    fallbackIds = [...(s.fallback_models || [])];
    return `
        <div class="field mpick" role="group" aria-labelledby="fb-h">
          <span id="fb-h">Backup models <span class="muted small">(optional)</span></span>
          <p class="small muted">Only used if your main model does not answer. Most people don't need one. A backup never costs more than your main model.</p>
          <ol class="fb-list" id="fblist" aria-label="Backup models, tried in this order"></ol>
          <div class="mbox"><input type="text" id="fbmodel" role="combobox" aria-expanded="false" aria-controls="fbopts" aria-autocomplete="list" aria-describedby="fbhint" autocomplete="off" spellcheck="false"
            placeholder="Add a backup model">
          <ul id="fbopts" class="mlist" role="listbox" aria-label="Backup model choices" hidden></ul></div>
          <p class="small muted" id="fbhint"></p>
        </div>`;
  }
  const mainModel = () => findModel($("#model")?.dataset.id);
  function costsMore(m) {
    const main = mainModel();
    return !!(m && main && m.in_price != null && main.in_price != null && (m.in_price > main.in_price || (m.out_price || 0) > (main.out_price || 0)));
  }
  function drawFallbacks() {
    const ol = $("#fblist");
    if (!ol) return;
    ol.innerHTML = fallbackIds.map((id, i) => `<li><span>${h(modelName(id))}</span>
      ${i ? `<button type="button" class="btn sm ghost" data-fbup="${i}" aria-label="Move ${h(modelName(id))} up">Up</button>` : ""}
      <button type="button" class="btn sm ghost" data-fbrm="${i}" aria-label="Remove ${h(modelName(id))}">Remove</button>
      ${id === $("#model")?.dataset.id ? `<small class="fb-off">Same as your main model, so it won't be used.</small>` : costsMore(findModel(id)) ? `<small class="fb-off">Costs more than your main model, so it won't be used.</small>` : ""}</li>`).join("");
    $("#fbmodel").closest(".mbox").hidden = fallbackIds.length >= 3;
    $$("[data-fbrm]", ol).forEach((b) => b.addEventListener("click", () => {
      fallbackIds = fallbackIds.filter((_, j) => j !== +b.dataset.fbrm); drawFallbacks();
    }));
    $$("[data-fbup]", ol).forEach((b) => b.addEventListener("click", () => {
      const i = +b.dataset.fbup; const t = fallbackIds[i - 1]; fallbackIds[i - 1] = fallbackIds[i]; fallbackIds[i] = t; drawFallbacks();
    }));
  }
  function bindFallbacks() {
    if (!$("#fbmodel")) return;
    bindModelPicker({ input: "#fbmodel", list: "#fbopts", hint: "#fbhint", opt: "fbopt",
      only: (m) => m.tools !== false && m.id !== $("#model")?.dataset.id && !fallbackIds.includes(m.id) && !costsMore(m),
      onPick: (m) => { if (fallbackIds.length < 3) fallbackIds.push(m.id); drawFallbacks(); } }).then(drawFallbacks);
  }
  function eyesMode() { return $('[data-eyes="two"]')?.getAttribute("aria-pressed") === "true" ? "two" : "one"; }
  function bindEyes() {
    if (!$("[data-eyes]")) return;
    $$("[data-eyes]").forEach((b) => b.addEventListener("click", () => {
      const two = b.dataset.eyes === "two";
      setEyesMode(two);
      if (two && !$("#vmodel").dataset.id) {
        const pick = findModel(EYES_DEFAULT) || catalog().filter((m) => m.vision && !isBatch(m) && m.in_price > 0).sort((a, b) => a.in_price - b.in_price)[0];
        if (pick) setModel("#vmodel", pick.id);
      }
      drawModelCheck();
      $("#mres") && ($("#mres").textContent = "");
    }));
    bindModelPicker({ input: "#vmodel", list: "#vlist", hint: "#vhint", only: (m) => m.vision, opt: "vopt", onChange: drawModelCheck,
      empty: "Type to search models that see images. Low cost ones work well for this." }).then(drawModelCheck);
  }
  function collectProvider(p) {
    const body = { provider: p };
    if ($("#model")) body.model = (p === "openrouter" && $("#model").dataset.id) || $("#model").value;
    if (p === "openrouter" && $("#fbmodel")) body.fallback_models = fallbackIds;
    if ($("[data-amode]")) body.agent_mode = agentModeChoice;
    if (p === "openrouter" && $("#vmodel")) body.vision_model = eyesMode() === "two" ? ($("#vmodel").dataset.id || $("#vmodel").value.trim()) : "";
    if ($("#base_url")) body.base_url = $("#base_url").value;
    if ($("#api_key") && $("#api_key").value.trim()) body.api_key = $("#api_key").value.trim();
    if ($("#lcheck")) {
      const eyes = eyesMode() === "two" ? $("#vmodel").value.trim() : "";
      body.vision_model = eyes === body.model.trim() ? "" : eyes;
      body.provider = !body.base_url || /11434/.test(body.base_url) ? "ollama" : "openai-compatible";
    }
    return body;
  }

  // Searchable OpenRouter model picker: shows names, saves IDs.
  let modelCache = null;
  const usd = (v) => (v == null ? "" : v === 0 ? "free" : `$${v < 10 ? v.toFixed(2) : v.toFixed(0)}`);
  const ctx = (n) => (n ? (n >= 1e6 ? `${(n / 1e6).toFixed(n % 1e6 ? 1 : 0)}M` : `${Math.round(n / 1000)}k`) + " context" : "");
  function modelFacts(m) {
    const price = m.in_price == null ? "" : m.in_price === 0 && m.out_price === 0 ? "free" : `${usd(m.in_price)} in / ${usd(m.out_price)} out per 1M tokens`;
    return [m.vision ? "Sees images" : "Text only", price, ctx(m.context), m.id].filter(Boolean).join(" · ");
  }
  function modelBadges(m) {
    const b = [];
    if (m.vision) b.push(["see", "Sees images"]);
    if (m.in_price != null && m.in_price <= 0.3 && m.out_price <= 1.5) b.push(["low", "Low cost"]);
    return b.map(([k, l]) => `<span class="mbadge ${k}">${l}</span>`).join("");
  }
  async function bindModelPicker(o = {}) {
    const input = $(o.input || "#model"), list = $(o.list || "#mlist"), hint = $(o.hint || "#mhint"), opt = o.opt || "mopt";
    if (!input || !list) return;
    let all = [], shown = [], active = -1;
    const show = (m) => { input.value = m.name; input.dataset.id = m.id; hint.textContent = modelFacts(m); o.onChange && o.onChange(); };
    const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); input.setAttribute("aria-activedescendant", ""); active = -1; };
    if (o.empty && !input.dataset.id) hint.textContent = o.empty;
    const paint = () => {
      const models = all.filter((m) => !isBatch(m) && (!o.only || o.only(m))); // read now: what fits depends on the other choices
      const q = input.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      const picked = input.dataset.id && models.find((m) => m.id === input.dataset.id && m.name === input.value);
      shown = (picked || !q.length ? models : models.filter((m) => { const t = (m.name + " " + m.id).toLowerCase(); return q.every((w) => t.includes(w)); })).slice(0, 60);
      list.innerHTML = shown.length
        ? shown.map((m, i) => `<li role="option" id="${opt}-${i}" data-i="${i}" aria-selected="${i === active}"><strong>${h(m.name)} ${modelBadges(m)}</strong><small>${h(modelFacts(m))}</small></li>`).join("")
        : `<li class="muted small" aria-disabled="true">${o.onPick ? "No model matches that costs the same or less than your main model." : "No model matches. You can also type an ID such as deepseek/deepseek-v4-pro."}</li>`;
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      input.setAttribute("aria-activedescendant", active >= 0 ? `${opt}-${active}` : "");
      if (active >= 0) $(`#${opt}-${active}`)?.scrollIntoView({ block: "nearest" });
    };
    const pick = (i) => {
      if (!shown[i]) return;
      if (o.onPick) { o.onPick(shown[i]); input.value = ""; input.dataset.id = ""; hint.textContent = ""; close(); return; }
      show(shown[i]); close();
    };
    input.addEventListener("input", () => { input.dataset.id = ""; active = -1; hint.textContent = input.value.trim() || !o.onPick ? "Pick a model from the list." : ""; if (all.length) paint(); o.onChange && o.onChange(); });
    input.addEventListener("focus", () => { if (all.length) { input.select(); paint(); } });
    input.addEventListener("blur", () => setTimeout(close, 150));
    input.addEventListener("keydown", (e) => {
      if (list.hidden && (e.key === "ArrowDown" || e.key === "ArrowUp") && all.length) { paint(); return; }
      if (e.key === "ArrowDown") { e.preventDefault(); active = Math.min(active + 1, shown.length - 1); paint(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); active = Math.max(active - 1, 0); paint(); }
      else if (e.key === "Enter" && !list.hidden && active >= 0) { e.preventDefault(); pick(active); }
      else if (e.key === "Escape") close();
    });
    list.addEventListener("mousedown", (e) => { const li = e.target.closest("[data-i]"); if (li) { e.preventDefault(); pick(+li.dataset.i); } });
    try {
      if (!modelCache) modelCache = await api("/models");
      all = modelCache.models || [];
    } catch { all = []; }
    if (!document.body.contains(input)) return;
    if (!all.length) {
      hint.textContent = modelCache && modelCache.source === "off"
        ? "Your policy is set to No AI at all, so the model list is not loaded. Type a model ID, for example deepseek/deepseek-v4-pro."
        : "Could not load OpenRouter's model list. Type a model ID in the form provider/model, for example deepseek/deepseek-v4-pro.";
      return;
    }
    const cur = all.find((m) => m.id === input.dataset.id);
    if (cur && document.activeElement !== input) show(cur);
  }

  // ── inbox ─────────────────────────────────────────────────────────────────
  const TERMINAL = new Set(["done", "rejected", "skipped", "failed", "cancelled"]);
  const RUNNING = new Set(["queued", "extracting", "checking", "planning", "thinking", "forecasting", "publishing", "stopping"]);
  // matches STOPPABLE in ledger.py: once results are being saved, a stop would leave them half written
  const canStop = (status) => RUNNING.has(status) && status !== "stopping" && status !== "publishing";

  /* Side panels fold away on narrow screens. On wide screens they have no toggle, so they must
     always be open: a window that starts narrow and is then widened would otherwise show an empty panel. */
  const NARROW = matchMedia("(max-width: 1100px)");
  NARROW.addEventListener("change", () => { if (!NARROW.matches) $$("#ws-right, #ws-hist").forEach((d) => { d.open = true; }); });

  /* Stop a queued or running file, and dismiss one waiting for review (a reject: nothing is published). */
  async function stopJob(id) {
    try { const r = await api(`/jobs/${enc(id)}/stop`, { method: "POST" }); toast(r.status === "cancelled" ? "Stopped. Nothing was published." : "Stopping after the current step…"); }
    catch (e) { toast(e.message); }
  }
  function armConfirm(btn, label, action) {
    if (btn.dataset.armed) { action(); return; }
    btn.dataset.armed = "1";
    const was = btn.textContent;
    btn.textContent = label;
    setTimeout(() => { if (btn.isConnected) { btn.textContent = was; delete btn.dataset.armed; } }, 3500);
  }
  /* Lists are asked for again every few seconds. Draw one only when it changed, and keep the pictures that are
     already on the page: a new <img> is fetched again, and blinks. False when there was nothing to draw. */
  function drawList(box, html, force = false) {
    if (!force && box.drawn === html) return false;
    const have = new Map($$("img[src]", box).filter((i) => i.complete && i.naturalWidth).map((i) => [i.getAttribute("src"), i]));
    box.innerHTML = html;
    box.drawn = html;
    $$("img[src]", box).forEach((i) => {
      const src = i.getAttribute("src"), was = have.get(src);
      if (was) { have.delete(src); i.replaceWith(was); }
    });
    return true;
  }

  function bindStopButtons(root, redraw) {
    $$("[data-stop]", root).forEach((b) => b.addEventListener("click", (e) => {
      e.preventDefault(); e.stopPropagation();
      armConfirm(b, "Stop it?", async () => { b.disabled = true; await stopJob(b.dataset.stop); redraw && redraw(); });
    }));
    $$("[data-move]", root).forEach((b) => b.addEventListener("click", async (e) => {
      e.preventDefault(); e.stopPropagation();
      if (await moveJob(b.dataset.move, b.dataset.title || "This file", b.dataset.from || "all")) redraw && redraw();
    }));
    $$("[data-dismiss]", root).forEach((b) => b.addEventListener("click", (e) => {
      e.preventDefault(); e.stopPropagation();
      armConfirm(b, "Dismiss it?", async () => {
        b.disabled = true;
        try { await api(`/jobs/${enc(b.dataset.dismiss)}/decision`, { method: "POST", body: { action: "reject" } }); toast("Dismissed. Nothing was published."); }
        catch (err) { toast(err.message); }
        redraw && redraw();
      });
    }));
  }

  async function viewInbox() {
    const exts = app.state.allowed_extensions.join(",");
    await loadProjects();
    main.classList.add("is-ws");
    main.innerHTML = `
      <div class="ibx">
        <section class="ibx-main">
          <div class="row inbox-head"><h1>Inbox</h1><span class="spacer"></span>${projectSelect("inbox-proj")}</div>
          <p class="lede">Drop anything here. The agent works out what each file is, checks it, and tells you what it found.</p>
          <div class="drop" id="drop">
            <svg class="drop-ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 15V4M7.5 8.5 12 4l4.5 4.5M5 14v5h14v-5"/></svg>
            <div class="big">Drop files or a folder</div>
            <div class="muted small">PDF, DXF, images, Excel, ODS, CSV, Word, ODT, text · up to ${h(app.state.settings.max_file_mb)} MB each</div>
            <div class="actions">
              <label class="btn primary">Choose files<input type="file" id="pick" multiple accept="${h(exts)}" class="sr-only"></label>
              <a class="btn" href="#/scan">Scan receipts or pages</a>
            </div>
          </div>
          <div class="jobs" id="jobs" aria-live="polite"></div>
        </section>
        <details class="ws-right" id="ws-right" open>
          <summary><span>Working now</span> <span class="ws-count" id="ws-count"></span></summary>
          <ol class="ws-jobs" id="ws-jobs" aria-live="polite"></ol>
        </details>
      </div>`;
    if (NARROW.matches) $("#ws-right").open = false;
    const drop = $("#drop");
    ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
    ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("over")));
    drop.addEventListener("drop", (e) => { e.preventDefault(); upload(Array.from(e.dataTransfer.files)); });
    $("#pick").addEventListener("change", (e) => upload(Array.from(e.target.files)));
    bindProjectSelect($("#inbox-proj"), () => render());
    const tick = () => { drawJobs(); drawWork({ activeOnly: true }); };
    tick();
    every(2500, tick);
  }

  async function upload(files) {
    if (!files.length) return;
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f, f.name));
    if (proj.id !== "all") fd.append("project", proj.id);
    if (files.length > 1) {
      const d = new Date();
      fd.append("folder", `drop-${d.toISOString().slice(0, 16).replace(/[-:T]/g, "")}`);
    }
    toast(`Uploading ${files.length} file${files.length > 1 ? "s" : ""}…`);
    try {
      const r = await api("/upload", { method: "POST", body: fd });
      if (r.saved.length) toast(`Added ${r.saved.length} file${r.saved.length > 1 ? "s" : ""}. The agent will start in a moment.`);
      if (r.rejected.length) setTimeout(() => toast(r.rejected.join(" · ")), 3300);
      drawJobs();
    } catch (e) { toast(e.message); }
  }

  async function drawJobs(force = false) {
    const box = $("#jobs");
    if (!box) return;
    let jobs;
    let all;
    try { all = await api("/jobs"); } catch { return; }
    if (!box.isConnected) return; // the user moved to another page meanwhile
    jobs = proj.id === "all" ? all : all.filter((j) => j.project === proj.id);
    const nReview = collapseRepeats(all).filter((g) => g.job.status === "needs_review").length;
    const b = $("#badge-review");
    b.hidden = !nReview; b.textContent = nReview;
    if (!jobs.length) {
      $("#drop")?.classList.remove("compact");
      const fresh = drawList(box, `
        <div class="empty card">
          <h2>Nothing here yet</h2>
          <p>Drop a file above, or put files in <span class="mono">${h((app.state.settings.inbox_label || app.state.settings.inbox) + (curProject().builtin ? "" : "/" + curProject().folder))}</span>.</p>
          <p><button class="btn" id="try" type="button">Try with sample files</button></p>
        </div>`, force);
      if (fresh) $("#try", box).addEventListener("click", async (ev) => {
        ev.target.disabled = true;
        try { await api("/samples", { method: "POST", body: { project: proj.id } }); toast("Sample files added. Watch them being processed."); drawJobs(); }
        catch (e) { toast(e.message); ev.target.disabled = false; }
      });
      return;
    }
    $("#drop")?.classList.add("compact");
    const groups = collapseRepeats(jobs);
    const review = groups.filter((g) => g.job.status === "needs_review");
    const rest = groups.filter((g) => g.job.status !== "needs_review");
    const fresh = drawList(box, (review.length ? `<h2 class="ibx-h">Needs your review <span class="ws-count">${review.length}</span></h2><ol class="rows">${review.map(jobRow).join("")}</ol>` : "")
      + (rest.length ? `<h2 class="ibx-h">${review.length ? "Everything else" : "Recent files"}</h2><ol class="rows">${rest.map(jobRow).join("")}</ol>` : ""), force);
    if (fresh) bindStopButtons(box, () => drawJobs(true));  // after a button: always, so that one that failed can be pressed again
  }

  /* The same file dropped again shows once: the newest run, with the earlier ones behind it. */
  function collapseRepeats(jobs) {
    const by = new Map();
    [...jobs].sort((a, b) => b.created_at - a.created_at).forEach((j) => {
      const key = `${j.project || ""}|${j.source || j.name}`;
      if (by.has(key)) by.get(key).older.push(j);
      else by.set(key, { job: j, older: [] });
    });
    return [...by.values()];
  }

  /* Files from the phone scanner are named receipt--lisbon-trip--20261212-084100.jpg; show them as people would say it. */
  const SCAN_LABEL = { receipt: "Receipt", book: "Book pages", note: "Notes", document: "Scanned document" };
  /* A file's name as a person would say it. "Significance_-_2016_-_Mesquita_-_Cold_case_The_death….pdf" becomes
     the title "Cold case The death…" (or the PDF's own title when it has one) with "Significance 2016, Mesquita"
     as where it is from. The raw file name stays available, small, for people who need it. */
  function docParts(name, title) {
    const raw = String(name || "");
    if (SCAN_RE.test(raw)) return { title: niceName(raw), by: "", file: raw };
    const clean = (x) => x.replace(/_+/g, " ").replace(/([a-z])-(?=[a-z])/g, "$1 ").replace(/\s+/g, " ").trim();
    let stem = raw.replace(/\.[a-z0-9]{1,5}$/i, "").replace(/\s*\(\d+\)$/, "");
    stem = stem.replace(/[\s_-]+(?:final|copy|v\d+)(?=$|[\s_-])/gi, "");
    const parts = stem.split(/\s*_-_\s*|\s+-\s+|\s+–\s+/).map(clean).filter(Boolean);
    const by = [];
    (parts.length > 1 ? parts.slice(0, -1) : []).forEach((x) => {
      if (/^(19|20)\d\d$/.test(x) && by.length) by[by.length - 1] += " " + x; else by.push(x);
    });
    let t = String(title || "").trim() || (parts.length ? parts[parts.length - 1] : clean(stem)) || raw;
    t = t.charAt(0).toUpperCase() + t.slice(1);
    return { title: t, by: by.join(", "), file: raw };
  }
  const docTitle = (name, title) => docParts(name, title).title;
  const fileMetaTitle = (f) => {
    const t = String((f && f.metadata && f.metadata.Title) || "").trim();
    return t.length >= 4 && t.length <= 160 && !/\.(pdf|docx?|odt|tex|dvi|xlsx?|ods)$|^untitled|^microsoft word/i.test(t) ? t : "";
  };
  const jobDoc = (job, result) => {
    const files = (result && result.files) || [];
    return docParts(job.name, (job.doc && job.doc.title) || (files.length === 1 ? fileMetaTitle(files[0]) : ""));
  };
  /* summaries written before titles existed name the raw file; say the title instead */
  const withTitle = (text, job, d) => String(text || "").split(job.name).join(d.title);

  const SCAN_RE = /^(receipt|book|note|document)--([a-z0-9-]+)--(?:sample-)?([\w-]*?)(?:\.\w+)?$/;
  function niceName(name) {
    const m = SCAN_RE.exec(name || "");
    if (!m) return docTitle(name);
    let group = m[2] === "unfiled" || m[2] === m[1] ? "" : m[2].replace(/-/g, " ");
    group = group.charAt(0).toUpperCase() + group.slice(1);
    const t = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})/.exec(m[3]);
    const when = t ? ` · ${t[3]}/${t[2]} ${t[4]}:${t[5]}` : m[3] ? ` · ${m[3].replace(/-/g, " ")}` : "";
    return `${SCAN_LABEL[m[1]]}${group ? (m[1] === "receipt" ? `, ${group}` : `: ${group}`) : ""}${when}`;
  }

  const askable = (j) => j.status === "done";
  const EXT_TINT = { pdf: "pdf", dxf: "cad", dwg: "cad", xlsx: "sheet", xls: "sheet", ods: "sheet", csv: "sheet", docx: "doc", odt: "doc", doc: "doc", txt: "doc", md: "doc", jpg: "img", jpeg: "img", png: "img", webp: "img", heic: "img" };
  /* first page as a little sheet of paper, or a tile with the file type when there is no picture */
  function docThumb(j) {
    const ext = (/\.([a-z0-9]{1,5})$/i.exec(j.name || "") || [, ""])[1].toLowerCase();
    const doc = j.doc || {};
    if (doc.thumb) return `<span class="rj-thumb" aria-hidden="true"><img alt="" loading="lazy" src="/api/studio/jobs/${enc(j.id)}/files/${doc.thumb.split("/").map(enc).join("/")}"></span>`;
    return `<span class="rj-thumb tile ${EXT_TINT[ext] || "doc"}" aria-hidden="true">${h((ext || "file").slice(0, 4))}</span>`;
  }
  function jobRow(g) {
    const j = g.job || g;
    const older = g.older || [];
    const c = j.counts || {};
    const d = docParts(j.name, j.doc && j.doc.title);
    const review = j.status === "needs_review";
    const running = RUNNING.has(j.status);
    const issues = [["critical", "critical"], ["major", "major"]].filter(([k]) => c[k]).map(([k, l]) => `<span class="sev ${k}">${c[k]} ${l} ${c[k] > 1 ? "issues" : "issue"}</span>`).join(" ");
    const pages = (j.doc && j.doc.pages) > 1 ? `${j.doc.pages} pages` : "";
    const files = (j.doc && j.doc.files) > 1 ? `${j.doc.files} files` : "";
    const state = review ? withTitle(j.status_detail || "Waiting for you", j, d) : running ? j.status_text : j.status === "done" ? "" : j.status_text;
    const meta = [d.by, files || pages].filter(Boolean).map(h).join(", ");
    const again = older.length ? `<a class="rj-again" href="#/job/${enc(older[0].id)}" title="Open the earlier run">dropped ${older.length + 1} times</a>` : "";
    return `
      <li class="rj${review ? " attention" : ""}${running ? " busy" : ""}">
        <a class="rj-main" href="#/job/${enc(j.id)}" title="${h(d.file)}">
          ${docThumb(j)}
          <span class="rj-text">
            <span class="rj-name">${h(d.title)}</span>
            <span class="rj-why">${state ? `<span class="rj-state"><span class="dot ${h(running ? "running" : j.status)}" aria-hidden="true"></span>${h(state)}</span>` : ""}${meta ? `<span class="rj-meta">${meta}</span>` : ""}${issues ? `<span class="rj-sev">${issues}</span>` : ""}</span>
          </span>
          <span class="rj-time">${h(ago(j.updated_at))}</span>
        </a>
        <span class="rj-acts">${again}${review ? `<button class="btn sm ghost rj-x" type="button" data-dismiss="${h(j.id)}" title="Reject without publishing anything">Dismiss</button><a class="btn sm primary rj-go" href="#/job/${enc(j.id)}">Review</a>` : ""}${!running ? `<button type="button" class="btn sm ghost rj-ask rj-mv" data-move="${h(j.id)}" data-title="${h(d.title)}" data-from="${h(j.project || "all")}" aria-label="Move ${h(d.title)} to a project" title="Move to a project"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7h6l2 2h10v10H3z"/><path d="M12 14h6M15 11l3 3-3 3"/></svg><span>Move</span></button>` : ""}${askable(j) ? `<a class="btn sm ghost rj-ask" href="#/ask?job=${enc(j.id)}" aria-label="Ask about ${h(d.title)}" title="Ask about this file"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5h14v10H9l-4 4z"/></svg><span>Ask</span></a>` : ""}</span>
      </li>`;
  }

  /* ── scan (phone) ──────────────────────────────────────────────────────────
     Snap receipts, book pages or notes. Each photo is cleaned on the computer
     (page found, flattened, straightened, shadows evened out) and shown back
     before anything is filed. Receipts go to a trip's expense report. */
  const SCAN_KINDS = [
    ["receipt", "Receipts", "Each photo is one receipt. They go to the trip's expense report after you check them.", "One per photo, into a trip"],
    ["book", "Book pages", "All pages become one PDF. The text is read on this computer so you can search and ask about it.", "Pages become one searchable PDF"],
    ["note", "Notes", "Printed or handwritten notes, whiteboards, letters. All pages become one PDF you can search.", "Handwriting and whiteboards too"],
    ["document", "Other", "Any other paper document: letters, forms, tickets. All pages become one PDF.", "Letters, forms, tickets"],
  ];
  const KIND_ICON = {
    receipt: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 3h12v18l-3-2-3 2-3-2-3 2z"/><path d="M9 8h6M9 12h6M9 16h3"/></svg>`,
    book: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 5.5C5.5 4.5 8.5 4.5 12 6.5c3.5-2 6.5-2 9-1v13c-2.5-1-5.5-1-9 1-3.5-2-6.5-2-9-1z"/><path d="M12 6.5v13"/></svg>`,
    note: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 4h10l4 4v12H5z"/><path d="M15 4v4h4M8 12h8M8 16h5"/></svg>`,
    document: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7l8-4 8 4v10l-8 4-8-4z"/><path d="M4 7l8 4 8-4M12 11v10"/></svg>`,
  };
  const scanState = { kind: localStorage.getItem("m2lab.scan.kind") || "receipt", pages: [], busy: false, sample: 0 };

  async function viewScan(r) {
    if (isPhone()) return drawScan();
    const tab = (r && r.q && r.q.get("tab")) || "";
    if (tab === "receipts") return viewReceipts();
    try { await loadProjects(); } catch { /* the picker falls back to the Inbox */ }
    drawScan();
  }

  function scanTabs(which, trips) {
    if (isPhone()) return "";
    return `<div class="seg sc-tabs" role="tablist" aria-label="Scan or receipts">
      <a role="tab" href="#/scan" aria-selected="${which === "scan"}">Scan</a>
      <a role="tab" href="#/scan?tab=receipts" aria-selected="${which === "receipts"}">Receipts${trips ? ` <span class="sc-count">${trips}</span>` : ""}</a></div>`;
  }

  function drawScan() {
    const st = scanState;
    const sc = app.state.scan || { ocr: false, trips: [] };
    const trip = localStorage.getItem("m2lab.scan.trip") || "";
    const kindInfo = SCAN_KINDS.find(([k]) => k === st.kind) || SCAN_KINDS[0];
    const phone = isPhone();
    const where = localStorage.getItem("m2lab.scan.project") || "all";
    const projOpts = (proj.list || []).filter((p) => p.id);
    main.innerHTML = `
      <div class="sc-head">
        <div><h1>Scan</h1>
          <p class="lede">${phone
            ? `Snap receipts, book pages or notes. They go to the computer that runs ${h(app.state.product)}, which reads and files them. Check the results there.`
            : `Paper in, searchable files out. ${h(app.state.product)} flattens each page, reads it on this computer and files it. <button type="button" class="pair-link" data-pair>${PHONE_ICON}<span>Use your phone</span></button>`}</p></div>
        ${scanTabs("scan", (sc.trips || []).length)}
      </div>
      <div class="sc-grid">
        <div class="sc-main">
          <div class="sc-kinds" role="radiogroup" aria-label="What are you scanning?">${SCAN_KINDS.map(([k, l, , short]) => `
            <button type="button" class="sc-kind" role="radio" data-kind="${k}" aria-checked="${k === st.kind}">
              <span class="sc-kind-i">${KIND_ICON[k]}</span><span class="sc-kind-t"><strong>${h(l)}</strong><small>${h(short)}</small></span></button>`).join("")}</div>
          <div class="sc-drop" id="sc-drop">
            <div class="sc-drop-art" aria-hidden="true">${KIND_ICON[st.kind]}</div>
            <p class="sc-drop-h">${phone ? "Point, shoot, done." : "Drop photos here"}</p>
            <p class="small muted sc-drop-sub">${h(kindInfo[2])}</p>
            <div class="scan-shoot">
              <label class="btn primary scan-cam"><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/></svg>
                <span>${st.pages.length ? "Take another" : "Take a photo"}</span><input type="file" id="scan-cam" accept="image/*" capture="environment" class="sr-only"></label>
              <label class="btn">From photos<input type="file" id="scan-lib" accept="image/*" multiple class="sr-only"></label>
              ${st.kind === "receipt" ? `<button class="btn ghost sm" type="button" id="scan-sample">Try a sample receipt</button>` : ""}
            </div>
          </div>
          <ol class="scan-pages" id="scan-pages" aria-live="polite"></ol>
          <div class="scan-go" id="scan-go"></div>
        </div>
        <aside class="sc-side">
          <div class="card sc-where">
            <h2 class="sc-side-h">Where it goes</h2>
            ${phone ? `<p class="small muted">Into the Inbox on the computer. You choose the project there.</p>`
              : `<label class="field">Project<select id="scan-proj">${projOpts.map((p) => `<option value="${h(p.id)}"${p.id === where ? " selected" : ""}>${p.builtin ? "Inbox (no project)" : h(p.name)}</option>`).join("")}</select></label>`}
            ${st.kind === "receipt"
              ? `<label class="field">Trip<input type="text" id="scan-group" list="trips" value="${h(trip)}" placeholder="e.g. Lisbon, December" maxlength="80" autocomplete="off"></label>
                 <datalist id="trips">${(sc.trips || []).map((t) => `<option value="${h(t.name)}">`).join("")}</datalist>
                 <p class="small muted">Receipts land in the trip's expense report after you check them.</p>`
              : `<label class="field">Title<input type="text" id="scan-group" value="" placeholder="${st.kind === "book" ? "e.g. Thinking in Systems, ch. 2" : "e.g. Workshop notes"}" maxlength="80" autocomplete="off"></label>`}
            ${sc.ocr || phone ? "" : `<p class="small muted">Text in photos is read by your AI model. To read it on this computer instead, install the scan extra (see Settings).</p>`}
          </div>
          <div class="sc-recent">
            <h2 class="sc-side-h">${phone ? "Sent from this phone" : "Recent scans"}</h2>
            <div class="jobs" id="scan-jobs"></div>
          </div>
        </aside>
      </div>`;
    $$(".sc-kind").forEach((b) => b.addEventListener("click", () => {
      st.kind = b.dataset.kind; localStorage.setItem("m2lab.scan.kind", st.kind); drawScan();
    }));
    $("#scan-group").addEventListener("change", (e) => { if (st.kind === "receipt") localStorage.setItem("m2lab.scan.trip", e.target.value.trim()); });
    $("#scan-group").addEventListener("input", () => drawPages());
    $("#scan-proj")?.addEventListener("change", (e) => { localStorage.setItem("m2lab.scan.project", e.target.value); drawPages(); });
    $("#scan-cam").addEventListener("change", (e) => addPhotos(Array.from(e.target.files)));
    $("#scan-lib").addEventListener("change", (e) => addPhotos(Array.from(e.target.files)));
    const drop = $("#sc-drop");
    ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
    ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("over")));
    drop.addEventListener("drop", (e) => { e.preventDefault(); addPhotos(Array.from(e.dataTransfer.files || [])); });
    $("#scan-sample")?.addEventListener("click", async () => {
      const n = st.sample++ % 3;
      const r = await fetch(`/api/studio/scan/sample-photos/${n}`, { credentials: "same-origin" });
      if (!r.ok) return toast("Could not load the sample.");
      addPhotos([new File([await r.blob()], `sample-receipt-${n + 1}.jpg`, { type: "image/jpeg" })]);
    });
    drawPages();
    drawScanJobs();
    every(3000, drawScanJobs);
  }

  async function addPhotos(files) {
    const st = scanState;
    for (const file of files.filter((f) => /^image\//.test(f.type) || /\.(jpe?g|png|webp|heic)$/i.test(f.name))) {
      const page = { id: Math.random().toString(36).slice(2), original: file, cleaned: null, info: null, useOriginal: false,
                     rotate: 0, url: URL.createObjectURL(file), state: "cleaning" };
      st.pages.push(page);
      drawPages();
      const fd = new FormData();
      fd.append("photo", file, file.name || "photo.jpg");
      try {
        const res = await fetch("/api/studio/scan/clean", { method: "POST", body: fd, headers: { "X-M2Lab": "1" }, credentials: "same-origin" });
        if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || "Could not clean this photo");
        page.info = JSON.parse(res.headers.get("X-Scan-Info") || "{}");
        page.cleaned = await res.blob();
        URL.revokeObjectURL(page.url);
        page.url = URL.createObjectURL(page.cleaned);
        page.state = "ready";
      } catch (e) {
        page.state = "ready"; page.useOriginal = true;
        page.info = { notes: [e.message] };
      }
      drawPages();
      announce(`Page ${st.pages.indexOf(page) + 1} ready`);
    }
  }

  function pageNote(p) {
    if (p.state === "cleaning") return "Finding the page…";
    if (p.useOriginal) return "As taken";
    const i = p.info || {};
    if (i.cropped) return i.deskew_degrees ? `Flattened and straightened ${Math.abs(i.deskew_degrees).toFixed(1)}°` : "Flattened";
    return (i.notes && i.notes[0]) || "Cleaned";
  }

  function drawPages() {
    const st = scanState;
    const box = $("#scan-pages");
    if (!box) return;
    const noun = st.kind === "receipt" ? "receipt" : "page";
    box.innerHTML = st.pages.map((p, i) => `
      <li class="scan-page${p.state === "cleaning" ? " busy" : ""}" data-pid="${p.id}">
        <div class="scan-thumb"><img src="${p.useOriginal ? URL.createObjectURL(p.original) : p.url}" alt="${h(noun)} ${i + 1}" class="rot-${p.rotate}"></div>
        <div class="scan-cap"><strong>${noun[0].toUpperCase() + noun.slice(1)} ${i + 1}</strong><span class="small muted">${h(pageNote(p))}</span></div>
        <div class="scan-tools">
          <button class="st-ic" type="button" data-rot aria-label="Rotate ${h(noun)} ${i + 1}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 11a8 8 0 1 1-2.3-5.7M20 4v5h-5"/></svg></button>
          ${p.cleaned ? `<button class="btn sm ghost" type="button" data-orig aria-pressed="${p.useOriginal}" aria-label="${p.useOriginal ? "Use the cleaned photo" : "Use the original photo"}" title="${p.useOriginal ? "Use the cleaned photo" : "Use the original photo"}">${p.useOriginal ? "Cleaned" : "Original"}</button>` : ""}
          <button class="st-ic" type="button" data-del aria-label="Remove ${h(noun)} ${i + 1}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
        </div>
      </li>`).join("");
    $$(".scan-page", box).forEach((li) => {
      const p = st.pages.find((x) => x.id === li.dataset.pid);
      $("[data-rot]", li).addEventListener("click", () => { p.rotate = (p.rotate + 90) % 360; drawPages(); });
      $("[data-orig]", li)?.addEventListener("click", () => { p.useOriginal = !p.useOriginal; drawPages(); });
      $("[data-del]", li).addEventListener("click", () => { st.pages = st.pages.filter((x) => x !== p); drawPages(); });
    });
    const go = $("#scan-go");
    const ready = st.pages.filter((p) => p.state === "ready").length;
    const n = st.pages.length;
    const pSel = $("#scan-proj");
    const pName = pSel && pSel.value !== "all" ? pSel.selectedOptions[0].textContent : "";
    const label = (st.kind === "receipt"
      ? `Add ${n} receipt${n === 1 ? "" : "s"}` + (($("#scan-group")?.value || "").trim() ? ` to ${($("#scan-group").value || "").trim()}` : "")
      : `Save ${n} page${n === 1 ? "" : "s"} as one PDF`) + (pName ? ` in ${pName}` : "");
    go.innerHTML = n ? `<button class="btn primary" id="scan-send" type="button"${ready < n || st.busy ? " disabled" : ""}>${h(label)}</button>
      <button class="btn ghost" id="scan-clear" type="button">Start over</button>` : "";
    $("#scan-send")?.addEventListener("click", sendScan);
    $("#scan-clear")?.addEventListener("click", () => { st.pages = []; drawScan(); });
    const cam = $(".scan-cam span");
    if (cam) cam.textContent = n ? "Take another" : "Take a photo";
  }

  async function rotated(blob, deg) {
    if (!deg) return blob;
    const bmp = await createImageBitmap(blob);
    const c = document.createElement("canvas");
    const swap = deg % 180 !== 0;
    c.width = swap ? bmp.height : bmp.width; c.height = swap ? bmp.width : bmp.height;
    const g = c.getContext("2d");
    g.translate(c.width / 2, c.height / 2); g.rotate((deg * Math.PI) / 180);
    g.drawImage(bmp, -bmp.width / 2, -bmp.height / 2);
    return new Promise((ok) => c.toBlob(ok, "image/jpeg", 0.9));
  }

  async function sendScan() {
    const st = scanState;
    if (st.busy) return;
    st.busy = true; drawPages();
    const group = ($("#scan-group")?.value || "").trim();
    if (st.kind === "receipt") localStorage.setItem("m2lab.scan.trip", group);
    const fd = new FormData();
    fd.append("kind", st.kind);
    fd.append(st.kind === "receipt" ? "trip" : "title", group);
    const pid = $("#scan-proj")?.value;
    if (pid && pid !== "all") fd.append("project", pid);
    const allCleaned = st.pages.every((p) => p.cleaned && !p.useOriginal);
    fd.append("cleaned", allCleaned ? "1" : "0");
    for (const [i, p] of st.pages.entries()) {
      const src = p.useOriginal || !p.cleaned ? p.original : p.cleaned;
      fd.append("pages", await rotated(src, p.rotate), `page-${i + 1}.jpg`);
    }
    try {
      const r = await api("/scan", { method: "POST", body: fd });
      const n = st.pages.length;
      toast(st.kind === "receipt" ? `${n} receipt${n === 1 ? "" : "s"} sent. You'll be asked to check ${n === 1 ? "it" : "them"} in a moment.`
        : "Pages saved. The text is being read now.");
      if (isPhone()) rememberSent(st.kind, group, n);
      st.pages = [];
      if (!r.ocr && app.state.settings && app.state.settings.provider === "none") setTimeout(() => toast("No OCR or AI model is set up, so the text can't be read yet."), 3300);
    } catch (e) { toast(e.message); }
    st.busy = false;
    drawScan();
  }

  // A paired phone cannot list jobs (results stay on the computer), so it keeps
  // its own short note of what it sent, on the phone only.
  const SENT_KEY = "m2lab.scan.sent";
  const sentList = () => { try { return JSON.parse(localStorage.getItem(SENT_KEY) || "[]"); } catch { return []; } };
  function rememberSent(kind, group, n) {
    localStorage.setItem(SENT_KEY, JSON.stringify([{ kind, group, n, at: Date.now() }, ...sentList()].slice(0, 8)));
  }

  async function drawScanJobs() {
    const box = $("#scan-jobs");
    if (!box) return;
    if (isPhone()) {
      const sent = sentList();
      const what = (e) => e.kind === "receipt" ? `${e.n} receipt${e.n === 1 ? "" : "s"}` : `${e.n} page${e.n === 1 ? "" : "s"} (${e.kind})`;
      box.innerHTML = sent.length
        ? `<ul class="plain small">${sent.map((e) => `<li>${h(what(e))}${e.group ? ` · ${h(e.group)}` : ""} · <span class="muted">${h(new Date(e.at).toLocaleString())}</span></li>`).join("")}</ul>`
        : `<p class="small muted">Nothing sent from this phone yet.</p>`;
      return;
    }
    let jobs;
    try { jobs = await api("/jobs"); } catch { return; }
    if (!box.isConnected) return;
    const mine = jobs.filter((j) => /^(receipt|book|note|document)--/.test(j.name)).sort((a, b) => b.created_at - a.created_at).slice(0, 8);
    drawList(box, mine.length ? mine.map(jobRow).join("") : `<p class="small muted">Nothing scanned yet.</p>`);
  }

  /* ── expenses ──────────────────────────────────────────────────────────── */
  const money = (v) => (v == null ? "" : Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
  const totalsText = (t) => Object.entries(t || {}).map(([c, v]) => `${money(v)} ${c}`).join(" + ") || "0.00";

  async function viewExpenses(r) {
    if (r.arg) return viewTrip(r.arg);
    history.replaceState(null, "", "#/scan?tab=receipts");  // Expenses now lives inside Scan
    return viewReceipts();
  }

  async function viewReceipts() {
    let data;
    try { data = await api("/expenses"); } catch (e) { main.innerHTML = `<div class="empty"><h1>Receipts</h1><p>${h(e.message)}</p></div>`; return; }
    const unchecked = data.trips.reduce((n, t) => n + (t.unreviewed || 0), 0);
    main.innerHTML = `
      <div class="sc-head">
        <div><h1>Scan</h1>
          <p class="lede">Receipts you scan go into a trip. Check them, then download the report as Excel or CSV. <button type="button" class="pair-link" data-pair>${PHONE_ICON}<span>Use your phone</span></button></p></div>
        ${scanTabs("receipts", data.trips.length)}
      </div>
      ${data.trips.length ? `
      <div class="sc-rc-bar"><p class="small muted">${data.trips.length} trip${data.trips.length === 1 ? "" : "s"} · ${data.trips.reduce((n, t) => n + t.count, 0)} receipts${unchecked ? ` · <span class="chip warn sm">${unchecked} to check</span>` : ""}</p>
        <a class="btn primary sm" href="#/scan">${KIND_ICON.receipt}<span>Scan a receipt</span></a></div>
      <div class="sc-trips">${data.trips.map((t) => `
        <a class="card sc-trip" href="#/expenses/${enc(t.slug)}">
          <span class="sc-trip-i" aria-hidden="true">${KIND_ICON.receipt}</span>
          <h3>${h(t.name)}</h3>
          <p class="sc-trip-total">${h(t.home_total != null ? `${money(t.home_total)} ${t.home_currency}` : totalsText(t.totals))}</p>
          <p class="small muted">${t.count} receipt${t.count === 1 ? "" : "s"}${t.first ? ` · ${h(t.first)}${t.last !== t.first ? ` to ${h(t.last)}` : ""}` : ""}</p>
          ${t.unreviewed ? `<span class="chip warn sm">${t.unreviewed} not checked</span>` : `<span class="chip ok sm">All checked</span>`}
        </a>`).join("")}</div>`
      : `<div class="sc-empty card">
          <div class="sc-drop-art" aria-hidden="true">${KIND_ICON.receipt}</div>
          <h2>No receipts yet</h2><p class="muted">Snap a receipt and it lands in a trip, ready for an expense report in Excel or CSV.</p>
          <p class="row sc-empty-go"><a class="btn primary" href="#/scan">Scan a receipt</a> <button class="btn" type="button" id="try-r">Try sample receipts</button></p></div>`}`;
    $("#try-r")?.addEventListener("click", async (ev) => {
      ev.target.disabled = true;
      try { await api("/samples", { method: "POST", body: { set: "receipts" } }); toast("Three sample receipts from a Lisbon trip were added. Check them in the Inbox."); location.hash = "#/inbox"; }
      catch (e) { toast(e.message); ev.target.disabled = false; }
    });
  }

  async function viewTrip(slug) {
    let t;
    try { t = await api(`/expenses/${enc(slug)}`); } catch (e) {
      main.innerHTML = `<a class="back" href="#/scan?tab=receipts">← Receipts</a><div class="empty"><h1>Not found</h1><p>${h(e.message)}</p></div>`; return;
    }
    const curs = Object.keys(t.totals).filter((c) => c !== "?");
    const base = `/api/studio/expenses/${enc(slug)}/download/`;
    const home = t.home_currency || (curs.length === 1 ? curs[0] : "");
    main.innerHTML = `
      <a class="back" href="#/scan?tab=receipts">← Receipts</a>
      <h1>${h(t.name)}</h1>
      <p class="row muted"><span>${t.count} receipt${t.count === 1 ? "" : "s"}${t.first ? ` · ${h(t.first)}${t.last !== t.first ? ` to ${h(t.last)}` : ""}` : ""}</span>
        ${t.unreviewed ? `<span class="chip warn">${t.unreviewed} not checked by you</span>` : `<span class="chip ok">All checked</span>`}</p>
      <div class="trip-head">
        <div><div class="small muted">Total</div><div class="trip-total big">${h(t.home_total != null ? `${money(t.home_total)} ${t.home_currency}` : totalsText(t.totals))}</div>
          ${t.home_total != null && curs.length > 1 ? `<div class="small muted">${h(totalsText(t.totals))}</div>` : ""}</div>
        <div class="row">
          <a class="btn primary sm" href="${base}expense-report.xlsx">Excel</a>
          <a class="btn sm" href="${base}expenses.csv">CSV</a>
          <a class="btn sm" href="${base}expense-report.md">Report</a>
        </div>
      </div>
      ${curs.length > 1 || t.home_currency ? `
      <details class="card rates"${t.missing_rates.length ? " open" : ""}><summary>Currencies${t.missing_rates.length ? `: add a rate for ${h(t.missing_rates.join(", "))}` : ""}</summary>
        <form id="rates" class="stack">
          <label class="field">Report in<input type="text" id="home" value="${h(home)}" maxlength="3" placeholder="EUR" autocapitalize="characters"></label>
          ${curs.filter((c) => c !== home).map((c) => `<label class="field">1 ${h(c)} =<input type="number" step="any" min="0" data-rate="${h(c)}" value="${h(t.rates[c] ?? "")}" placeholder="rate"> <span class="muted">${h(home || "home currency")}</span></label>`).join("")}
          <p class="small muted">Rates you type stay on this computer; use the rates your employer asks for.</p>
          <button class="btn sm primary" type="submit">Save</button>
        </form></details>` : ""}
      <div class="table-wrap"><table class="exp">
        <thead><tr><th>Date</th><th>Merchant</th><th>Category</th><th class="num">Amount</th><th>Paid with</th><th></th></tr></thead>
        <tbody>${t.items.map((it) => `
          <tr data-item="${it.id}">
            <td>${h(it.date || "—")}</td>
            <td><a href="#/job/${enc(it.job_id)}">${h(it.merchant || it.file)}</a>${it.reviewed ? "" : ' <span class="chip warn sm">not checked</span>'}<span class="phone-only small muted">${h(it.category || "")}</span></td>
            <td><select data-cat aria-label="Category">${t.categories.map((c) => `<option${c === it.category ? " selected" : ""}>${h(c)}</option>`).join("")}</select></td>
            <td class="num">${h(money(it.total))} ${h(it.currency)}${it.home_amount != null && it.currency !== t.home_currency ? `<br><span class="small muted">${h(money(it.home_amount))} ${h(t.home_currency)}</span>` : ""}</td>
            <td>${h(it.payment || "")}</td>
            <td><button class="st-ic" type="button" data-rm aria-label="Remove ${h(it.merchant || it.file)} from this trip"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button></td>
          </tr>`).join("")}</tbody>
      </table></div>
      <h2 class="scan-h">By category</h2>
      <ul class="cats">${Object.entries(t.by_category).map(([c, per]) => `<li><span>${h(c)}</span><span>${h(totalsText(per))}</span></li>`).join("")}</ul>
      <p class="row"><a class="btn" href="#/scan">Scan another receipt</a></p>`;
    $("#rates")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const rates = {};
      $$("[data-rate]").forEach((i) => { if (i.value) rates[i.dataset.rate] = +i.value; });
      try { await api(`/expenses/${enc(slug)}`, { method: "POST", body: { home_currency: $("#home").value.trim().toUpperCase(), rates } }); toast("Saved."); viewTrip(slug); }
      catch (err) { toast(err.message); }
    });
    $$("tr[data-item]").forEach((tr) => {
      const id = tr.dataset.item;
      $("[data-cat]", tr).addEventListener("change", async (e) => {
        try { await api(`/expenses/items/${id}`, { method: "POST", body: { category: e.target.value } }); toast("Category changed."); viewTrip(slug); } catch (err) { toast(err.message); }
      });
      $("[data-rm]", tr).addEventListener("click", async () => {
        try { await api(`/expenses/items/${id}`, { method: "DELETE" }); toast("Removed from the trip. The receipt itself is still in the Inbox."); viewTrip(slug); }
        catch (err) { toast(err.message); }
      });
    });
  }

  function expensesCard(result) {
    const trips = (result && result.outputs && result.outputs.expenses) || [];
    if (!trips.length) return "";
    return `<div class="card"><h3>Expense report</h3><p class="small muted">This receipt was added to its trip.</p>
      <div class="row">${trips.map((t) => `<a class="btn sm primary" href="#/expenses/${enc(t)}">Open the trip</a>`).join("")}</div></div>`;
  }

  // ── job page ──────────────────────────────────────────────────────────────
  async function viewJob(r) {
    const id = r.arg;
    let data;
    try { data = await api(`/jobs/${enc(id)}`); } catch (e) {
      main.innerHTML = `<a class="back" href="#/inbox">← Inbox</a><div class="empty"><h1>Not found</h1><p>${h(e.message)}</p></div>`;
      return;
    }
    const js = { id, data, lastEvent: 0, events: [], fileIdx: 0, tab: "title_block" };
    js.events = data.events;
    js.lastEvent = data.events.length ? data.events[data.events.length - 1].id : 0;
    drawJob(js);
    const ev = r.q.get("ev");
    if (ev && EV_ID.test(ev) && $("#viewer")) setTimeout(() => jumpTo(js, ev), 50);
    if (!TERMINAL.has(data.job.status)) {
      every(1200, async () => {
        let evs;
        try { evs = await api(`/jobs/${enc(id)}/events?after=${js.lastEvent}`); } catch { return; }
        if (!evs.length) return;
        js.events.push(...evs);
        js.lastEvent = evs[evs.length - 1].id;
        const statusChanged = evs.some((e) => e.kind === "status");
        if (statusChanged) {
          js.data = await api(`/jobs/${enc(id)}`);
          drawJob(js);
          announce(js.data.job.status_text);
          if (TERMINAL.has(js.data.job.status)) stopTimers();
        } else {
          drawLive(js);
        }
      });
    }
  }

  let pageJs = null; // the job on screen, for citation labels in shared helpers
  function drawJob(js) {
    pageJs = js;
    const { job, result } = js.data;
    const dotCls = RUNNING.has(job.status) ? "running" : job.status;
    const dp = jobDoc(job, result);
    const summary = withTitle((result && result.summary) || job.summary || "", job, dp);
    const showReview = job.status === "needs_review" && job.review;
    const done = TERMINAL.has(job.status);
    // a finished job with files to read opens as a reader (forecasts keep their chart page)
    const reader = !showReview && done && job.status !== "skipped" && result && (result.files || []).length
      && !(result.forecasts && Object.keys(result.forecasts).length);
    main.classList.toggle("is-studio", !!(showReview || reader));
    studioJob = showReview || reader ? js : null;
    if (showReview || reader) {
      main.innerHTML = showReview ? reviewStudio(js) : readerStudio(js);
      drawLive(js);
      bindJob(js);
      return;
    }
    main.innerHTML = `
      <a class="back" href="#/inbox">← Inbox</a>
      <h1 class="job-title">${h(dp.title)}</h1>
      <p class="job-file small muted">${dp.by ? `${h(dp.by)}, ` : ""}<span class="mono" title="${h(dp.file)}">${h(dp.file)}</span></p>
      <p class="row muted"><span class="dot ${h(dotCls)}" aria-hidden="true"></span><span>${h(job.status_text)}</span>${job.mode ? `<span class="chip">${h(job.mode)}</span>` : ""}${canStop(job.status) ? `<button class="btn sm ghost" type="button" data-stop="${h(job.id)}">Stop</button>` : ""}</p>
      ${summary && !(result && result.forecasts && Object.keys(result.forecasts).length) ? `<p class="summary">${h(summary)}</p>` : ""}
      ${forecastCard(job, result)}
      ${done && job.status !== "skipped" ? nextPrompts(job, result) : ""}
      <div class="grid-2">
        <div class="stack">
          ${result ? findingsCard(result, js) : `<div class="card"><h3>Working on it</h3><p class="muted">Findings appear here as soon as the checks run.</p></div>`}
          ${result && result.files && result.files.length ? extractionCard(js) : ""}
        </div>
        <div class="stack">
          <div class="card" id="live"></div>
          ${done && result ? expensesCard(result) + downloadsCard(job) : ""}
        </div>
      </div>`;
    drawLive(js);
    bindJob(js);
    bindStopButtons(main);
    mountForecastCharts(js);
  }

  /* interactive forecast charts (fcchart.js); state such as zoom survives re-renders */
  function mountForecastCharts(js) {
    const fcs = (js.data.result && js.data.result.forecasts) || {};
    document.querySelectorAll("[data-fcx]").forEach((box) => {
      const fc = fcs[box.dataset.fcx];
      if (fc && fc.chart && window.M2Chart) window.M2Chart.mount(box, fc.chart, `${js.id}:${box.dataset.fcx}`);
    });
  }

  function drawLive(js) {
    const box = $("#live");
    if (!box) return;
    const evs = js.events;
    // steps from the recipe event, states from step events
    const recipeEv = [...evs].reverse().find((e) => e.kind === "recipe");
    const steps = (recipeEv && recipeEv.detail.steps) || [];
    const stateOf = {};
    evs.filter((e) => e.kind === "step").forEach((e) => { stateOf[e.detail.step] = e.detail.state; });
    const lastAct = [...evs].reverse().find((e) => !["step", "status", "recipe"].includes(e.kind));
    const stepsHtml = steps.map((st) => {
      const s = stateOf[st.id] || "";
      const waiting = s === "running" && js.data.job.status === "needs_review";
      const live = waiting ? `<div class="live">Waiting for you (see above)</div>`
        : s === "running" && lastAct ? `<div class="live">${h(lastAct.title)}</div>` : "";
      return `<li class="${h(s)}"><span class="marker" aria-hidden="true">${s === "done" ? "✓" : ""}</span>
        <div><div>${h(st.title)}</div><div class="worker">${h(st.worker)}</div>${live}</div></li>`;
    }).join("");
    const planEv = [...evs].reverse().find((e) => e.kind === "plan" && e.detail && Array.isArray(e.detail.todos));
    const plan = planEv ? `<h3>Agent plan</h3><ul class="plan">${planEv.detail.todos.map((t) => `<li class="${h(t.status)}">${h(t.content)}</li>`).join("")}</ul>` : "";
    const feed = evs.filter((e) => !["step", "recipe"].includes(e.kind)).slice(-80).reverse()
      .map((e) => `<li><time>${h(clock(e.ts))}</time><span>${h(e.title)}</span></li>`).join("");
    const open = box.querySelector("details")?.open ? " open" : "";
    box.innerHTML = `
      <h3>How it's being processed</h3>
      ${recipeEv ? `<p class="small muted">${h(recipeEv.title)}</p>` : ""}
      <ol class="steps">${stepsHtml || "<li><span class='marker'></span><div class='muted'>Waiting its turn…</div></li>"}</ol>
      ${plan}
      <details${open}><summary>Activity (${evs.length})</summary><ul class="feed">${feed}</ul></details>`;
  }

  const TB_FIELDS = ["drawing_number", "title", "revision", "material", "scale", "drawn_by", "date"];
  const DOC_TYPES = ["engineering_drawing", "bill_of_materials", "technical_document", "receipt", "book_pages", "notes", "general_document", "data_file", "time_series", "image", "unknown"];

  /* ── review studio ─────────────────────────────────────────────────────────
     While a job waits for a person, its page becomes a studio: pages on the left
     (like clips in an editor), the page itself in the middle with boxes where
     each value was read, an inspector on the right, and a bar with the decision.
     Edits stay in fieldset[data-file] so decide() collects every file's edits. */
  let studioJob = null;
  const SEV_ORDER = { critical: 0, major: 1, minor: 2, info: 3 };
  const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4];

  const RECEIPT_FIELDS = ["merchant", "date", "total", "currency", "tax", "category", "payment", "trip"];
  function reviewFields(f) {
    const tb = f.title_block || {};
    const fields = f.doc_type === "receipt" ? RECEIPT_FIELDS.filter((k) => k in tb || ["merchant", "date", "total", "currency"].includes(k))
      : TB_FIELDS.filter((k) => k in tb || f.doc_type === "engineering_drawing");
    Object.keys(tb).forEach((k) => { if (!fields.includes(k)) fields.push(k); });
    return fields;
  }
  function fileFindings(js, fid) {
    const all = (js.data.result && js.data.result.findings) || [];
    const many = ((js.data.job.review || {}).files || []).length > 1;
    const list = all.filter((x) => !many || (x.evidence || []).some((e) => e.startsWith(fid + ":")) || !(x.evidence || []).length)
      .sort((a, b) => isAside(a) - isAside(b) || (SEV_ORDER[shownIssue(a).severity] ?? 9) - (SEV_ORDER[shownIssue(b).severity] ?? 9));
    // remarks that something is missing sit together, where the first of them was
    const gaps = list.filter(isGap);
    return list.flatMap((x) => (x === gaps[0] ? gaps : isGap(x) ? [] : [x]));
  }
  /* remarks that something is not there are shown as one group (the same rule as in_group in gaps.py, for the report) */
  const isGap = (x) => !!x.gap && x.origin === "agent" && x.severity === "major" && !x.user_edit;
  // two or more of them become one card that still names each one
  function gapCards(js, items, cards) {
    const at = items.findIndex(isGap), n = items.filter(isGap).length;
    if (n < 2) return cards;
    const group = `<li class="st-gaps"><details${js.gapsOpen ? " open" : ""}>
      <summary><span class="sev major">major</span><strong>Missing details</strong> <span class="muted">${n} remarks</span>
        <span class="st-gaplist">${items.slice(at, at + n).map((x) => `<span>${h(x.title)}</span>`).join("")}</span></summary>
      <ol class="st-issues">${cards.slice(at, at + n).join("")}</ol></details></li>`;
    return [...cards.slice(0, at), group, ...cards.slice(at + n)];
  }
  /* smaller points go under "Also noticed" (the same rule as is_aside in repeats.py, which the report uses) */
  function isAside(x0) {
    const x = shownIssue(x0);
    return x.severity === "info" || (x.severity === "minor" && x.origin === "agent");
  }
  // the main issues, then the smaller ones folded away; when there are only smaller ones, they are simply the list
  function issueCards(js, items, cards) {
    const n = items.filter((x) => !isAside(x)).length;
    if (!n || n === items.length) return gapCards(js, items, cards).join("");
    return `${gapCards(js, items.slice(0, n), cards.slice(0, n)).join("")}<li class="st-also"><details${js.asideOpen ? " open" : ""}>
      <summary>Also noticed <span class="muted">${items.length - n} smaller point${items.length - n > 1 ? "s" : ""}</span></summary>
      <ol class="st-issues">${cards.slice(n).join("")}</ol></details></li>`;
  }
  const mainCount = (items) => items.filter((x) => !isAside(x)).length || items.length;
  function bindAside(js, root) {
    $(".st-also > details", root)?.addEventListener("toggle", (e) => { js.asideOpen = e.target.open; });
    $(".st-gaps > details", root)?.addEventListener("toggle", (e) => { js.gapsOpen = e.target.open; });
  }
  // an issue as you see it: your edit, where you made one, over the agent's wording
  function shownIssue(x) {
    return { ...x, ...(x.user_edit || {}) };
  }

  function reviewStudio(js) {
    const dp = jobDoc(js.data.job, js.data.result);
    const rv = js.data.job.review;
    const job = js.data.job;
    const files = rv.files || [];
    const full = (js.data.result && js.data.result.files) || [];
    const fileForms = files.map((f, i) => {
      const tb = f.title_block || {};
      const rich = (full.find((x) => x.file_id === f.file_id) || {}).title_block || {};
      const fields = reviewFields(f);
      return `
        <fieldset class="st-fields" data-file="${h(f.file_id)}"${i ? " hidden" : ""}>
          <legend class="sr-only">Values read from ${h(f.name)}</legend>
          <label class="st-type">Type
            <select data-k="doc_type" aria-label="File type for ${h(f.name)}">${(DOC_TYPES.includes(f.doc_type) || !f.doc_type ? DOC_TYPES : [f.doc_type, ...DOC_TYPES]).map((t) => `<option value="${t}"${t === f.doc_type ? " selected" : ""}>${t.replace(/_/g, " ")}</option>`).join("")}</select>
          </label>
          ${fields.length ? fields.map((k) => {
            const r = rich[k] || {};
            const label = k.replace(/_/g, " ");
            return `
            <div class="st-field" data-field="${h(k)}" data-fid="${h(f.file_id)}"${r.evidence ? ` data-evid="${h(r.evidence)}"` : ""}>
              <label class="st-flabel" for="fld-${h(f.file_id)}-${h(k)}">${h(label)}${r.by === "agent" ? ' <span class="st-src">agent</span>' : ""}</label>
              <div class="st-frow">
                <input type="text" id="fld-${h(f.file_id)}-${h(k)}" data-k="${h(k)}" value="${h(tb[k] || "")}" autocomplete="off" spellcheck="false">
                <button class="st-ic" type="button" data-locate="${h(k)}" aria-label="Show where ${h(label)} was read"${tb[k] ? "" : " disabled"}><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="6"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/></svg></button>
                <button class="st-ic st-ok" type="button" data-ok aria-pressed="false" aria-label="${h(label)} looks right"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg></button>
              </div>
              ${r.loc ? `<span class="st-where">${h(r.loc)}${r.box ? "" : " · place on the page not known"}</span>` : ""}
            </div>`; }).join("")
            : `<p class="small muted">No values to confirm for this file. Look through it, then approve or reject.</p>`}
        </fieldset>`;
    }).join("");
    const picker = files.length > 1
      ? `<div class="seg st-files" role="group" aria-label="File to review">${files.map((x, i) => `<button type="button" data-vfi="${i}" aria-pressed="${i === (js.vfi || 0)}">${h(x.name)}</button>`).join("")}</div>` : "";
    return `
      <section class="studio" aria-labelledby="st-h">
        <header class="st-top">
          <a class="st-back" href="#/inbox" aria-label="Back to the inbox">←</a>
          <div class="st-name">
            <h1 id="st-h" title="${h(dp.title)}">${h(dp.title)}</h1>
            <p class="st-sub"><span class="st-state"><span class="dot needs_review" aria-hidden="true"></span>Waiting for your review</span>${dp.by ? `<span class="st-src">${h(dp.by)}</span>` : ""}<span class="st-file" title="${h(dp.file)}">${h(dp.file)}</span></p>
          </div>
          ${picker}
          <span class="spacer"></span>
          <div class="seg st-views" role="tablist" aria-label="How to view the file" id="st-views"></div>
          <div class="seg st-tools" role="group" aria-label="Page tools" id="st-tools">
            <button type="button" data-tool="select" aria-pressed="true" title="Select (V)"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4l12 7-5.5 1.5L10 18z"/></svg><span>Select</span></button>
            <button type="button" data-tool="pin" aria-pressed="false" title="Add a note (N)"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 21s-6-5.3-6-10a6 6 0 0 1 12 0c0 4.7-6 10-6 10z"/><circle cx="12" cy="11" r="2"/></svg><span>Note</span></button>
            <button type="button" data-tool="box" aria-pressed="false" title="Draw a box (B)"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="6" width="16" height="12" rx="1.5" stroke-dasharray="3 2.5"/></svg><span>Box</span></button>
          </div>
          <div class="st-zoom" role="group" aria-label="Zoom" id="st-zoom">
            <button class="st-ic" type="button" data-zoom="-1" aria-label="Zoom out" title="Zoom out (−)"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 12h12"/></svg></button>
            <button class="st-zval" type="button" data-zoom="fit" title="Fit to width (0)" id="st-zval">Fit</button>
            <button class="st-ic" type="button" data-zoom="1" aria-label="Zoom in" title="Zoom in (+)"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 12h12M12 6v12"/></svg></button>
          </div>
          <div class="st-file-actions" id="st-fa"></div>
        </header>

        <nav class="st-strip" id="st-strip" aria-label="Pages"></nav>

        <div class="st-stage" id="viewer" aria-label="The file"></div>

        <aside class="st-inspector" aria-label="Inspector">
          ${rv.forecast_plans ? `<section class="st-sec st-fc">
            <h2 class="st-h">Forecast plan</h2>
            <p class="st-hint">The agent's plan. Change anything, then approve to run the forecast.</p>
            ${forecastPlanForms(rv.forecast_plans)}
          </section>` : ""}
          <section class="st-sec">
            <h2 class="st-h">Issues <span class="st-count" id="st-icount"></span></h2>
            <ol class="st-issues" id="st-issues"></ol>
          </section>
          <section class="st-sec">
            <h2 class="st-h">What was read</h2>
            <p class="st-hint">Fix anything that is wrong. Click a value to see it on the page, then tick it.</p>
            ${fileForms}
          </section>
          <section class="st-sec">
            <h2 class="st-h">Your notes <span class="st-count" id="st-mcount"></span></h2>
            <ol class="st-marklist" id="st-marklist"></ol>
          </section>
          <section class="st-sec">
            <label class="st-flabel st-plain" for="rv-note">Note for the record (optional)</label>
            <textarea id="rv-note" maxlength="500" rows="2" placeholder="Why you approved or rejected"></textarea>
          </section>
          <details class="st-sec st-more"><summary>How it was processed</summary><div id="live"></div></details>
        </aside>

        <footer class="st-bar">
          <div class="st-progress" aria-live="polite">
            <div class="st-meter" aria-hidden="true"><i id="st-meter"></i></div>
            <span id="st-ptext"></span>
          </div>
          <span class="st-keys" aria-hidden="true"><kbd>←</kbd><kbd>→</kbd> pages · <kbd>J</kbd><kbd>K</kbd> issues · <kbd>+</kbd><kbd>−</kbd> zoom</span>
          <span class="spacer"></span>
          <button class="btn danger" id="reject" type="button">Reject</button>
          <button class="btn primary" id="approve" type="button"><span>Approve</span><span class="st-long">${rv.forecast_plans ? "and run the forecast" : "and publish"}</span></button>
        </footer>
      </section>`;
  }

  /* ── reader: a finished job opens like the review studio, to read and ask ──
     Pages on the left, the page in the middle, and on the right an Overview
     (summary and issues), Ask (a chat about this file whose answers link to
     the page) and Details (what was read, results, how it was processed). */
  const docChats = new Map();
  const RD_TABS = [["overview", "Overview"], ["ask", "Ask"], ["details", "Details"]];
  function readerStudio(js) {
    const dp = jobDoc(js.data.job, js.data.result);
    const { job, result } = js.data;
    const files = result.files || [];
    const nFind = mainCount(result.findings || []);
    const picker = files.length > 1
      ? `<div class="seg st-files" role="group" aria-label="File">${files.map((x, i) => `<button type="button" data-rfi="${i}" aria-pressed="${i === (js.vfi || 0)}">${h(niceName(x.name))}</button>`).join("")}</div>` : "";
    js.rtab = js.rtab || localStorage.getItem("m2lab.readerTab") || "overview";
    const base = `/api/studio/jobs/${enc(job.id)}/files/`;
    return `
      <section class="studio reader" aria-labelledby="st-h">
        <header class="st-top">
          <a class="st-back" href="#/inbox" aria-label="Back to the inbox">←</a>
          <div class="st-name">
            <h1 id="st-h" title="${h(dp.title)}">${h(dp.title)}</h1>
            <p class="st-sub"><span class="st-state"><span class="dot ${h(job.status)}" aria-hidden="true"></span>${h(job.status_text || job.status)}</span>${dp.by ? `<span class="st-src">${h(dp.by)}</span>` : ""}<span class="st-file" title="${h(dp.file)}">${h(dp.file)}</span></p>
          </div>
          ${picker}
          <span class="spacer"></span>
          <div class="seg st-views" role="tablist" aria-label="How to view the file" id="st-views"></div>
          <div class="st-zoom" role="group" aria-label="Zoom" id="st-zoom">
            <button class="st-ic" type="button" data-zoom="-1" aria-label="Zoom out" title="Zoom out (−)"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 12h12"/></svg></button>
            <button class="st-zval" type="button" data-zoom="fit" title="Fit to width (0)" id="st-zval">Fit</button>
            <button class="st-ic" type="button" data-zoom="1" aria-label="Zoom in" title="Zoom in (+)"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 12h12M12 6v12"/></svg></button>
          </div>
          <div class="st-file-actions" id="st-fa"></div>
        </header>

        <nav class="st-strip" id="st-strip" aria-label="Pages"></nav>

        <div class="st-stage" id="viewer" aria-label="The file"></div>

        <aside class="st-inspector rd-side" aria-label="About this file">
          <div class="seg rd-tabs" role="tablist" aria-label="Panel">${RD_TABS.map(([k, l]) => `<button type="button" role="tab" id="rdt-${k}" data-rtab="${k}" aria-controls="rdp-${k}" aria-selected="${k === js.rtab}">${l}${k === "overview" && nFind ? ` <span class="st-count">${nFind}</span>` : ""}</button>`).join("")}</div>
          <div class="rd-panel" role="tabpanel" id="rdp-overview" aria-labelledby="rdt-overview"${js.rtab === "overview" ? "" : " hidden"}></div>
          <div class="rd-panel rd-askp" role="tabpanel" id="rdp-ask" aria-labelledby="rdt-ask"${js.rtab === "ask" ? "" : " hidden"}></div>
          <div class="rd-panel" role="tabpanel" id="rdp-details" aria-labelledby="rdt-details"${js.rtab === "details" ? "" : " hidden"}>
            ${expensesCard(result)}
            ${extractionCard(js)}
            <details class="st-sec st-more"><summary>How it was processed</summary><div id="live"></div></details>
          </div>
        </aside>

        <footer class="st-bar">
          <span class="st-keys" aria-hidden="true"><kbd>←</kbd><kbd>→</kbd> pages · <kbd>J</kbd><kbd>K</kbd> issues · <kbd>+</kbd><kbd>−</kbd> zoom</span>
          <span class="spacer"></span>
          <a class="btn sm ghost" href="${base}report.md?download=1">Report</a>
          <a class="btn sm ghost" href="${base}extraction.xlsx?download=1">Excel</a>
          <a class="btn sm ghost st-long" href="${base}result.json?download=1">JSON</a>
          <button class="btn sm" id="rerun" type="button" title="Read the whole file again from the start, as a new result">Run again</button>
        </footer>
      </section>`;
  }
  function selectReaderFile(js, idx) {
    js.vfi = idx;
    js.hl = null; js.sel = null; js.vtab = null; js.page = 1; js.zoom = 1;
    $$("[data-rfi]").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.rfi === idx)));
    drawViewer(js);
    drawOverview(js);
  }
  function drawOverview(js) {
    const box = $("#rdp-overview");
    if (!box) return;
    const { job, result } = js.data;
    const summary = withTitle(result.summary || job.summary || "", job, jobDoc(job, result));
    const f = viewerFile(js);
    const items = f ? fileFindings(js, f.file_id) : [];
    js.issues = items;
    box.innerHTML = `
      ${summary ? `<section class="st-sec"><h2 class="st-h">Summary</h2><div class="rd-summary">${md(summary, citeText(js))}</div></section>` : ""}
      <section class="st-sec">
        <h2 class="st-h">Issues <span class="st-count">${mainCount(items) || ""}</span></h2>
        ${items.length ? `<p class="rd-help rd-legend"><strong>Agree</strong> if it's a real problem, <strong>Dismiss</strong> if it isn't. Your choice goes into the report and Excel file. Nothing is sent back to the agent.</p>` : ""}
        ${items.length ? `<ol class="st-issues">${issueCards(js, items, items.map((x0, i) => { const x = shownIssue(x0); return js.editing === x.id ? issueEditor(x0, i) : `
          <li class="st-icard rd-icard${js.issueIdx === i ? " on" : ""}${x.review && x.review.verdict ? ` is-${h(x.review.verdict)}` : ""}" data-icard="${i}">
            <button type="button" class="rd-ihead" data-issue="${i}"><span class="sev ${h(x.severity)}">${h(x.severity)}</span><strong>${h(x.title)}</strong></button>
            ${x.detail ? `<p class="st-idetail">${richText(js, x.detail)}</p>` : ""}
            ${x.recommendation ? `<p class="st-ifix">Suggested fix: ${richText(js, x.recommendation)}</p>` : ""}
            ${x0.user_edit ? `<details class="rd-orig"><summary>Edited by you · show the agent's version</summary>
              <p><span class="sev ${h(x0.severity)}">${h(x0.severity)}</span> <strong>${h(x0.title)}</strong></p>
              ${x0.detail ? `<p>${richText(js, x0.detail, true)}</p>` : ""}
              ${x0.recommendation ? `<p>Suggested fix: ${richText(js, x0.recommendation, true)}</p>` : ""}</details>` : ""}
            ${(x.evidence || []).length ? `<div class="rd-cites">${citeChips(js, x.evidence)}</div>` : ""}
            ${js.looking && js.looking.fid === x.id ? lookPanel(js.looking) : x0.look ? lookResult(js, x0) : ""}
            ${js.fixing === x.id ? textEditor(js, x) : js.rechecking && js.rechecking.fid === x.id ? recheckPanel(js.rechecking) : recheckBlock(js, x0)}
            ${js.saved && js.saved.fid === x.id ? `<p class="rd-saved" role="status">${h(js.saved.msg)}</p>` : ""}
            ${x.id && js.fixing !== x.id ? verdictButtons(x, textLines(js, x).length > 0) : ""}
          </li>`; }))}</ol>` : `<p class="st-none">No issues found.</p>`}
      </section>
      <section class="st-sec rd-askcta">
        <p class="st-hint">Have a question about this file?</p>
        <button class="btn sm" type="button" data-goask>Ask about it</button>
      </section>`;
    bindAside(js, box);
    $$("[data-issue]", box).forEach((b) => b.addEventListener("click", () => selectIssue(js, +b.dataset.issue)));
    $("[data-goask]", box)?.addEventListener("click", () => setReaderTab(js, "ask", true));
    // a finished file's issues can still be agreed with or dismissed: saved with its results
    const saveVerdict = async (fid, verdict, reason) => {
      try {
        const r = await api(`/jobs/${enc(js.data.job.id)}/findings/${enc(fid)}/verdict`, { method: "POST", body: { verdict, reason } });
        const x = (js.data.result.findings || []).find((y) => y.id === fid);
        if (x) x.review = r.review || null;
        return true;
      } catch (e) { toast(e.message); return false; }
    };
    $$("[data-verdict]", box).forEach((b) => b.addEventListener("click", async () => {
      const x = (js.data.result.findings || []).find((y) => y.id === b.dataset.fid) || {};
      const next = (x.review || {}).verdict === b.dataset.verdict ? "" : b.dataset.verdict;
      if (await saveVerdict(b.dataset.fid, next, next === "dismiss" ? (x.review || {}).reason || "" : "")) {
        const fixable = textLines(js, x).length > 0;
        js.editing = null; js.fixing = null;
        js.saved = { fid: b.dataset.fid, msg: next === "agree"
          ? `Marked as a real problem in the report and Excel file.${fixable ? " To fix the text itself, use Correct the text." : ""}`
          : next === "dismiss" ? "Marked as not a problem in the report and Excel file. You can add why, below."
          : "Your choice is cleared." };
        drawOverview(js);
        if (next === "dismiss") $(`#rdp-overview [data-reason="${CSS.escape(b.dataset.fid)}"]`)?.focus();
      }
    }));
    $$("[data-reason]", box).forEach((inp) => inp.addEventListener("change", () => saveVerdict(inp.dataset.reason, "dismiss", inp.value)));
    $$("[data-edit]", box).forEach((b) => b.addEventListener("click", () => {
      js.editing = b.dataset.edit; js.fixing = null; js.saved = null;
      drawOverview(js);
      $("#rdp-overview .rd-edit [name=title]")?.focus();
    }));
    const saveEdit = async (fid, body) => {
      try {
        const r = await api(`/jobs/${enc(js.data.job.id)}/findings/${enc(fid)}/edit`, { method: "POST", body });
        const x = (js.data.result.findings || []).find((y) => y.id === fid);
        if (x) { if (r.user_edit) x.user_edit = r.user_edit; else delete x.user_edit; }
        js.editing = null;
        js.saved = { fid, msg: r.user_edit ? "Saved. The report and Excel file now use your wording." : "Back to the agent's wording." };
        drawOverview(js);
      } catch (e) { toast(e.message); }
    };
    $$("form.rd-edit", box).forEach((f) => {
      f.addEventListener("submit", (e) => {
        e.preventDefault();
        const fd = new FormData(f);
        saveEdit(f.dataset.fid, { title: fd.get("title"), severity: fd.get("severity"), detail: fd.get("detail"), recommendation: fd.get("recommendation") });
      });
      $("[data-cancel]", f)?.addEventListener("click", () => { js.editing = null; drawOverview(js); });
      $("[data-revert]", f)?.addEventListener("click", () => saveEdit(f.dataset.fid, {}));
      f.addEventListener("keydown", (e) => { if (e.key === "Escape") { js.editing = null; drawOverview(js); } });
    });
    // Look at the page again: only the cited page goes to the eyes model, after the person sees what it sends
    const jobUrl = `/jobs/${enc(js.data.job.id)}/findings/`;
    $$("[data-look]", box).forEach((b) => b.addEventListener("click", async () => {
      const fid = b.dataset.look;
      js.looking = { fid, state: "plan" }; js.fixing = null; js.editing = null; js.saved = null;
      drawOverview(js);
      try { js.looking.plan = await api(`${jobUrl}${enc(fid)}/look`); }
      catch (e) { js.looking.plan = { can: false, reason: e.message }; }
      if (js.looking && js.looking.fid === fid) { drawOverview(js); $("#rdp-overview [data-look-go]")?.focus(); }
    }));
    $("[data-look-cancel]", box)?.addEventListener("click", () => { js.looking = null; drawOverview(js); });
    $("[data-look-go]", box)?.addEventListener("click", async () => {
      const fid = js.looking.fid;
      js.looking.state = "busy";
      drawOverview(js);
      try {
        const r = await api(`${jobUrl}${enc(fid)}/look`, { method: "POST" });
        const x = (js.data.result.findings || []).find((y) => y.id === fid);
        if (x) x.look = r.look;
        js.looking = null;
        const n = Object.keys(r.look.readings || {}).length;
        js.saved = { fid, msg: n ? `Eyes found ${n} passage${n > 1 ? "s" : ""} that read differently on the page. Use the text below if it's right.` : "Eyes looked at the page. Nothing was changed in your results." };
      } catch (e) { js.looking = null; toast(e.message); }
      drawOverview(js);
    });
    $$("[data-look-use]", box).forEach((b) => b.addEventListener("click", async () => {
      const x = (js.data.result.findings || []).find((y) => y.id === b.dataset.fid);
      const text = x && x.look && x.look.readings[b.dataset.lookUse];
      if (!text) return;
      try {
        const r = await api(`/jobs/${enc(js.data.job.id)}/evidence/${enc(b.dataset.lookUse)}/text`, { method: "POST", body: { text } });
        const line = textLine(js, b.dataset.lookUse);
        if (line && r.user_text) { line.read_text = line.read_text || line.text; line.text = r.user_text; line.corrected = true; }
        js.saved = { fid: b.dataset.fid, msg: "Saved. The report, the Excel file and answers about this file now use the text from the page. The Reviewer can re-check this issue with it." };
        drawOverview(js);
      } catch (e) { toast(e.message); }
    }));
    $$("[data-recheck]", box).forEach((b) => b.addEventListener("click", async () => {
      const fid = b.dataset.recheck;
      js.rechecking = { fid, state: "plan" }; js.looking = null; js.saved = null;
      drawOverview(js);
      try { js.rechecking.plan = await api(`${jobUrl}${enc(fid)}/recheck`); }
      catch (e) { js.rechecking.plan = { can: false, reason: e.message }; }
      if (js.rechecking && js.rechecking.fid === fid) { drawOverview(js); $("#rdp-overview [data-rc-go]")?.focus(); }
    }));
    $("[data-rc-cancel]", box)?.addEventListener("click", () => { js.rechecking = null; drawOverview(js); });
    $("[data-rc-go]", box)?.addEventListener("click", async () => {
      const fid = js.rechecking.fid;
      js.rechecking.state = "busy";
      drawOverview(js);
      try {
        const r = await api(`${jobUrl}${enc(fid)}/recheck`, { method: "POST" });
        const x = (js.data.result.findings || []).find((y) => y.id === fid);
        if (x) x.recheck = r.recheck;
      } catch (e) { toast(e.message); }
      js.rechecking = null;
      drawOverview(js);
    });
    $$("[data-rc-dismiss]", box).forEach((b) => b.addEventListener("click", async () => {
      const x = (js.data.result.findings || []).find((y) => y.id === b.dataset.rcDismiss);
      const why = `Re-checked after a correction: ${(x && x.recheck && x.recheck.note) || "resolved"}`.slice(0, 300);
      if (await saveVerdict(b.dataset.rcDismiss, "dismiss", why)) {
        js.saved = { fid: b.dataset.rcDismiss, msg: "Dismissed, with the Reviewer's reason. The report and Excel file show it." };
        drawOverview(js);
      }
    }));
    $$("[data-rc-use]", box).forEach((b) => b.addEventListener("click", () => {
      const x = (js.data.result.findings || []).find((y) => y.id === b.dataset.rcUse);
      if (!x || !x.recheck) return;
      const cur = shownIssue(x);
      saveEdit(x.id, { title: x.recheck.title || cur.title, severity: x.recheck.severity || cur.severity, detail: cur.detail || "", recommendation: cur.recommendation || "" });
    }));
    $$("[data-fix]", box).forEach((b) => b.addEventListener("click", () => {
      js.fixing = b.dataset.fix; js.editing = null; js.saved = null;
      drawOverview(js);
      $("#rdp-overview .rd-fix textarea")?.focus();
    }));
    $$("form.rd-fix", box).forEach((f) => {
      const close = () => { js.fixing = null; drawOverview(js); };
      f.addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          let changed = 0;
          for (const ta of $$("textarea[data-ev]", f)) {
            const line = textLine(js, ta.dataset.ev);
            if (!line || ta.value.trim() === (line.text || "").trim()) continue;
            const r = await api(`/jobs/${enc(js.data.job.id)}/evidence/${enc(ta.dataset.ev)}/text`, { method: "POST", body: { text: ta.value } });
            if (r.user_text) { line.read_text = line.read_text || line.text; line.text = r.user_text; line.corrected = true; }
            else if (line.corrected) { line.text = line.read_text; delete line.read_text; delete line.corrected; }
            changed++;
          }
          js.fixing = null;
          js.saved = { fid: f.dataset.fid, msg: changed ? "Saved. The report, the Excel file and answers about this file now use your text. The Reviewer can re-check this issue with it." : "Nothing changed." };
          drawOverview(js);
        } catch (err) { toast(err.message); }
      });
      $("[data-cancel]", f)?.addEventListener("click", close);
      $$("[data-restore]", f).forEach((b) => b.addEventListener("click", () => {
        const ta = $(`textarea[data-ev="${CSS.escape(b.dataset.restore)}"]`, f);
        const line = textLine(js, b.dataset.restore);
        if (ta && line) ta.value = line.read_text || line.text;
      }));
      f.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
    });
  }
  // the passages an issue points to, as Studio read them (and as you corrected them)
  function textLine(js, id) {
    for (const f of (js.data.result && js.data.result.files) || []) {
      const line = (f.evidence_lines || []).find((e) => e.id === id);
      if (line) return line;
    }
    return null;
  }
  function textLines(js, x) {
    return (x.evidence || []).map((id) => textLine(js, id)).filter((l) => l && l.kind === "text" && (l.text || l.read_text));
  }
  function textEditor(js, x) {
    return `
            <form class="rd-fix" data-fid="${h(x.id)}" aria-label="Correct the text">
              <p class="rd-help">Type the passage as it reads in the original. Studio keeps what it read, and your text goes into the report, the Excel file and answers about this file.</p>
              ${textLines(js, x).map((l) => `
              <label>${h(l.label || l.loc || "Passage")}
                <textarea name="text" rows="6" maxlength="4000" data-ev="${h(l.id)}">${h(l.text || "")}</textarea></label>
              ${l.corrected ? `<p class="rd-help">You corrected this. <button type="button" class="linkish" data-restore="${h(l.id)}">Show what Studio read</button></p>` : ""}`).join("")}
              <div class="rd-edit-actions">
                <button class="btn sm primary" type="submit">Save</button>
                <button class="btn sm ghost" type="button" data-cancel>Cancel</button>
              </div>

            </form>`;
  }
  const lookCost = (v) => (v == null ? "an unknown amount" : v < 0.01 ? "less than a cent" : `about $${v.toFixed(2)}`);
  // Targeted re-check: after a correction, the Reviewer decides again on this one issue only
  function recheckStale(js, x) {
    const rc = x.recheck;
    if (!rc) return true;
    return textLines(js, x).some((l) => ((rc.basis || {})[l.id] || "") !== (l.text || ""));
  }
  function recheckBlock(js, x) {
    const corrected = textLines(js, x).some((l) => l.corrected);
    const rc = x.recheck, stale = recheckStale(js, x);
    if (!rc && !corrected) return "";
    if (!rc || stale) return `<div class="rd-recheck"><p class="rd-help">${rc ? "The text changed since the Reviewer's last re-check." : "You corrected the text this issue is about."} The Reviewer can decide again on this one issue, without running the whole file.</p>
        <button class="btn sm" type="button" data-recheck="${h(x.id)}">Re-check this issue</button></div>`;
    const v = (x.review || {}).verdict;
    const words = { resolved: "this issue is resolved", still_holds: "this issue still holds", changed: "this issue has changed" }[rc.status];
    let act = "";
    if (rc.status === "resolved" && v !== "dismiss") act = `<button class="btn sm" type="button" data-rc-dismiss="${h(x.id)}">Dismiss it</button>`;
    if (rc.status === "changed" && (rc.title || rc.severity)) {
      const cur = shownIssue(x);
      if ((rc.title && rc.title !== cur.title) || (rc.severity && rc.severity !== cur.severity))
        act = `<p class="rd-help">Suggested: ${rc.severity ? `<span class="sev ${h(rc.severity)}">${h(rc.severity)}</span> ` : ""}${h(rc.title || cur.title)}</p>
          <button class="btn sm" type="button" data-rc-use="${h(x.id)}">Use the Reviewer's update</button>`;
    }
    return `<div class="rd-recheck is-${h(rc.status)}"><p><strong>Reviewer re-checked: ${h(words)}.</strong> ${h(rc.note || "")}</p>${act}
        <p class="rd-help">Only this issue was sent, to ${h(rc.model)}.</p></div>`;
  }
  function recheckPanel(rk) {
    const p = rk.plan;
    if (!p) return `<div class="rd-recheck" role="status"><p class="rd-help">Getting ready…</p></div>`;
    if (rk.state === "busy") return `<div class="rd-recheck" role="status"><p><span class="spin" aria-hidden="true"></span> Reviewer (${h(p.model)}) is re-checking this issue…</p></div>`;
    if (!p.can) return `<div class="rd-recheck"><p class="rd-help">${h(p.reason)}</p><div class="rd-edit-actions"><button class="btn sm ghost" type="button" data-rc-cancel>Close</button></div></div>`;
    return `<div class="rd-recheck"><p><strong>Re-check this issue?</strong></p>
        <p class="rd-help">Studio sends this issue and the ${p.passages === 1 ? "passage" : `${h(p.passages)} passages`} it cites, as text, to ${h(p.model)}. It costs ${lookCost(p.est_usd)}. The rest of the file is not run again.</p>
        <div class="rd-edit-actions"><button class="btn sm primary" type="button" data-rc-go>Re-check</button>
          <button class="btn sm ghost" type="button" data-rc-cancel>Cancel</button></div></div>`;
  }
  function lookPanel(lk) {
    const p = lk.plan;
    if (!p) return `<div class="rd-look" role="status"><p class="rd-help">Checking which page to look at…</p></div>`;
    if (lk.state === "busy") return `<div class="rd-look" role="status"><p><span class="spin" aria-hidden="true"></span> Eyes (${h(p.model)}) is looking at page ${h(p.page)}…</p></div>`;
    if (!p.can) return `<div class="rd-look"><p class="rd-help">${h(p.reason)}</p>
        <div class="rd-edit-actions">${/Settings/.test(p.reason) ? `<a class="btn sm" href="#/settings">Open Settings</a>` : ""}<button class="btn sm ghost" type="button" data-look-cancel>Close</button></div></div>`;
    return `<div class="rd-look">
        <p><strong>Look at page ${h(p.page)} again?</strong></p>
        <p class="rd-help">Studio sends a picture of page ${h(p.page)} only, with the ${p.passages === 1 ? "passage" : `${h(p.passages)} passages`} this issue cites, to your eyes model, ${h(p.model)}. It costs ${lookCost(p.est_usd)}. Nothing else is run again, and nothing changes until you choose to use what it reads.</p>
        <div class="rd-edit-actions"><button class="btn sm primary" type="button" data-look-go>Look at page ${h(p.page)}</button>
          <button class="btn sm ghost" type="button" data-look-cancel>Cancel</button></div></div>`;
  }
  function lookResult(js, x) {
    const lk = x.look, holds = { yes: "the issue holds", no: "the issue does not hold", unsure: "it could not tell whether the issue holds" }[lk.holds] || "";
    const rows = Object.entries(lk.readings || {}).map(([id, text]) => {
      const line = textLine(js, id), used = line && line.corrected && (line.text || "").trim() === text.trim();
      return `<div class="rd-reading"><p class="rd-help">${h((line && (line.label || line.loc)) || "Passage")}</p>
          <p class="rd-was"><span>Studio read</span>${h((line && (line.read_text || line.text)) || (lk.read || {})[id] || "")}</p>
          <p class="rd-now"><span>On the page</span>${h(text)}</p>
          ${used ? `<p class="rd-help">✓ In use</p>` : `<button class="btn sm" type="button" data-look-use="${h(id)}" data-fid="${h(x.id)}">Use this text</button>`}</div>`;
    }).join("");
    return `<details class="rd-look"${Object.keys(lk.readings || {}).length ? " open" : ""}>
        <summary>Eyes looked at page ${h(lk.page)}: ${h(holds)}</summary>
        ${lk.note ? `<p>${h(lk.note)}</p>` : ""}
        ${rows || `<p class="rd-help">The page reads the same as the text Studio has.</p>`}
        <p class="rd-help">Seen by ${h(lk.model)}. <button type="button" class="linkish" data-look="${h(x.id)}">Look again</button></p></details>`;
  }
  function issueEditor(x0, i) {
    const x = shownIssue(x0);
    const sev = ["critical", "major", "minor", "info"].map((v) => `<option value="${v}"${x.severity === v ? " selected" : ""}>${v}</option>`).join("");
    return `
          <li class="st-icard rd-icard on" data-icard="${i}">
            <form class="rd-edit" data-fid="${h(x.id)}" aria-label="Edit this issue">
              <p class="rd-help">You're editing Studio's note about this issue, not the file. Nothing is sent to the agent. Your wording goes into the report and the Excel file, and the agent's stays for reference.</p>
              <label>Title<input name="title" type="text" maxlength="200" required value="${h(x.title || "")}"></label>
              <label>How serious<select name="severity">${sev}</select></label>
              <label>What is wrong<textarea name="detail" rows="4" maxlength="2000">${h(x.detail || "")}</textarea></label>
              <label>Suggested fix<textarea name="recommendation" rows="3" maxlength="1000">${h(x.recommendation || "")}</textarea></label>
              <div class="rd-edit-actions">
                <button class="btn sm primary" type="submit">Save</button>
                <button class="btn sm ghost" type="button" data-cancel>Cancel</button>
                ${x0.user_edit ? `<button class="btn sm ghost" type="button" data-revert>Use the agent's version</button>` : ""}
              </div>
            </form>
          </li>`;
  }
  function verdictButtons(x, canFix) {
    const v = (x.review || {}).verdict;
    return `<div class="st-verdict" role="group" aria-label="Your verdict on this issue">
        <button type="button" data-verdict="agree" data-fid="${h(x.id)}" aria-pressed="${v === "agree"}" title="Yes, this is a real problem"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>${v === "agree" ? "Agreed" : "Agree"}</button>
        <button type="button" data-verdict="dismiss" data-fid="${h(x.id)}" aria-pressed="${v === "dismiss"}" title="Not a problem"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>${v === "dismiss" ? "Dismissed" : "Dismiss"}</button>
        <button type="button" data-edit="${h(x.id)}" title="Change the wording of this issue"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16v4zM14 6l4 4"/></svg>Edit issue</button>
        ${canFix && !x.look ? `<button type="button" data-look="${h(x.id)}" title="Send a picture of this page to your eyes model, to read it again"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>Look at the page</button>` : ""}
        ${canFix ? `<button type="button" data-fix="${h(x.id)}" title="Retype a passage Studio read wrongly"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h16M4 12h10M4 18h7M16 16l4 4M20 16l-4 4"/></svg>Correct the text</button>` : ""}
      </div>
      ${v === "dismiss" ? `<input class="st-reason" type="text" data-reason="${h(x.id)}" maxlength="300" placeholder="Why is it not an issue? (optional)" value="${h(x.review.reason || "")}" aria-label="Why you dismissed it">` : ""}`;
  }
  function setReaderTab(js, k, focus) {
    js.rtab = k;
    localStorage.setItem("m2lab.readerTab", k);
    $$("[data-rtab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.rtab === k)));
    RD_TABS.forEach(([t]) => { const p = $(`#rdp-${t}`); if (p) p.hidden = t !== k; });
    if (k === "ask") { drawAsk(js); if (focus) $("#rd-q")?.focus(); }
  }

  function askSuggestions(js) {
    const f = viewerFile(js) || {};
    const out = [];
    if (f.doc_type === "engineering_drawing") out.push("Which revision is this drawing, and what changed?", "Which material and tolerances are specified?");
    else if (f.doc_type === "receipt") out.push("What was bought, and how much tax was paid?");
    else out.push("Summarise this document in five points", "What are the main conclusions?", "Which methods and data does it use?");
    if ((js.issues || []).length) out.push("Explain the issues found, in plain words");
    return out.slice(0, 4);
  }
  function drawAsk(js) {
    const box = $("#rdp-ask");
    if (!box) return;
    const chat = docChats.get(js.id) || { turns: [] };
    docChats.set(js.id, chat);
    const f = viewerFile(js);
    const keep = $("#rd-q")?.value || "";
    box.innerHTML = `
      <div class="rd-log" id="rd-log" aria-live="polite">
        ${chat.turns.length ? chat.turns.map((t) => t.role === "user" ? `<div class="msg user">${h(t.text)}</div>`
          : `<div class="msg bot md rd-ans ans">${answerHtml(t, js)}</div>`).join("")
          : `<div class="rd-hello"><p><strong>Ask about ${h(niceName(f ? f.name : js.data.job.name))}</strong></p>
             <p class="st-hint">Answers use only this file and point to the page they came from.</p></div>`}
      </div>
      ${chat.turns.length ? "" : `<div class="rd-sugg">${askSuggestions(js).map((q) => `<button class="chip" type="button" data-q="${h(q)}">${h(q)}</button>`).join("")}</div>`}
      <form class="rd-form" id="rd-form">
        <label class="sr-only" for="rd-q">Your question</label>
        <textarea id="rd-q" rows="2" maxlength="2000" placeholder="Ask a question about this file">${h(keep)}</textarea>
        <button class="btn primary sm" type="submit" aria-label="Send">Ask</button>
      </form>
      ${chat.turns.length ? `<button class="linkish tiny" type="button" id="rd-clear">Clear the chat</button>` : ""}`;
    const log = $("#rd-log");
    log.scrollTop = log.scrollHeight;
    const q = $("#rd-q");
    $$("[data-q]", box).forEach((b) => b.addEventListener("click", () => sendAsk(js, b.dataset.q)));
    $("#rd-form").addEventListener("submit", (e) => { e.preventDefault(); sendAsk(js, q.value); });
    q.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendAsk(js, q.value); } });
    $("#rd-clear")?.addEventListener("click", () => { docChats.delete(js.id); drawAsk(js); $("#rd-q")?.focus(); });
  }
  async function sendAsk(js, text) {
    text = (text || "").trim();
    const chat = docChats.get(js.id) || { turns: [] };
    if (!text || chat.busy) return;
    docChats.set(js.id, chat);
    const history = chat.turns.filter((t) => !t.pending).slice(-6).map((t) => ({ role: t.role, content: t.text, via: t.via }));
    chat.turns.push({ role: "user", text }, { role: "bot", text: "", pending: true });
    chat.busy = true;
    if ($("#rd-q")) $("#rd-q").value = "";
    drawAsk(js);
    const bot = chat.turns[chat.turns.length - 1];
    try {
      const r = await api(`/jobs/${enc(js.id)}/ask`, { method: "POST", body: { question: text, history, file_id: viewerFile(js)?.file_id || "" } });
      Object.assign(bot, { text: r.answer || "", via: r.via, sources: r.sources || [], note: r.mode === "offline" ? "No model is connected, so these are the matching passages, not a written answer." : r.note || "", pending: false });
    } catch (e) {
      Object.assign(bot, { text: e.message, pending: false });
    }
    chat.busy = false;
    if (pageJs === js) { drawAsk(js); $("#rd-q")?.focus({ preventScroll: true }); }
  }
  function bindReader(js) {
    if (!$(".studio.reader")) return;
    js.vfi = js.vfi || 0;
    drawViewer(js);
    drawOverview(js);
    if (js.rtab === "ask") drawAsk(js);
    $$("[data-rfi]").forEach((b) => b.addEventListener("click", () => selectReaderFile(js, +b.dataset.rfi)));
    $$("[data-zoom]").forEach((b) => b.addEventListener("click", () => zoomBy(js, b.dataset.zoom === "fit" ? "fit" : +b.dataset.zoom)));
    $$("[data-rtab]").forEach((b) => b.addEventListener("click", () => setReaderTab(js, b.dataset.rtab, b.dataset.rtab === "ask")));
  }

  // ── forecasting: the agent's plan as an editable step list, and the result card ──
  function forecastPlanForms(plans) {
    if (!plans) return "";
    return Object.entries(plans).map(([fid, fp]) => {
      const p = fp.plan, numeric = fp.numeric || [];
      const cats = (fp.columns || []).filter((c) => !numeric.includes(c) && c !== p.date_column);
      const box = (k, c, on) => `<label class="chk"><input type="checkbox" data-fk="${k}" value="${h(c)}"${on ? " checked" : ""}> ${h(c)}</label>`;
      const scen = (p.scenarios || []).map((x) => `${x.name}: ${x.changes.join("; ")}`).join("\n");
      return `
        <fieldset class="stack fc-plan" data-fplan="${h(fid)}">
          <legend><strong>Forecast plan for ${h(fp.file)}</strong></legend>
          ${p.rationale ? `<p class="small muted">${h(p.rationale)}</p>` : ""}
          <ol class="fc-steps">${(fp.steps || []).map((st) => `<li><strong>${h(st.title)}</strong> <span class="worker">${h(st.worker)}</span><div class="small muted">${h(st.detail)}</div></li>`).join("")}</ol>
          <div class="tb-grid">
            <label class="field small">Forecast<select data-fk="target">${numeric.map((c) => `<option${c === p.target ? " selected" : ""}>${h(c)}</option>`).join("")}</select></label>
            <label class="field small">Periods ahead<input type="number" min="1" max="500" data-fk="horizon" value="${h(String(p.horizon))}"></label>
          </div>
          ${cats.length ? `<div class="field small">Split by (broadest first)<div class="row">${cats.map((c) => box("hierarchy", c, (p.hierarchy || []).includes(c))).join("")}</div></div>` : ""}
          ${numeric.length > 1 ? `<div class="field small">Drivers<div class="row">${numeric.filter((c) => c !== p.target).map((c) => box("drivers", c, (p.drivers || []).includes(c))).join("")}</div></div>` : ""}
          <label class="field small">What-if scenarios, one per line (name: change; change)
            <textarea rows="3" data-fk="scenarios" placeholder="Price up: price +10%">${h(scen)}</textarea></label>
        </fieldset>`;
    }).join("");
  }
  function readForecastPlans() {
    const out = {};
    $$("fieldset[data-fplan]").forEach((fs) => {
      const v = (k) => $(`[data-fk=${k}]`, fs);
      const checked = (k) => $$(`input[data-fk=${k}]`, fs).filter((i) => i.checked).map((i) => i.value);
      const scenarios = (v("scenarios")?.value || "").split("\n").map((l) => l.trim()).filter(Boolean).map((l) => {
        const [name, rest] = l.includes(":") ? [l.slice(0, l.indexOf(":")), l.slice(l.indexOf(":") + 1)] : [l, l];
        return { name: name.trim(), changes: rest.split(";").map((c) => c.trim()).filter(Boolean) };
      });
      out[fs.dataset.fplan] = { target: v("target")?.value, horizon: v("horizon")?.value, hierarchy: checked("hierarchy"),
        drivers: checked("drivers"), scenarios };
    });
    return out;
  }
  function forecastCard(job, result) {
    const fcs = (result && result.forecasts) || {};
    const base = `/api/studio/jobs/${enc(job.id)}/files/`;
    return Object.entries(fcs).map(([fid, fc]) => {
      const o = fc.outputs || {};
      const pct = (x) => (x === null || x === undefined ? "–" : `${x >= 0 ? "+" : ""}${x.toFixed(1)}%`);
      return `
      <section class="card stack fc-card" aria-label="Forecast for ${h(fc.target)}">
        <h3>Forecast: ${h(fc.target)} · ${h(fc.first_period)} to ${h(fc.last_period)}</h3>
        <div class="row">
          <span class="chip">Best: ${h(fc.best_label)}</span>
          <span class="chip" title="Below 1 beats the seasonal naive benchmark">MASE ${fc.mase.toFixed(2)}</span>
          ${fc.mape !== null && fc.mape !== undefined ? `<span class="chip">MAPE ${fc.mape.toFixed(1)}%</span>` : ""}
          ${fc.coverage_80 !== null && fc.coverage_80 !== undefined ? `<span class="chip" title="Share of past actuals inside the 80% range">80% range hit ${fc.coverage_80.toFixed(0)}%</span>` : ""}
        </div>
        ${fc.chart && window.M2Chart ? `<div class="fcx" data-fcx="${h(fid)}"><p class="small muted">Drawing the chart…</p></div>`
          : o.chart ? `<img class="fc-chart" alt="History and forecast of ${h(fc.target)} with ranges" src="${base}${o.chart.split("/").map(enc).join("/")}">` : ""}
        <p>${h(fc.summary.replace(/\s*\[FC\d+\]/g, ""))}</p>
        ${(fc.scenarios || []).length ? `<table class="fc-table"><thead><tr><th>What-if</th><th>Total</th><th>vs baseline</th></tr></thead><tbody>
          <tr><td>Baseline</td><td>${Math.round(fc.forecast_total).toLocaleString()}</td><td>–</td></tr>
          ${fc.scenarios.map((sc) => sc.error ? `<tr><td>${h(sc.name)}</td><td colspan="2" class="muted">${h(sc.error)}</td></tr>`
            : `<tr><td>${h(sc.name)}</td><td>${Math.round(sc.total).toLocaleString()}</td><td>${pct(sc.difference_pct)}</td></tr>`).join("")}
        </tbody></table>` : ""}
        <div class="row">
          ${o.html ? `<a class="btn sm primary" target="_blank" rel="noopener" href="${base}${o.html.split("/").map(enc).join("/")}">Open full report</a>` : ""}
          ${o.excel ? `<a class="btn sm" href="${base}${o.excel.split("/").map(enc).join("/")}?download=1">Excel</a>` : ""}
          ${o.models_chart ? `<a class="btn sm ghost" target="_blank" rel="noopener" href="${base}${o.models_chart.split("/").map(enc).join("/")}">Model comparison</a>` : ""}
        </div>
      </section>`;
    }).join("");
  }
  /* ── the viewer (stage) ──────────────────────────────────────────────── */
  function viewerFile(js) {
    const rv = js.data.job.review || {};
    const ids = (rv.files || []).map((f) => f.file_id);
    const files = (js.data.result && js.data.result.files) || [];
    const id = ids[js.vfi || 0];
    return files.find((x) => x.file_id === id) || files[js.vfi || 0] || null;
  }
  function viewerTabs(f) {
    const tabs = [];
    if ((f.previews || []).length) tabs.push(["pages", "Pages"]);
    if (f.viewable) tabs.push(["original", "Original"]);
    // spreadsheets open on their table, documents on their text
    if ((f.tables || []).length && /spreadsheet|csv|bill_of_materials|data_file/.test(`${f.kind} ${f.doc_type}`)) tabs.push(["table", "Table"]);
    if ((f.evidence_lines || []).length) tabs.push(["text", "Text"]);
    if ((f.tables || []).length && !tabs.find(([k]) => k === "table")) tabs.push(["table", "Table"]);
    if (!f.viewable) tabs.push(["original", "Original"]);
    return tabs;
  }
  const pageUrl = (js, p) => `/api/studio/jobs/${enc(js.id)}/files/${p.split("/").map(enc).join("/")}`;

  function drawViewer(js) {
    const box = $("#viewer");
    if (!box) return;
    const f = viewerFile(js);
    const strip = $("#st-strip");
    const views = $("#st-views");
    const fa = $("#st-fa");
    if (!f) {
      box.innerHTML = `<div class="st-empty"><p>The file preview is not available for this job. Its values are on the right.</p></div>`;
      if (strip) strip.innerHTML = "";
      return;
    }
    const tabs = viewerTabs(f);
    if (!js.vtab || !tabs.find(([k]) => k === js.vtab)) js.vtab = tabs[0][0];
    const src = `/api/studio/jobs/${enc(js.id)}/source/${enc(f.file_id)}`;
    views.innerHTML = tabs.map(([k, l]) => `<button role="tab" type="button" data-vtab="${k}" aria-selected="${k === js.vtab}" aria-pressed="${k === js.vtab}">${l}</button>`).join("");
    fa.innerHTML = `${f.viewable ? `<a class="st-ic" href="${src}" target="_blank" rel="noopener" aria-label="Open the original in a new tab" title="Open in new tab"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 4h6v6M20 4l-9 9M18 14v5H5V6h5"/></svg></a>` : ""}
      <a class="st-ic" href="${src}?download=1" aria-label="Download the original" title="Download"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11M7 10l5 5 5-5M5 20h14"/></svg></a>`;
    $$("[data-vtab]", views).forEach((b) => b.addEventListener("click", () => { js.vtab = b.dataset.vtab; drawViewer(js); }));
    if ($("#st-zoom")) $("#st-zoom").hidden = js.vtab !== "pages";
    if ($("#st-tools")) $("#st-tools").hidden = js.vtab !== "pages";
    $(".studio")?.classList.toggle("no-strip", js.vtab !== "pages" || !(f.previews || []).length);
    const pages = f.previews || [];
    js.page = Math.min(Math.max(1, js.page || 1), Math.max(1, pages.length));
    // the strip: one thumbnail per page, with a dot for pages that hold values or issues
    if (strip) {
      const onPage = {};
      Object.values(f.boxes || {}).forEach((b) => { onPage[b.page] = (onPage[b.page] || 0) + 1; });
      strip.hidden = js.vtab !== "pages" || pages.length < 1;
      strip.innerHTML = pages.map((p, i) => `
        <button type="button" class="st-thumb" data-page="${i + 1}" aria-current="${i + 1 === js.page}" aria-label="Page ${i + 1}${onPage[i + 1] ? `, ${onPage[i + 1]} values marked` : ""}">
          <img src="${pageUrl(js, p)}" alt="" loading="lazy">
          <span class="st-pn">${i + 1}${onPage[i + 1] ? '<i aria-hidden="true"></i>' : ""}</span>
        </button>`).join("");
      $$("[data-page]", strip).forEach((b) => b.addEventListener("click", () => goPage(js, +b.dataset.page)));
    }
    if (js.closePop) { js.closePop(true); }
    if (js.vtab === "pages") {
      box.innerHTML = `
        <div class="st-canvas" id="st-canvas" tabindex="0" aria-label="Page ${js.page} of ${pages.length}. Use arrow keys for pages, plus and minus to zoom.">
          <div class="st-page" id="st-page">
            <img src="${pageUrl(js, pages[js.page - 1])}" alt="Page ${js.page} of ${h(f.name)}" draggable="false">
            <div class="st-boxes" id="st-boxes"></div>
            <div class="st-marks" id="st-marks"></div>
          </div>
        </div>
        <div class="st-pager" aria-live="polite">
          <button class="st-ic" type="button" data-step="-1" aria-label="Previous page"${js.page <= 1 ? " disabled" : ""}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg></button>
          <span>Page ${js.page} of ${pages.length}${f.page_count > pages.length ? ` (first ${pages.length} of ${f.page_count} shown)` : ""}</span>
          <button class="st-ic" type="button" data-step="1" aria-label="Next page"${js.page >= pages.length ? " disabled" : ""}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg></button>
        </div>
        <p class="st-status" id="viewer-status" aria-live="polite"></p>`;
      $$("[data-step]", box).forEach((b) => b.addEventListener("click", () => goPage(js, js.page + +b.dataset.step)));
      const img = $("#st-page img");
      img.addEventListener("load", () => { applyZoom(js); drawBoxes(js, f); drawMarks(js); }, { once: true });
      if (img.complete) { applyZoom(js); drawBoxes(js, f); drawMarks(js); }
      bindPan(js);
      bindMarkTools(js);
    } else {
      box.innerHTML = `<div class="st-doc viewer-body" role="tabpanel">${viewerBody(js, f, src)}</div><p class="st-status" id="viewer-status" aria-live="polite"></p>`;
      applyHighlight(js, f);
    }
  }

  function viewerBody(js, f, src) {
    switch (js.vtab) {
      case "original":
        if (f.viewable && f.kind === "pdf") return `<iframe class="doc-frame" src="${src}#view=FitH" title="${h(f.name)}"></iframe>
          <p class="tiny muted">Blank? Some browsers can't show PDFs inside a page: use the open-in-new-tab button${(f.previews || []).length ? " or Pages" : ""}.</p>`;
        if (f.viewable) return `<img class="preview" alt="${h(f.name)}" src="${src}">`;
        if (f.kind === "text") return `<iframe class="doc-frame" sandbox src="${src}?as=text" title="${h(f.name)} as plain text"></iframe>`;
        return `<div class="empty small"><p><strong>${h(f.name)}</strong> (${h(f.kind)}, ${h(bytes(f.size || 0))}) can't be shown safely inside the browser.</p>
          <p class="muted">Use ${(f.evidence_lines || []).length ? "Text" : ""}${(f.evidence_lines || []).length && (f.tables || []).length ? " or " : ""}${(f.tables || []).length ? "Table" : ""}${!(f.evidence_lines || []).length && !(f.tables || []).length ? "the download button" : ""} to check what's inside.</p></div>`;
      case "table":
        return f.tables.map((t) => `<p class="small muted">${h(t.name || t.sheet || "Table")} · ${h(t.row_count ?? t.rows.length)} rows${t.rows.length < (t.row_count || 0) ? ` (first ${t.rows.length} shown)` : ""}</p>${table(t.rows.map((r) => (Array.isArray(r) ? Object.fromEntries(r.map((v, i) => [t.columns?.[i] ?? `c${i + 1}`, v])) : r)), t.columns || Object.keys(t.rows[0] || {}))}`).join("");
      default: {
        const lines = f.evidence_lines || [];
        const text = lines.filter((e) => e.kind === "text");
        const other = lines.filter((e) => e.kind !== "text");
        return `${text.length ? `<div class="doc-text">${text.map((e) => `<div class="doc-chunk" data-evl="${h(e.id)}"><span class="tiny muted">${h(e.loc)}</span><pre>${h(e.text)}</pre></div>`).join("")}</div>` : ""}
          ${other.length ? `<details${text.length ? "" : " open"} class="ev-list"><summary class="small">Everything that was picked out (${other.length})</summary><ul class="plain">${other.map((e) => `<li data-evl="${h(e.id)}"><span class="chip">${h(evInfo(js, e.id).label)}</span> ${h(e.text)} <span class="tiny muted">${h(e.loc)}</span></li>`).join("")}</ul></details>` : ""}`;
      }
    }
  }

  // boxes on the page: every located value faintly, the selected one in gold with its label
  function drawBoxes(js, f) {
    const layer = $("#st-boxes");
    if (!layer) return;
    const boxes = f.boxes || {};
    const labelOf = {};
    Object.entries(f.title_block || {}).forEach(([k, v]) => { if (v.evidence) labelOf[v.evidence] = k.replace(/_/g, " "); });
    const issueEv = new Set(fileFindings(js, f.file_id).flatMap((x) => x.evidence || []));
    layer.innerHTML = Object.entries(boxes).filter(([, b]) => b.page === js.page).map(([id, b]) => {
      const pad = 0.004;
      const cls = ["st-box", id === js.sel ? "on" : "", issueEv.has(id) ? "issue" : ""].join(" ");
      return `<button type="button" class="${cls}" data-box="${h(id)}" title="${h(labelOf[id] || evInfo(js, id).label)}" aria-label="${h(labelOf[id] || evInfo(js, id).label)} on the page"
        data-x="${b.x - pad}" data-y="${b.y - pad}" data-w="${b.w + 2 * pad}" data-h="${b.h + 2 * pad}">${id === js.sel ? `<span>${h(labelOf[id] || evInfo(js, id).label)}</span>` : ""}</button>`;
    }).join("");
    // positions are set through the CSSOM (the CSP blocks inline style attributes)
    $$(".st-box", layer).forEach((el) => {
      el.style.left = `${el.dataset.x * 100}%`; el.style.top = `${el.dataset.y * 100}%`;
      el.style.width = `${el.dataset.w * 100}%`; el.style.height = `${el.dataset.h * 100}%`;
      el.addEventListener("click", () => selectEvidence(js, el.dataset.box, { fromPage: true }));
    });
    const on = $(".st-box.on", layer);
    if (on && js.scrollToSel) { js.scrollToSel = false; centreOn(on); }
  }
  function centreOn(el) {
    const c = $("#st-canvas");
    if (!c) return;
    const r = el.getBoundingClientRect(), cr = c.getBoundingClientRect();
    c.scrollTo({ left: c.scrollLeft + (r.left + r.width / 2) - (cr.left + cr.width / 2), top: c.scrollTop + (r.top + r.height / 2) - (cr.top + cr.height / 2), behavior: "smooth" });
    el.classList.remove("pulse"); void el.offsetWidth; el.classList.add("pulse");
  }

  function applyZoom(js) {
    const page = $("#st-page"), c = $("#st-canvas");
    if (!page || !c) return;
    const img = $("img", page);
    const fit = Math.max(120, c.clientWidth - 48);
    const fitH = img.naturalWidth ? (c.clientHeight - 48) * img.naturalWidth / img.naturalHeight : fit;
    const base = window.innerWidth <= 760 ? fit : Math.min(fit, Math.max(fitH, 120));
    const z = js.zoom || 1;
    page.style.width = `${Math.round(base * z)}px`;
    const zv = $("#st-zval");
    if (zv) zv.textContent = z === 1 ? "Fit" : `${Math.round(z * 100)}%`;
    c.classList.toggle("can-pan", z > 1 && (js.tool || "select") === "select");
    c.dataset.tool = js.tool || "select";
  }
  function zoomBy(js, dir) {
    const z = js.zoom || 1;
    if (dir === "fit") js.zoom = 1;
    else {
      const i = ZOOMS.findIndex((v) => v >= z - 1e-6);
      js.zoom = ZOOMS[Math.min(ZOOMS.length - 1, Math.max(0, i + dir))];
    }
    applyZoom(js);
    if (js.sel) { const on = $(".st-box.on"); if (on) centreOn(on); }
  }
  function bindPan(js) {
    const c = $("#st-canvas");
    if (!c) return;
    let drag = null;
    c.addEventListener("pointerdown", (e) => {
      if ((js.zoom || 1) <= 1 || (js.tool || "select") !== "select" || e.target.closest(".st-box, .st-mark, .st-pop") || e.button !== 0) return;
      drag = { x: e.clientX, y: e.clientY, l: c.scrollLeft, t: c.scrollTop };
      c.setPointerCapture(e.pointerId); c.classList.add("panning");
    });
    c.addEventListener("pointermove", (e) => { if (drag) { c.scrollLeft = drag.l - (e.clientX - drag.x); c.scrollTop = drag.t - (e.clientY - drag.y); } });
    const end = () => { drag = null; c.classList.remove("panning"); };
    c.addEventListener("pointerup", end); c.addEventListener("pointercancel", end);
    c.addEventListener("wheel", (e) => { if (!e.ctrlKey && !e.metaKey) return; e.preventDefault(); zoomBy(js, e.deltaY < 0 ? 1 : -1); }, { passive: false });
  }
  function goPage(js, p) {
    const f = viewerFile(js);
    const n = (f && f.previews || []).length;
    if (!n || p < 1 || p > n || p === js.page) return;
    js.page = p;
    drawViewer(js);
    announce(`Page ${p} of ${n}`);
  }

  /* ── selecting a value or an issue ───────────────────────────────────── */
  function selectEvidence(js, id, opts = {}) {
    const f = viewerFile(js);
    if (!f || !id) return false;
    const box = (f.boxes || {})[id];
    js.sel = id;
    $$(".st-field").forEach((el) => el.classList.toggle("on", el.dataset.evid === id && el.dataset.fid === f.file_id));
    $$(".st-icard").forEach((el) => el.classList.toggle("on", ($(".st-issue", el)?.dataset.evs || "").split(" ").includes(id)));
    if (box && (f.previews || []).length) {
      js.hl = null;
      const redraw = js.vtab !== "pages" || js.page !== box.page;
      js.vtab = "pages"; js.page = box.page; js.scrollToSel = true;
      // values are small on a whole page: zoom in to the selection unless the person chose a zoom
      if ((js.zoom || 1) === 1 && !opts.fromPage) { js.zoom = 2; if (!redraw) applyZoom(js); }
      if (redraw) drawViewer(js); else drawBoxes(js, f);
      const st = $("#viewer-status");
      const tbName = Object.entries(f.title_block || {}).find(([, v]) => v.evidence === id);
      const lab = evInfo(js, id).label;
      if (st) st.textContent = `${tbName ? `${tbName[0].replace(/_/g, " ")} · ` : ""}${/page/i.test(lab) ? lab : `${lab} · page ${box.page}`}`;
      if (opts.fromPage) {
        const fld = $(`.st-field.on`);
        if (fld) fld.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
      return true;
    }
    // no place on the page: fall back to highlighting it in the text
    const tb = Object.entries(f.title_block || {}).find(([, v]) => v.evidence === id);
    return showInViewer(js, f.file_id, { ev: id, value: tb ? tb[1].value : "", loc: (f.evidence || {})[id], label: tb ? tb[0].replace(/_/g, " ") : id });
  }
  /* Go to where a piece of evidence sits: its box, else its page, else its line in the text. */
  function jumpTo(js, id) {
    const i = evInfo(js, id);
    if (!i.f) return false;
    const files = (js.data.result && js.data.result.files) || [];
    const ids = ((js.data.job.review || {}).files || files).map((x) => x.file_id);
    const idx = ids.indexOf(i.f.file_id);
    if (idx >= 0 && idx !== (js.vfi || 0)) { if (js.data.job.review) selectReviewFile(js, idx); else selectReaderFile(js, idx); }
    const f = viewerFile(js);
    if (!f) return false;
    if (window.innerWidth <= 760) $("#viewer")?.scrollIntoView({ block: "start", behavior: "smooth" });
    if ((f.boxes || {})[id] && (f.previews || []).length) return selectEvidence(js, id);
    if (i.page && i.page <= (f.previews || []).length) {
      js.sel = id; js.hl = null; js.vtab = "pages"; js.page = i.page;
      drawViewer(js);
      const st = $("#viewer-status");
      if (st) st.textContent = `${i.label}${i.text ? `: “${i.text.replace(/\s+/g, " ").slice(0, 140)}${i.text.length > 140 ? "…" : ""}”` : ""}`;
      return true;
    }
    return showInViewer(js, f.file_id, { ev: id, loc: i.loc, label: i.label });
  }

  /* Highlight a value (or one evidence line) in the shown text, without innerHTML. */
  function markText(root, needle) {
    const n = needle.trim().toLowerCase();
    if (n.length < 2) return [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) if (!walker.currentNode.parentElement.closest("summary")) nodes.push(walker.currentNode);
    const marks = [];
    nodes.forEach((node) => {
      let cur = node;
      let i = cur.data.toLowerCase().indexOf(n);
      while (i >= 0 && marks.length < 50) {
        const hit = cur.splitText(i);
        cur = hit.splitText(n.length);
        const m = document.createElement("mark");
        hit.parentNode.replaceChild(m, hit);
        m.appendChild(hit);
        marks.push(m);
        i = cur.data.toLowerCase().indexOf(n);
      }
    });
    return marks;
  }
  function applyHighlight(js, f) {
    const status = $("#viewer-status");
    const body = $("#viewer .viewer-body");
    if (!js.hl || !body || !status || js.hl.fid !== f.file_id) { if (status) status.textContent = ""; return; }
    const { value, ev, label, loc } = js.hl;
    let first = null;
    if (ev) {
      const row = $(`[data-evl="${CSS.escape(ev)}"]`, body);
      if (row) { row.classList.add("hl"); row.closest("details")?.setAttribute("open", ""); first = row; }
    }
    const marks = value && js.vtab !== "original" ? markText(body, value) : [];
    first = marks[0] || first;
    if (first) first.scrollIntoView({ block: "center", behavior: "smooth" });
    const where = loc ? ` Read from ${loc}.` : "";
    status.textContent = marks.length ? `${label}: “${value}” is highlighted (${marks.length} place${marks.length > 1 ? "s" : ""}).${where}`
      : first ? `${label} is highlighted.${where}` : `${label}${value ? `: “${value}”` : ""}.${where || " Its exact place in the file is not known."}`;
  }
  function showInViewer(js, fid, hl) {
    const rv = js.data.job.review || {};
    const idx = (rv.files || []).findIndex((x) => x.file_id === fid);
    if (idx >= 0 && idx !== (js.vfi || 0)) selectReviewFile(js, idx);
    const f = viewerFile(js);
    if (!f) return false;
    if (hl.ev && (f.boxes || {})[hl.ev] && js.vtab !== "text") return selectEvidence(js, hl.ev);
    js.hl = { fid, ...hl };
    const tabs = viewerTabs(f).map(([k]) => k);
    js.vtab = tabs.includes("text") ? "text" : tabs.includes("table") ? "table" : js.vtab;
    drawViewer(js);
    return true;
  }
  function selectReviewFile(js, idx) {
    js.vfi = idx;
    js.hl = null; js.sel = null; js.vtab = null; js.page = 1; js.zoom = 1;
    $$("[data-vfi]").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.vfi === idx)));
    $$("fieldset[data-file]").forEach((fs, i) => { fs.hidden = i !== idx; });
    drawViewer(js);
    drawIssues(js);
    updateProgress(js);
  }

  /* ── markup: the reviewer's own notes and boxes on the page ──────────── */
  function setTool(js, t) {
    if (!$("#st-tools")) return;
    js.tool = t;
    $$("[data-tool]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.tool === t)));
    const c = $("#st-canvas");
    if (c) { c.dataset.tool = t; c.classList.toggle("can-pan", t === "select" && (js.zoom || 1) > 1); }
    if (t !== "select") announce(t === "pin" ? "Note tool: click the page to add a note." : "Box tool: drag on the page to draw a box.");
  }
  function pageFrac(e) {
    const r = $("#st-page").getBoundingClientRect();
    return { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) };
  }
  function newMark(js, props) {
    const f = viewerFile(js);
    js.marks = js.marks || [];
    js.markSeq = (js.markSeq || 0) + 1;
    const cur = (js.issues || [])[js.issueIdx];
    const m = { n: js.markSeq, file_id: f.file_id, page: js.page, text: "", finding_id: cur && cur.id ? cur.id : "", ...props };
    js.marks.push(m);
    return m;
  }
  function bindMarkTools(js) {
    const page = $("#st-page");
    if (!page) return;
    let draft = null;
    page.addEventListener("pointerdown", (e) => {
      const tool = js.tool || "select";
      if (tool === "select" || e.button !== 0 || e.target.closest(".st-mark, .st-pop")) return;
      e.preventDefault(); e.stopPropagation();
      closePop(js);
      const p = pageFrac(e);
      if (tool === "pin") {
        const m = newMark(js, { kind: "pin", x: p.x, y: p.y });
        drawMarks(js); openPop(js, m, true);
        return;
      }
      draft = { x0: p.x, y0: p.y, el: document.createElement("div") };
      draft.el.className = "st-mark box drawing";
      $("#st-marks").appendChild(draft.el);
      page.setPointerCapture(e.pointerId);
    });
    page.addEventListener("pointermove", (e) => {
      if (!draft) return;
      const p = pageFrac(e);
      Object.assign(draft, { x: Math.min(p.x, draft.x0), y: Math.min(p.y, draft.y0), w: Math.abs(p.x - draft.x0), h: Math.abs(p.y - draft.y0) });
      placeEl(draft.el, draft);
    });
    const end = () => {
      if (!draft) return;
      const d = draft; draft = null;
      d.el.remove();
      if (!(d.w > 0.008 && d.h > 0.006)) return;
      const m = newMark(js, { kind: "box", x: d.x, y: d.y, w: d.w, h: d.h });
      drawMarks(js); openPop(js, m, true);
    };
    page.addEventListener("pointerup", end);
    page.addEventListener("pointercancel", () => { if (draft) { draft.el.remove(); draft = null; } });
  }
  function placeEl(el, m) {
    el.style.left = `${m.x * 100}%`; el.style.top = `${m.y * 100}%`;
    if (m.w != null) { el.style.width = `${m.w * 100}%`; el.style.height = `${m.h * 100}%`; }
  }
  function drawMarks(js) {
    const layer = $("#st-marks");
    const f = viewerFile(js);
    if (!layer || !f) return;
    const mine = (js.marks || []).filter((m) => m.file_id === f.file_id && m.page === js.page);
    layer.innerHTML = mine.map((m) => `<button type="button" class="st-mark ${m.kind}${js.openMark === m.n ? " on" : ""}" data-mark="${m.n}"
      aria-label="Your ${m.kind === "pin" ? "note" : "box"} ${m.n}${m.text ? `: ${h(m.text)}` : ""}" title="${h(m.text || "Note " + m.n)}"><b>${m.n}</b></button>`).join("");
    $$(".st-mark", layer).forEach((el) => {
      const m = js.marks.find((x) => x.n === +el.dataset.mark);
      placeEl(el, m);
      el.addEventListener("pointerdown", (e) => e.stopPropagation());
      el.addEventListener("click", (e) => { e.stopPropagation(); openPop(js, m, false); });
    });
  }
  function openPop(js, m, isNew) {
    closePop(js, true);
    const page = $("#st-page");
    if (!page) return;
    js.openMark = m.n;
    const issues = (js.issues || []).filter((x) => x.id);
    const pop = document.createElement("div");
    pop.className = "st-pop";
    pop.setAttribute("role", "dialog");
    pop.setAttribute("aria-label", `Note ${m.n}`);
    pop.innerHTML = `
      <div class="st-pop-h"><span class="st-mark-dot">${m.n}</span>${m.kind === "pin" ? "Note" : "Box"} on page ${m.page}</div>
      <textarea rows="3" maxlength="300" placeholder="What should change here?" aria-label="Note text">${h(m.text)}</textarea>
      ${issues.length ? `<label class="st-pop-about">About
        <select aria-label="Which issue this note is about"><option value="">No issue, a general note</option>${issues.map((x) => `<option value="${h(x.id)}"${x.id === m.finding_id ? " selected" : ""}>${h(x.title.length > 60 ? x.title.slice(0, 57) + "…" : x.title)}</option>`).join("")}</select></label>` : ""}
      <div class="st-pop-row"><button type="button" class="btn sm ghost danger" data-pop="del">Delete</button><span class="spacer"></span><button type="button" class="btn sm primary" data-pop="ok">Done</button></div>`;
    placeEl(pop, { x: m.x, y: m.y + (m.h || 0) });
    pop.classList.toggle("left", m.x > 0.6);
    pop.classList.toggle("up", m.y + (m.h || 0) > 0.7);
    pop.addEventListener("pointerdown", (e) => e.stopPropagation());
    page.appendChild(pop);
    const ta = $("textarea", pop);
    const save = () => {
      m.text = ta.value.trim();
      const sel = $("select", pop);
      if (sel) m.finding_id = sel.value;
    };
    js.closePop = (silent) => { save(); pop.remove(); js.openMark = null; js.closePop = null; if (!silent) { drawMarks(js); drawMarkList(js); drawIssues(js); } };
    $('[data-pop="ok"]', pop).addEventListener("click", () => { closePop(js); setTool(js, "select"); });
    $('[data-pop="del"]', pop).addEventListener("click", () => {
      js.marks = js.marks.filter((x) => x !== m);
      pop.remove(); js.openMark = null; js.closePop = null;
      drawMarks(js); drawMarkList(js); drawIssues(js);
      toast(`${m.kind === "pin" ? "Note" : "Box"} ${m.n} deleted.`);
    });
    ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); closePop(js); } if (e.key === "Escape") { e.stopPropagation(); closePop(js); } });
    drawMarks(js);
    ta.focus({ preventScroll: true });
    if (!isNew) centreOn(pop);
  }
  function closePop(js, silent) { if (js && js.closePop) js.closePop(silent); }
  function drawMarkList(js) {
    const list = $("#st-marklist");
    if (!list) return;
    const marks = js.marks || [];
    const names = Object.fromEntries(((js.data.result && js.data.result.files) || []).map((f) => [f.file_id, f.name]));
    const many = ((js.data.job.review || {}).files || []).length > 1;
    $("#st-mcount").textContent = marks.length ? String(marks.length) : "";
    list.innerHTML = marks.length ? marks.map((m) => `<li><button type="button" class="st-mrow" data-goto="${m.n}">
        <span class="st-mark-dot">${m.n}</span><span class="st-mtext">${m.text ? h(m.text) : '<em>No text yet</em>'}</span>
        <span class="st-mwhere">${many ? `${h(names[m.file_id] || "")} · ` : ""}page ${m.page}</span></button></li>`).join("")
      : `<li class="st-none">Use <strong>Note</strong> or <strong>Box</strong> above the page to mark what should change. Notes go into the report.</li>`;
    $$("[data-goto]", list).forEach((b) => b.addEventListener("click", () => {
      const m = marks.find((x) => x.n === +b.dataset.goto);
      const idx = ((js.data.job.review || {}).files || []).findIndex((x) => x.file_id === m.file_id);
      if (idx >= 0 && idx !== (js.vfi || 0)) selectReviewFile(js, idx);
      js.vtab = "pages";
      if (js.page !== m.page || !$("#st-page")) { js.page = m.page; drawViewer(js); }
      setTimeout(() => openPop(js, m, false), 60);
    }));
  }

  function drawIssues(js) {
    const list = $("#st-issues");
    if (!list) return;
    const f = viewerFile(js);
    const rv = js.data.job.review || {};
    const items = f ? fileFindings(js, f.file_id) : [];
    js.issues = items;
    $("#st-icount").textContent = items.length ? String(mainCount(items)) : "";
    js.verdicts = js.verdicts || {};
    list.innerHTML = items.length ? issueCards(js, items, items.map((x, i) => {
      const v = js.verdicts[x.id] || {};
      const nMarks = (js.marks || []).filter((m) => m.finding_id === x.id).length;
      return `
      <li class="st-icard${v.verdict ? ` is-${v.verdict}` : ""}${js.issueIdx === i ? " on" : ""}" data-icard="${i}">
        <button type="button" class="st-issue" data-issue="${i}" data-evs="${h((x.evidence || []).join(" "))}">
          <span class="sev ${h(x.severity)}">${h(x.severity)}</span>
          <strong>${h(x.title)}</strong>
          ${x.detail ? `<span class="st-idetail">${richText(js, x.detail, true)}</span>` : ""}
          ${x.recommendation ? `<span class="st-ifix">Suggested fix: ${richText(js, x.recommendation, true)}</span>` : ""}
          ${nMarks ? `<span class="st-inotes">${nMarks} note${nMarks > 1 ? "s" : ""} on the page</span>` : ""}
        </button>
        ${x.id ? `<div class="st-verdict" role="group" aria-label="Your verdict on this issue">
          <button type="button" data-verdict="agree" data-fid="${h(x.id)}" aria-pressed="${v.verdict === "agree"}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>Agree</button>
          <button type="button" data-verdict="dismiss" data-fid="${h(x.id)}" aria-pressed="${v.verdict === "dismiss"}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>Dismiss</button>
        </div>
        ${v.verdict === "dismiss" ? `<input class="st-reason" type="text" data-reason="${h(x.id)}" maxlength="300" placeholder="Why is it not an issue? (optional)" value="${h(v.reason || "")}" aria-label="Why you dismissed it">` : ""}` : ""}
      </li>`; }))
      : `<li class="st-none">${(rv.reasons || []).length ? h(rv.reasons.join(" · ")) : "No issues found. Check the values and approve."}</li>`;
    bindAside(js, list);
    $$("[data-issue]", list).forEach((b) => b.addEventListener("click", () => selectIssue(js, +b.dataset.issue)));
    $$("[data-verdict]", list).forEach((b) => b.addEventListener("click", () => {
      const cur = js.verdicts[b.dataset.fid] || {};
      js.verdicts[b.dataset.fid] = cur.verdict === b.dataset.verdict ? {} : { ...cur, verdict: b.dataset.verdict };
      drawIssues(js);
      updateProgress(js);
      if (js.verdicts[b.dataset.fid].verdict === "dismiss") $(`[data-reason="${CSS.escape(b.dataset.fid)}"]`)?.focus();
    }));
    $$("[data-reason]", list).forEach((inp) => inp.addEventListener("input", () => {
      js.verdicts[inp.dataset.reason] = { ...(js.verdicts[inp.dataset.reason] || {}), reason: inp.value };
    }));
  }
  function selectIssue(js, i) {
    const items = js.issues || [];
    if (!items.length) return;
    js.issueIdx = (i + items.length) % items.length;
    const x = items[js.issueIdx];
    js.seenIssues = js.seenIssues || new Set();
    js.seenIssues.add(`${viewerFile(js)?.file_id}:${js.issueIdx}`);
    $$(".st-icard").forEach((b) => b.classList.toggle("on", +b.dataset.icard === js.issueIdx));
    const fold = $(`.st-icard[data-icard="${js.issueIdx}"]`)?.closest("details");
    if (fold) { fold.open = true; js[fold.closest(".st-gaps") ? "gapsOpen" : "asideOpen"] = true; }
    $(`.st-icard[data-icard="${js.issueIdx}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    const f = viewerFile(js);
    const ev = (x.evidence || []).find((e) => (f.boxes || {})[e]) || (x.evidence || [])[0];
    if (ev) jumpTo(js, ev);
    $$(".st-icard").forEach((b) => b.classList.toggle("on", +b.dataset.icard === js.issueIdx));
    updateProgress(js);
  }

  function updateProgress(js) {
    const fs = $$("fieldset[data-file]").find((x) => !x.hidden);
    const oks = fs ? $$("[data-ok]", fs) : [];
    const done = oks.filter((b) => b.getAttribute("aria-pressed") === "true").length;
    const fid = viewerFile(js)?.file_id;
    // smaller points are there to read, not to work through: they don't hold the progress bar back
    const toDecide = mainCount(js.issues || []) === (js.issues || []).length ? js.issues || [] : js.issues.filter((x) => !isAside(x));
    const nIss = toDecide.length;
    const seen = toDecide.filter((x) => (js.verdicts || {})[x.id]?.verdict).length;
    const total = oks.length + nIss;
    const got = done + seen;
    const m = $("#st-meter");
    if (m) m.style.width = `${total ? Math.round(100 * got / total) : 100}%`;
    const t = $("#st-ptext");
    if (t) t.textContent = total ? `${got} of ${total} checked${nIss ? ` · ${seen} of ${nIss} issues decided` : ""}` : "Nothing to check";
    void fid;
  }

  function bindReview(js) {
    if (!$(".studio") || $(".studio.reader")) return;
    js.vfi = js.vfi || 0;
    drawViewer(js);
    drawIssues(js);
    updateProgress(js);
    $$("[data-vfi]").forEach((b) => b.addEventListener("click", () => selectReviewFile(js, +b.dataset.vfi)));
    $$("[data-zoom]").forEach((b) => b.addEventListener("click", () => zoomBy(js, b.dataset.zoom === "fit" ? "fit" : +b.dataset.zoom)));
    $$("[data-tool]").forEach((b) => b.addEventListener("click", () => setTool(js, b.dataset.tool)));
    setTool(js, js.tool || "select");
    drawMarkList(js);
    $$(".st-field").forEach((row) => {
      const go = () => { if (row.dataset.evid) selectEvidence(js, row.dataset.evid); };
      $("[data-locate]", row)?.addEventListener("click", () => {
        if (row.dataset.evid) return selectEvidence(js, row.dataset.evid);
        const input = $("input[data-k]", row);
        showInViewer(js, row.dataset.fid, { value: input.value || input.defaultValue, label: row.dataset.field.replace(/_/g, " ") });
      });
      $("input[data-k]", row)?.addEventListener("focus", go);
      $("input[data-k]", row)?.addEventListener("input", (e) => {
        row.classList.toggle("edited", e.target.value !== e.target.defaultValue);
      });
      $("[data-ok]", row)?.addEventListener("click", (e) => {
        const b = e.currentTarget;
        b.setAttribute("aria-pressed", String(b.getAttribute("aria-pressed") !== "true"));
        row.classList.toggle("ok", b.getAttribute("aria-pressed") === "true");
        updateProgress(js);
      });
    });
  }

  window.addEventListener("resize", () => { if (studioJob && $("#st-page")) applyZoom(studioJob); });
  // studio keyboard: pages, issues, zoom; never while typing
  document.addEventListener("keydown", (e) => {
    const js = studioJob;
    if (!js || !$(".studio") || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.target.closest("input, textarea, select, [contenteditable]")) { if (e.key === "Escape") e.target.blur(); return; }
    const k = e.key;
    if (k === "ArrowRight" || k === "PageDown") { goPage(js, (js.page || 1) + 1); e.preventDefault(); }
    else if (k === "ArrowLeft" || k === "PageUp") { goPage(js, (js.page || 1) - 1); e.preventDefault(); }
    else if (k === "j" || k === "J") selectIssue(js, js.issueIdx == null ? 0 : js.issueIdx + 1);
    else if (k === "k" || k === "K") selectIssue(js, js.issueIdx == null ? 0 : js.issueIdx - 1);
    else if (k === "+" || k === "=") zoomBy(js, 1);
    else if (k === "-" || k === "_") zoomBy(js, -1);
    else if (k === "0") zoomBy(js, "fit");
    else if (k === "v" || k === "V") setTool(js, "select");
    else if (k === "n" || k === "N") setTool(js, "pin");
    else if (k === "b" || k === "B") setTool(js, "box");
    else if (k === "Escape") { closePop(js); setTool(js, "select"); }
    else if ((k === "a" || k === "A") && $("#approve")) { $("#approve").focus(); toast(studioJob && studioJob.data.job.review && studioJob.data.job.review.forecast_plans ? "Press Enter to approve and run the forecast." : "Press Enter to approve and publish."); }
  });

  /* ── citations: evidence ids (F1:T27) shown as places a person understands ── */
  const EV_ID = /F\d{1,4}:[A-Z]{1,3}\d{1,5}/;
  const KIND_NAMES = { table: "Table", title_block: "Title block", note: "Note", dimension: "Dimension", bom_row: "Parts list",
    revision: "Revision table", image: "Image", receipt_field: "Receipt" };
  function evInfo(js, id) {
    const files = (js && js.data.result && js.data.result.files) || [];
    const f = files.find((x) => id.startsWith(`${x.file_id}:`));
    if (!f) return { label: "Source", id };
    const box = (f.boxes || {})[id];
    const loc = (f.evidence || {})[id] || "";
    const line = (f.evidence_lines || []).find((e) => e.id === id);
    const m = loc.match(/\bpage\s+(\d+)/i);
    const page = (f.pages || {})[id] || (box && box.page) || (m ? +m[1] : null);
    let label = (f.labels || {})[id];
    if (!label) {
      const kind = line && KIND_NAMES[line.kind];
      if (page) label = `Page ${page}${kind ? ` · ${kind}` : ""}`;
      else if (loc && !/^table$/i.test(loc)) label = loc.charAt(0).toUpperCase() + loc.slice(1);
      else label = kind || "Source";
    }
    if (files.length > 1) label = `${niceName(f.name).slice(0, 24)} · ${label}`;
    return { id, f, page, box, loc, label, text: line ? line.text : "" };
  }
  function citeChip(js, id, inert) {
    const i = evInfo(js, id);
    return inert ? `<span class="cite inert">${h(i.label)}</span>`
      : `<button class="cite" type="button" data-ev="${h(id)}" title="${h(i.label)} · show it in the document">${h(i.label)}</button>`;
  }
  // one chip per place: two passages on the same page read as one "Page 4"
  function citeChips(js, ids, inert) {
    const seen = new Set();
    return (ids || []).filter((id) => { const l = evInfo(js, id).label; if (seen.has(l)) return false; seen.add(l); return true; })
      .map((id) => citeChip(js, id, inert)).join(" ");
  }
  // swap ids written inside escaped text, e.g. "(F1:T27)" or "[F1:T3, F1:T4]", for chips
  function citeText(js, inert) {
    const list = new RegExp(`[(\\[]\\s*(${EV_ID.source}(?:\\s*[,;]\\s*${EV_ID.source})*)\\s*[)\\]]`, "g");
    const bare = new RegExp(`\\b(${EV_ID.source})\\b`, "g");
    // "F2:B1-B5" is from one place to another: write the second id in full, so both become chips
    const range = new RegExp(`\\b(F\\d{1,4}:)([A-Z]{1,3}\\d{1,5})\\s?[-\u2013]\\s?(?:F\\d{1,4}:)?([A-Z]{1,3}\\d{1,5})\\b`, "g");
    return (escaped) => escaped
      .replace(range, "$1$2 to $1$3")
      .replace(list, (_, ids) => citeChips(js, ids.split(/\s*[,;]\s*/), inert))
      .replace(bare, (m0, id, off, str) => (str.slice(Math.max(0, off - 9), off).includes("data-ev=") ? m0 : citeChip(js, id, inert)));
  }
  const richText = (js, text, inert) => citeText(js, inert)(h(text));

  /* ── answers: read like a short article ─────────────────────────────────────
     Citations become small numbered markers in the text, and the places they point to are listed once,
     underneath, as "Sources": the document's title, where in it (Page 3 · Box 1) and a short quote.
     Works for answers about one file (evidence ids such as F1:T27) and about all files (refs such as [2], [G1]). */
  const marker = (n, label) => `<button type="button" class="cn-n" data-n="${n}" title="${h(label)}" aria-label="Source ${n}: ${h(label)}">${n}</button>`;
  const markers = (list) => `<sup class="cn">${list.map(([n, l]) => marker(n, l)).join("")}</sup>`;
  function splitPlace(label) {
    // "Page 2 · A number of reports and publications were…" is a place plus the start of a passage
    const m = /^(.*?Page \d+)(?: · (.+))?$/.exec(label || "");
    if (m && m[2] && (m[2].length > 24 || /…$/.test(m[2]))) return { where: m[1], snippet: m[2] };
    return { where: label || "Source", snippet: "" };
  }
  const shortQuote = (t, n = 180) => { t = String(t || "").replace(/\s+/g, " ").trim(); return t.length > n ? t.slice(0, n).replace(/\s+\S*$/, "") + "…" : t; };
  function docAnswer(js, text, sources) {
    const used = [], byPlace = new Map();
    const num = (id) => {
      const i = evInfo(js, id);
      if (!byPlace.has(i.label)) { byPlace.set(i.label, used.length + 1); used.push(i); }
      return [byPlace.get(i.label), i.label];
    };
    const uniq = (xs) => xs.filter((x, k) => xs.findIndex((y) => y[0] === x[0]) === k);
    const group = new RegExp(`\\s*[(\\[]\\s*(${EV_ID.source}(?:\\s*[,;]\\s*${EV_ID.source})*)\\s*[)\\]]`, "g");
    const bare = new RegExp(`\\s*\\b(${EV_ID.source})\\b`, "g");
    const cite = (esc) => esc
      .replace(group, (_, ids) => markers(uniq(ids.split(/\s*[,;]\s*/).map(num))))
      .replace(bare, (_, id) => markers([num(id)]));
    const d = jobDoc(js.data.job, js.data.result);
    const body = md(withTitle(text, js.data.job, d), cite);
    if (!used.length) (sources || []).forEach((x) => num(x.id));  // nothing cited inline: list what was read
    const items = used.map((i, k) => {
      const p = splitPlace(i.label);
      const q = shortQuote(i.text || p.snippet || ((sources || []).find((x) => x.id === i.id) || {}).excerpt);
      return { n: k + 1, ev: i.id, title: p.where, quote: q };
    });
    return { body, items };
  }
  function filesAnswer(text, sources) {
    const byRef = new Map((sources || []).map((x) => [String(x.ref), x]));
    const used = [], byKey = new Map();
    const fileOf = (where) => String(where || "").split(" (")[0];
    const jobFor = (name) => name && wsJobs.find((j) => j.name === name || (j.source || "").endsWith("/" + name));
    const num = (ref) => {
      const x = byRef.get(ref);
      if (!x) return null;
      const key = `${x.label}|${x.where}`;
      if (!byKey.has(key)) { byKey.set(key, used.length + 1); used.push(x); }
      return [byKey.get(key), x.ref.startsWith("G") ? x.label : `${docTitle(x.label)}${x.where ? " · " + x.where : ""}`];
    };
    const cite = (esc) => esc.replace(/\s*\[((?:G?\d{1,3})(?:\s*[,;]\s*G?\d{1,3})*)\](?!\()/g, (m0, refs) => {
      const got = refs.split(/\s*[,;]\s*/).map(num).filter(Boolean);
      return got.length ? markers(got.filter((x, k) => got.findIndex((y) => y[0] === x[0]) === k)) : m0;
    });
    let t = String(text || "");
    (sources || []).forEach((x) => { const f = x.ref.startsWith("G") ? fileOf(x.where) : x.label; if (f && /[._]/.test(f) && f.length > 8) t = t.split(f).join(docTitle(f)); });
    const body = md(t, cite);
    const items = used.map((x, k) => {
      const fact = x.ref.startsWith("G");
      const file = fact ? fileOf(x.where) : x.label;
      const j = jobFor(file);
      const place = fact ? `${docTitle(file)}${/\(([^)]+)\)/.test(x.where || "") ? " · " + /\(([^)]+)\)/.exec(x.where)[1] : ""}`
        : [docTitle(file), x.where && !/^summary$/i.test(x.where) && !EV_ID.test(x.where) ? x.where : ""].filter(Boolean).join(" · ");
      return { n: k + 1, href: j ? `#/job/${enc(j.id)}` : "", title: fact ? x.label : place, sub: fact ? place : "", quote: fact ? "" : shortQuote(x.excerpt) };
    });
    return { body, items };
  }
  function sourcesList(items) {
    if (!items.length) return "";
    const li = (x) => {
      const inner = `<span class="src-n" aria-hidden="true">${x.n}</span><span class="src-t">${h(x.title)}</span>${x.sub ? `<span class="src-s">${h(x.sub)}</span>` : ""}${x.quote ? `<span class="src-q">“${h(x.quote)}”</span>` : ""}`;
      const tag = x.ev ? `<button type="button" class="src" data-ev="${h(x.ev)}" title="Show it in the document">${inner}</button>`
        : x.href ? `<a class="src" href="${h(x.href)}" title="Open the file">${inner}</a>` : `<span class="src">${inner}</span>`;
      return `<li data-n="${x.n}"${x.n > 5 ? ' class="more"' : ""}>${tag}</li>`;
    };
    return `<div class="srcs${items.length > 5 ? " folded" : ""}"><p class="srcs-h">Sources</p><ol>${items.map(li).join("")}</ol>
      ${items.length > 5 ? `<button type="button" class="linkish small srcs-all">Show all ${items.length} sources</button>` : ""}</div>`;
  }
  /* "Graph used": the links from the knowledge graph this answer could draw on, one click to see them. */
  function graphUsed(t) {
    const g = t.graph;
    if (!g || !(g.edges || []).length || !t.q) return "";
    const kinds = [...new Set(g.nodes.map((n) => n.type))].slice(0, 4).map((k) => kindName(k).toLowerCase()).join(", ");
    const id = `ag${++askGraphN}`;
    ASK_GRAPHS[id] = { nodes: g.nodes, edges: g.edges, q: t.q };
    return `<div class="ans-graph-wrap"><p class="ans-graph small"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="8" r="2.5"/><circle cx="10" cy="18" r="2.5"/><path d="M8 7l8 1M7 8l2.5 8M16.5 10l-5 6"/></svg>
      Used ${g.edges.length} link${g.edges.length === 1 ? "" : "s"} from the knowledge graph (${h(kinds)}). <button type="button" class="linkish" data-gshow="${id}">Show it</button> · <a href="#/graph?q=${enc(t.q)}">Open in Graph</a></p>
      <div class="ans-gbox" hidden></div></div>`;
  }
  /* One answer: text, sources and a copy button. `js` is set when the answer is about one file. */
  function answerHtml(t, js) {
    if (t.pending) return `<p class="muted">${js ? "Reading the document…" : "Looking through your files…"}</p>`;
    const a = js ? docAnswer(js, t.text, t.sources) : filesAnswer(t.text, t.sources);
    return `<div class="ans-body">${a.body}</div>
      ${t.note ? `<p class="small muted ans-note">${h(t.note)}</p>` : ""}
      ${sourcesList(a.items)}
      ${graphUsed(t)}
      <div class="ans-tools"><button type="button" class="ans-copy" title="Copy the answer and its sources"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/></svg><span>Copy</span></button></div>`;
  }
  function answerText(box) {
    const body = $(".ans-body", box).cloneNode(true);
    $$(".cn", body).forEach((c) => { c.textContent = $$(".cn-n", c).map((b) => `[${b.dataset.n}]`).join(""); });
    $$("li", body).forEach((li) => { li.prepend(li.parentElement.tagName === "OL" ? `${[...li.parentElement.children].indexOf(li) + 1}. ` : "- "); });
    $$("p, li, h3, h4, blockquote, tr", body).forEach((el) => el.append("\n"));
    let out = body.textContent.replace(/\n{3,}/g, "\n\n").trim();
    const srcs = $$(".srcs li", box).map((li) => `[${li.dataset.n}] ${[$(".src-t", li), $(".src-s", li), $(".src-q", li)].filter(Boolean).map((e) => e.textContent).join(" · ")}`);
    if (srcs.length) out += "\n\nSources\n" + srcs.join("\n");
    return out;
  }
  document.addEventListener("click", async (e) => {
    const n = e.target.closest(".cn-n");
    if (n) {
      e.preventDefault(); e.stopPropagation();
      const box = n.closest(".ans");
      const li = box && $(`.srcs li[data-n="${n.dataset.n}"]`, box);
      if (!li) return;
      li.closest(".srcs").classList.remove("folded");
      li.scrollIntoView({ block: "nearest", behavior: "smooth" });
      li.classList.remove("flash"); void li.offsetWidth; li.classList.add("flash");
      return;
    }
    const all = e.target.closest(".srcs-all");
    if (all) { all.closest(".srcs").classList.remove("folded"); all.remove(); return; }
    const cp = e.target.closest(".ans-copy");
    if (cp) {
      try { await navigator.clipboard.writeText(answerText(cp.closest(".ans"))); $("span", cp).textContent = "Copied"; setTimeout(() => { if (cp.isConnected) $("span", cp).textContent = "Copy"; }, 1600); }
      catch { toast("Copying is blocked in this browser. Select the text instead."); }
    }
  });

  function findingsCard(result, js) {
    const order = { critical: 0, major: 1, minor: 2, info: 3 };
    const fs = [...(result.findings || [])].sort((a, b) => order[a.severity] - order[b.severity]);
    if (!fs.length) return `<div class="card"><h3>Findings</h3><p class="muted">No issues found.</p></div>`;
    return `<div class="card"><h3>Findings (${fs.length})</h3>${result.pending ? '<p class="small muted">Found so far. Nothing is saved until you decide.</p>' : ""}${fs.map((f) => `
      <div class="finding">
        <div class="row"><span class="sev ${h(f.severity)}">${h(f.severity)}</span><strong>${h(f.title)}</strong>${f.origin === "agent" ? '<span class="chip">agent</span>' : ""}</div>
        ${f.detail ? `<p>${richText(js, f.detail)}</p>` : ""}
        ${f.recommendation ? `<p class="small"><strong>Suggested fix:</strong> ${richText(js, f.recommendation)}</p>` : ""}
        <div class="row">${citeChips(js, f.evidence)}</div>
      </div>`).join("")}</div>`;
  }

  const TABS = [["title_block", "Title block"], ["dimensions", "Dimensions"], ["bom", "BOM"], ["revisions", "Revisions"],
    ["notes", "Notes"], ["tables", "Tables"], ["preview", "Preview"], ["about", "About"]];

  function extractionCard(js) {
    const files = js.data.result.files;
    const f = files[js.fileIdx] || files[0];
    const has = (k) => (k === "title_block" ? Object.keys(f.title_block || {}).length : k === "preview" ? (f.previews || []).length : k === "about" ? 1 : (f[k] || []).length);
    const tabs = TABS.filter(([k]) => has(k));
    if (!tabs.find(([k]) => k === js.tab)) js.tab = tabs[0][0];
    const picker = files.length > 1
      ? `<div class="seg" role="group" aria-label="File">${files.map((x, i) => `<button type="button" data-fi="${i}" aria-pressed="${i === js.fileIdx}">${h(x.name)}</button>`).join("")}</div>` : "";
    return `
      <div class="card" id="extract">
        <div class="row"><h3>What was read</h3><span class="spacer"></span>${picker}</div>
        <div class="tabs" role="tablist">${tabs.map(([k, l]) => `<button role="tab" type="button" data-tab="${k}" aria-selected="${k === js.tab}">${l}</button>`).join("")}</div>
        <div role="tabpanel">${tabBody(js, f)}</div>
      </div>`;
  }

  function table(rows, cols) {
    if (!rows.length) return `<p class="muted">Nothing found.</p>`;
    return `<div class="table-wrap"><table><thead><tr>${cols.map((c) => `<th>${h(c === "evidence" ? "source" : c.replace(/_/g, " "))}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((r) => `<tr>${cols.map((c) => `<td>${c === "evidence" ? (r[c] ? citeChip(pageJs, r[c]) : "") : h(typeof r[c] === "object" && r[c] !== null ? JSON.stringify(r[c]) : r[c])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }

  function tabBody(js, f) {
    switch (js.tab) {
      case "title_block": {
        const rows = Object.entries(f.title_block).map(([k, v]) => ({ field: k.replace(/_/g, " "), value: v.value, by: v.by, where: v.loc, evidence: v.evidence }));
        return table(rows, ["field", "value", "by", "where", "evidence"]);
      }
      case "dimensions": return table(f.dimensions, ["text", "type", "nominal", "tolerance", "fit", "loc", "evidence"].filter((c) => f.dimensions.some((d) => c in d)));
      case "bom": return table(f.bom, ["item", "part_number", "description", "qty", "material", "loc", "evidence"].filter((c) => f.bom.some((d) => c in d)));
      case "revisions": return table(f.revisions, ["rev", "description", "date", "by", "loc", "evidence"].filter((c) => f.revisions.some((d) => c in d)));
      case "notes": return table(f.notes, ["number", "text", "loc", "evidence"].filter((c) => f.notes.some((d) => c in d)));
      case "tables": return f.tables.map((t) => `<p class="small muted">${h(t.name || t.sheet || "Table")} · ${h(t.row_count ?? t.rows.length)} rows</p>${table(t.rows.map((r) => (Array.isArray(r) ? Object.fromEntries(r.map((v, i) => [t.columns?.[i] ?? `c${i + 1}`, v])) : r)), t.columns || Object.keys(t.rows[0] || {}))}`).join("");
      case "preview": return f.previews.map((p) => `<img class="preview" alt="Preview of ${h(f.name)}" loading="lazy" src="/api/studio/jobs/${enc(js.id)}/files/${p.split("/").map(enc).join("/")}">`).join("");
      default: return `
        <dl class="small">
          <dt class="muted">Type</dt><dd>${h((f.doc_type || "unknown").replace(/_/g, " "))} ${f.doc_type_confidence != null ? `(${Math.round(f.doc_type_confidence * 100)}% sure, by ${h(f.classified_by || "rules")})` : ""}</dd>
          ${f.doc_type_rationale ? `<dt class="muted">Why</dt><dd>${h(f.doc_type_rationale)}</dd>` : ""}
          ${f.skill ? `<dt class="muted">Playbook</dt><dd>${h(f.skill)}</dd>` : ""}
          <dt class="muted">File</dt><dd>${h(f.kind)} · ${h(bytes(f.size || 0))}${f.page_count ? ` · ${h(f.page_count)} page(s)` : ""}
            · ${f.viewable ? `<a href="/api/studio/jobs/${enc(js.id)}/source/${enc(f.file_id)}" target="_blank" rel="noopener">Open the original</a> · ` : ""}<a href="/api/studio/jobs/${enc(js.id)}/source/${enc(f.file_id)}?download=1">Download</a></dd>
          ${(f.warnings || []).length ? `<dt class="muted">Notes</dt><dd>${f.warnings.map(h).join("<br>")}</dd>` : ""}
        </dl>`;
    }
  }

  function downloadsCard(job) {
    const base = `/api/studio/jobs/${enc(job.id)}/files/`;
    return `<div class="card"><h3>Results</h3><div class="row">
      <a class="btn sm" href="${base}report.md?download=1">Report</a>
      <a class="btn sm" href="${base}extraction.xlsx?download=1">Excel</a>
      <a class="btn sm" href="${base}result.json?download=1">JSON</a>
      <button class="btn sm ghost" id="rerun" type="button" title="Read the whole file again from the start, as a new result">Run again</button></div></div>`;
  }

  function nextPrompts(job, result) {
    const out = [];
    const f0 = result && result.files && result.files[0];
    const dn = f0 && f0.title_block && f0.title_block.drawing_number && f0.title_block.drawing_number.value;
    if (dn) out.push(`What changed between revisions of ${dn}?`);
    if (result && (result.findings || []).some((f) => f.severity === "critical")) out.push(`Explain the critical issues in ${docTitle(job.name, job.doc && job.doc.title)}`);
    const part = f0 && (f0.bom || [])[0];
    if (part && part.part_number) out.push(`Where is ${part.part_number} used?`);
    const fc0 = result && result.forecasts && Object.values(result.forecasts)[0];
    if (fc0) out.unshift(`What drives the ${fc0.target} forecast for ${fc0.first_period} to ${fc0.last_period}?`);
    out.push(`Summarise ${docTitle(job.name, job.doc && job.doc.title)}`);
    return `<div class="next" aria-label="Suggested next steps">${out.slice(0, 3).map((q) => `<button class="chip" type="button" data-ask="${h(q)}">${h(q)}</button>`).join("")}</div>`;
  }

  function bindJob(js) {
    $$("[data-tab]").forEach((b) => b.addEventListener("click", () => { js.tab = b.dataset.tab; refreshExtract(js); }));
    $$("[data-fi]").forEach((b) => b.addEventListener("click", () => { js.fileIdx = +b.dataset.fi; refreshExtract(js); }));
    main.addEventListener("click", evidenceClick(js));
    bindReview(js);
    bindReader(js);
    $("#approve")?.addEventListener("click", () => decide(js, "approve"));
    $("#reject")?.addEventListener("click", () => decide(js, "reject"));
    $("#rerun")?.addEventListener("click", () => confirmRerun(js));
  }
  // Run again starts over on the whole file; say so, and that this result and your choices stay, before it runs
  function confirmRerun(js) {
    $("#st-rerun-dlg")?.remove();
    const dlg = document.createElement("dialog");
    dlg.id = "st-rerun-dlg";
    dlg.className = "st-dialog";
    dlg.innerHTML = `
      <h2>Run the whole file again?</h2>
      <p>The agents read every page again from the start, check it again and make a <strong>new result</strong>. It uses your AI model again.</p>
      <p>This result stays as it is in your inbox, with your Agree, Dismiss, edits and corrected text. The new result starts without them.</p>
      <div class="rd-edit-actions"><button class="btn sm primary" type="button" data-go>Run again</button><button class="btn sm ghost" type="button" data-no>Cancel</button></div>`;
    document.body.appendChild(dlg);
    const close = () => { dlg.close(); dlg.remove(); };
    $("[data-no]", dlg).addEventListener("click", close);
    dlg.addEventListener("cancel", close);
    $("[data-go]", dlg).addEventListener("click", async () => {
      close();
      try { const r = await api(`/jobs/${enc(js.id)}/rerun`, { method: "POST", body: {} }); location.hash = `#/job/${enc(r.job_id)}`; }
      catch (e) { toast(e.message); }
    });
    dlg.showModal();
    $("[data-go]", dlg).focus();
  }
  function refreshExtract(js) {
    const el = $("#extract");
    if (!el) return;
    el.outerHTML = extractionCard(js);
    $$("[data-tab]").forEach((b) => b.addEventListener("click", () => { js.tab = b.dataset.tab; refreshExtract(js); }));
    $$("[data-fi]").forEach((b) => b.addEventListener("click", () => { js.fileIdx = +b.dataset.fi; refreshExtract(js); }));
    $(`[data-tab="${js.tab}"]`)?.focus();
  }
  let evidenceHandler;
  function evidenceClick(js) {
    if (evidenceHandler) main.removeEventListener("click", evidenceHandler);
    evidenceHandler = (ev) => {
      const b = ev.target.closest("[data-ev]");
      if (!b) return;
      const id = b.dataset.ev;
      if ($("#viewer") && jumpTo(js, id)) return;
      const i = evInfo(js, id);
      toast(i.f ? `${i.label} in ${niceName(i.f.name)}` : "Where this came from is not known.");
    };
    return evidenceHandler;
  }
  async function decide(js, action) {
    const edits = $$("fieldset[data-file]").map((fs) => {
      const tb = {};
      $$("input[data-k]", fs).forEach((i) => { if (i.value !== i.defaultValue) tb[i.dataset.k] = i.value; });
      const sel = $("select[data-k=doc_type]", fs);
      const e = { file_id: fs.dataset.file, title_block: tb };
      if (sel && sel.value !== $("option[selected]", sel)?.value) e.doc_type = sel.value;
      return e;
    }).filter((e) => Object.keys(e.title_block).length || e.doc_type);
    try {
      const verdicts = Object.entries(js.verdicts || {}).filter(([, v]) => v.verdict).map(([finding_id, v]) => ({ finding_id, verdict: v.verdict, reason: v.reason || "" }));
      const markups = (js.marks || []).map(({ kind, file_id, page, x, y, w, h: hh, text, finding_id }) => ({ kind, file_id, page, x, y, w, h: hh, text, finding_id }));
      await api(`/jobs/${enc(js.id)}/decision`, { method: "POST", body: { action, edits, note: $("#rv-note")?.value || "", verdicts, markups, forecast_plans: readForecastPlans() } });
      toast(action === "approve" ? "Approved. Publishing now." : "Rejected. Nothing will be published.");
      $$("#approve, #reject").forEach((b) => { b.disabled = true; });
    } catch (e) { toast(e.message); }
  }

  // ── projects ──────────────────────────────────────────────────────────────
  /* A project is a folder in the inbox plus its chats. "All files" is the whole inbox. */
  const proj = { list: [], id: localStorage.getItem("m2lab.project") || "all" };
  async function loadProjects() {
    try { proj.list = await api("/projects"); } catch { proj.list = [{ id: "all", name: "All files", builtin: true, keep_history: true }]; }
    if (!proj.list.find((p) => p.id === proj.id)) proj.id = "all";
    return proj.list;
  }
  const curProject = () => proj.list.find((p) => p.id === proj.id) || proj.list[0] || { id: "all", name: "All files", builtin: true, keep_history: true };
  function setProject(id) { proj.id = id; localStorage.setItem("m2lab.project", id); }
  function projectSelect(id = "proj-sel") {
    return `<div class="proj-row"><label class="proj-pick"><span class="sr-only">Project</span>
      <select id="${id}" aria-label="Project">${proj.list.map((p) => `<option value="${h(p.id)}"${p.id === proj.id ? " selected" : ""}>${h(p.name)}</option>`).join("")}
        <option value="__new">+ New project…</option></select></label>
      <button type="button" class="btn sm proj-new" data-newproj title="Start a new project: its own files and chats"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg><span>New project</span></button></div>`;
  }
  /* Start a project: ask for a name, make its folder, switch to it. Resolves to the project, or null. */
  async function newProject() {
    const said = await askText("New project", "Name it after the work, for example “Pump redesign” or “Lisbon trip”. Its files go in a folder of the same name in your inbox, and its chats only look at those files.", "Create project", "", extAsks);
    if (!said || !said.text) return null;
    try {
      const p = await api("/projects", { method: "POST", body: { name: said.text } });
      try { for (const x of said.ticked) await x.fn(p); } catch (e) {  // not half made: what was ticked could not be kept
        await api(`/projects/${enc(p.id)}`, { method: "DELETE" });
        throw new Error(`The project was not created. ${e.message}`);
      }
      await loadProjects(); setProject(p.id); proj.justMade = p.id;
      toast(`Project “${p.name}” created. Add files to it, or drop new ones on the chat.`);
      return p;
    } catch (e) { toast(e.message); return null; }
  }
  function bindProjectSelect(sel, onChange) {
    sel.addEventListener("change", async () => {
      if (sel.value === "__new") {
        sel.value = proj.id;
        if (!(await newProject())) return;
      } else setProject(sel.value);
      onChange();
    });
    sel.closest(".proj-row")?.querySelector("[data-newproj]")?.addEventListener("click", async () => { if (await newProject()) onChange(); });
  }
  /* Move a file into a project, or out of every project. The file is moved, never deleted. */
  function moveSheet(title, from) {
      const opts = proj.list.map((p) => `<label class="mv-opt${p.id === from ? " now" : ""}"><input type="radio" name="mv" value="${h(p.id)}"${p.id === from ? " disabled" : ""}>
          <span>${p.builtin ? "No project" : h(p.name)}<small>${p.id === from ? "It is here now" : p.builtin ? "Back to the inbox, outside every project" : ""}</small></span></label>`).join("");
    return openSheet(`<h2 id="sheet-h">Move to a project</h2>
          <p class="small muted">“${h(title)}” moves to the project's folder. Nothing is deleted: its results, review and chats stay as they are.</p>
          <div class="mv-list" role="radiogroup" aria-labelledby="sheet-h">${opts}
            <label class="mv-opt"><input type="radio" name="mv" value="__new"><span>New project…<small>Name it on the next step</small></span></label></div>
          <div class="row"><button class="btn primary" type="submit" disabled>Move file</button><button class="btn ghost" type="button" data-x>Cancel</button></div>`, "", (d, done) => {
      const ok = $("[type=submit]", d);
      $$("input[name=mv]", d).forEach((r) => r.addEventListener("change", () => { ok.disabled = false; }));
      $("form", d).addEventListener("submit", async (e) => {
        e.preventDefault();
        let to = ($("input[name=mv]:checked", d) || {}).value;
        if (!to) return;
        d.hidden = true;
        if (to === "__new") { const pid = proj.id; const p = await newProject(); setProject(pid); proj.justMade = null; if (!p) { d.hidden = false; return; } to = p.id; }
        done(to);
      });
      ($("input[name=mv]:not([disabled])", d) || ok).focus();
    });
  }
  async function moveJob(id, title, from) {
    const to = await moveSheet(title, from);
    if (!to) return false;
    try {
      await api(`/jobs/${enc(id)}/move`, { method: "POST", body: { project: to } });
      const p = proj.list.find((x) => x.id === to);
      toast(p && !p.builtin ? `Moved to “${p.name}”.` : "Moved out of the project. It is still in your inbox.");
      return true;
    } catch (e) { toast(e.message); return false; }
  }
  /* A small in-page prompt (no browser dialogs). Resolves to the text, or "" when cancelled. */
  /* Resolves to the text, or with `ticks` ({label, hint}) to { text, ticked }. */
  function askText(title, help, okLabel, value = "", ticks = null) {
    return openSheet(`<h2 id="sheet-h">${h(title)}</h2>${help ? `<p class="small muted">${h(help)}</p>` : ""}
          <input type="text" maxlength="80" value="${h(value)}" aria-labelledby="sheet-h">
          ${(ticks || []).map((x) => `<label class="sheet-tick"><input type="checkbox"><span>${h(x.label)}<small>${h(x.hint)}</small></span></label>`).join("")}
          <div class="row"><button class="btn primary" type="submit">${h(okLabel)}</button><button class="btn ghost" type="button" data-x>Cancel</button></div>`, "", (d, done) => {
      const inp = $("input", d);
      $("form", d).addEventListener("submit", (e) => {
        e.preventDefault();
        const text = inp.value.trim();
        done(ticks ? { text, ticked: ticks.filter((x, i) => $$(".sheet-tick input", d)[i].checked) } : text);
      });
      inp.focus(); inp.select();
    });
  }
  /* An in-page dialog sheet. `inner` is the form's HTML (an h2#sheet-h and a [data-x] Cancel button).
     Cancel and Escape resolve to `cancelValue`; `setup(d, done)` wires the rest and calls done(value). */
  function openSheet(inner, cancelValue, setup) {
    return new Promise((resolve) => {
      const d = document.createElement("div");
      d.className = "sheet";
      d.innerHTML = `<form class="card sheet-card stack" role="dialog" aria-modal="true" aria-labelledby="sheet-h">${inner}</form>`;
      document.body.appendChild(d);
      const done = (v) => { d.remove(); resolve(v); };
      $("[data-x]", d).addEventListener("click", () => done(cancelValue));
      d.addEventListener("keydown", (e) => { if (e.key === "Escape") done(cancelValue); });
      setup(d, done);
    });
  }

  // ── pair a phone (QR code) ────────────────────────────────────────────────
  const PHONE_ICON = `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="7" y="2.5" width="10" height="19" rx="2.2"/><path d="M11 18.5h2"/></svg>`;
  const agoS = (t) => { const s = Date.now() / 1000 - t; return s < 90 ? "just now" : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`; };
  function phonesList(phones) {
    if (!phones || !phones.length) return `<p class="small muted">No phones paired yet.</p>`;
    return `<ul class="pair-phones">${phones.map((p) => `<li>${PHONE_ICON}<span><strong>${h(p.name)}</strong><small>Paired ${h(agoS(p.paired))} · last used ${h(agoS(p.seen))}</small></span>
      <button type="button" class="btn ghost sm" data-unpair="${h(p.id)}">Unpair</button></li>`).join("")}</ul>`;
  }
  function phoneOffSteps(pairing) {
    return `<div class="pair-off stack">
      <p><strong>Phone access is off</strong>, so phones cannot reach this computer yet. That's the safe default.</p>
      <p class="small">To turn it on${pairing && pairing.docker ? " (Docker)" : ""}:</p>
      ${pairing && pairing.docker
        ? `<ol class="small"><li>In the Studio folder, open <span class="mono">.env</span> and set <span class="mono">M2LAB_PHONE_ACCESS=1</span> and <span class="mono">BIND_ADDRESS=0.0.0.0</span>.</li><li>Restart Studio: <span class="mono">make studio</span> (or <span class="mono">docker compose up -d</span>).</li><li>Come back here and press <em>Use your phone</em> again.</li></ol>`
        : `<ol class="small"><li>Stop Studio.</li><li>Start it with <span class="mono">M2LAB_PHONE_ACCESS=1 HOST=0.0.0.0 make run-local</span>.</li><li>Come back here and press <em>Use your phone</em> again.</li></ol>`}
      <p class="small muted">Your phone and this computer must be on the same Wi-Fi, or both on Tailscale when you are away.</p></div>`;
  }
  async function openPairDialog() {
    let pairing;
    try { pairing = await api("/pairing"); } catch (e) { toast(e.message); return; }
    let timer = null, poll = null;
    const stop = () => { clearInterval(timer); clearInterval(poll); };
    await openSheet(`<div class="row"><h2 id="sheet-h">Use your phone</h2><span class="spacer"></span><button class="btn ghost sm" type="button" data-x aria-label="Close">✕</button></div>
      <p class="small muted">Your phone becomes a scanner for receipts, book pages and notes. It can only send pages in: it cannot see your files, answers or settings.</p>
      ${!pairing.enabled ? phoneOffSteps(pairing) : `
      <div class="pair-addr">
        <label class="field small">This computer's address on your network
          <input type="text" id="pair-addr" value="${h(pairing.address || "")}" placeholder="192.168.1.20:5001" autocomplete="off" spellcheck="false"></label>
        <p class="small muted" id="pair-addr-help">${pairing.address ? "Studio guessed this. Change it if your phone can't open the page." : "Find it in System Settings → Wi-Fi → Details (Mac), <span class=\"mono\">ipconfig</span> (Windows) or <span class=\"mono\">hostname -I</span> (Linux). Away from home, use your Tailscale address (100.…)."}</p>
        <button class="btn primary" type="button" id="pair-go">Show QR code</button>
      </div>
      <div class="pair-qr" id="pair-qr" hidden></div>`}
      <h3 class="pair-h">Paired phones</h3>
      <div id="pair-phones">${phonesList(pairing.phones)}</div>`, null, (d, done) => {
      const close = $("[data-x]", d);
      close.addEventListener("click", stop);
      d.addEventListener("keydown", (e) => { if (e.key === "Escape") stop(); });
      d.addEventListener("click", (e) => { if (e.target === d) { stop(); done(null); } });
      const bindUnpair = () => $$("[data-unpair]", d).forEach((b) => b.addEventListener("click", async () => {
        b.disabled = true;
        try { await api(`/pairing/phones/${enc(b.dataset.unpair)}`, { method: "DELETE" }); const p = await api("/pairing"); $("#pair-phones", d).innerHTML = phonesList(p.phones); bindUnpair(); toast("That phone is unpaired. It must scan a new QR code to send pages again."); }
        catch (e) { toast(e.message); b.disabled = false; }
      }));
      bindUnpair();
      const go = $("#pair-go", d);
      $("form", d).addEventListener("submit", (e) => { e.preventDefault(); if (go && !go.disabled) go.click(); });
      if (!go) return;
      go.addEventListener("click", async () => {
        go.disabled = true;
        stop();
        const before = new Set((pairing.phones || []).map((p) => p.id));
        try {
          const r = await api("/pairing/invite", { method: "POST", body: { address: $("#pair-addr", d).value } });
          const box = $("#pair-qr", d);
          box.hidden = false;
          box.innerHTML = `<div class="pair-code" role="img" aria-label="QR code to pair your phone">${r.qr}</div>
            <div class="pair-how stack">
              <p><strong>Point your phone's camera at the code</strong> and tap the link that appears.</p>
              <p class="small muted">It opens the scanner. Then choose <em>Add to Home Screen</em> to keep it like an app.</p>
              ${r.kind === "tailscale" ? `<p class="small muted">Tailscale address: works anywhere, as long as Tailscale is on on both devices.</p>` : `<p class="small muted">Your phone must be on the same Wi-Fi as this computer.</p>`}
              <p class="small pair-left" id="pair-left" aria-live="polite"></p>
              <p class="small"><button type="button" class="linkish" id="pair-copy">Copy the link</button> to send it to your phone yourself.</p>
            </div>`;
          $("#pair-copy", d).addEventListener("click", async () => { try { await navigator.clipboard.writeText(r.url); toast("Link copied. It works once, for 10 minutes."); } catch { toast(r.url, 8000); } });
          const tick = () => {
            const left = Math.max(0, Math.round(r.expires - Date.now() / 1000));
            const el = $("#pair-left", d);
            if (!el) return stop();
            if (!left) { el.textContent = "This code has expired."; $(".pair-code", d).classList.add("gone"); go.textContent = "Show a new QR code"; go.disabled = false; return stop(); }
            el.textContent = `Works once, for ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} more.`;
          };
          tick();
          timer = setInterval(tick, 1000);
          poll = setInterval(async () => {
            if (!d.isConnected) return stop();
            try {
              const p = await api("/pairing");
              const fresh = (p.phones || []).filter((x) => !before.has(x.id));
              if (fresh.length) {
                stop();
                box.innerHTML = `<div class="pair-done"><span class="pair-tick" aria-hidden="true">✓</span><p><strong>${h(fresh[0].name)} is paired.</strong> It can now send pages to this computer.</p></div>`;
                $("#pair-phones", d).innerHTML = phonesList(p.phones);
                bindUnpair();
                go.textContent = "Pair another phone"; go.disabled = false;
              }
            } catch { /* keep waiting */ }
          }, 2500);
          go.textContent = "Show a new QR code";
          go.disabled = false;
        } catch (e) { toast(e.message); go.disabled = false; }
      });
      if ($("#pair-addr", d).value) go.focus(); else $("#pair-addr", d).focus();
    });
    stop();
  }
  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-pair]");
    if (b && !isPhone()) { e.preventDefault(); openPairDialog(); }
  });

  // ── ask: projects, saved chats, and the work running beside them ──────────
  const chat = { id: null, saved: true, history: [], turns: [], focus: null };
  const newChatState = () => Object.assign(chat, { id: null, saved: curProject().keep_history, history: [], turns: [], focus: null });
  let wsJobs = [];
  /* Point the chat at one finished file: answers then come from that file only and cite its pages. */
  async function setFocus(id) {
    if (!id) { chat.focus = null; drawScope(); return; }
    let data;
    try { data = await api(`/jobs/${enc(id)}`); } catch (e) { toast(e.message); return; }
    if (!data.result || !(data.result.files || []).length) { toast("That file has nothing to ask about yet. Wait until it is done."); return; }
    chat.focus = { id, name: jobDoc(data.job, data.result).title, js: { id, data } };
    drawScope();
    $("#q")?.focus();
    announce(`Asking about ${chat.focus.name}`);
  }
  function drawScope() {
    const box = $("#ws-scope");
    if (!box) return;
    const f = chat.focus;
    box.hidden = !f;
    box.innerHTML = f ? `<span class="ws-scope-l">Asking about</span> <a href="#/job/${enc(f.id)}" class="ws-scope-n" title="Open the file">${h(f.name)}</a>
      <button type="button" class="ws-scope-x" id="ws-unscope" aria-label="Stop asking about ${h(f.name)}, ask all files">×</button>` : "";
    $("#ws-unscope")?.addEventListener("click", () => { chat.focus = null; drawScope(); $("#q").focus(); });
    const q = $("#q");
    if (q) q.placeholder = f ? "Ask about this file…" : `Ask about ${curProject().builtin ? "your files" : curProject().name}, or type @ for one file`;
  }
  async function viewAsk(r) {
    await loadProjects();
    if (chat.project !== proj.id) { newChatState(); chat.project = proj.id; }
    const exts = app.state.allowed_extensions.join(",");
    main.classList.add("is-ws");
    main.innerHTML = `
      <div class="ws">
        <aside class="ws-left" aria-label="Project and chats">
          ${projectSelect("ws-proj")}
          <div class="pj-notes" id="ws-notes"></div>
          <button class="btn primary ws-newchat" id="ws-new" type="button">New chat</button>
          <details class="ws-hist" id="ws-hist" open>
            <summary class="ws-h">Chats</summary>
            <label class="ws-temp small"><input type="checkbox" id="ws-temp"${chat.saved ? "" : " checked"}> Temporary chat <span class="muted">(not saved)</span></label>
            <ol class="ws-chats" id="ws-chats"></ol>
            <details class="ws-pset small" id="ws-psetd"><summary>${curProject().builtin ? "Projects" : "Files and settings"}</summary><div class="stack" id="ws-pset"></div></details>
          </details>
        </aside>
        <section class="ws-main ask-wrap" id="ws-main">
          <div id="thread" class="thread" aria-live="polite"></div>
          <form class="composer" id="ask-form">
            <div class="ws-scope" id="ws-scope" hidden></div>
            <ul class="ws-mention" id="ws-mention" role="listbox" aria-label="Files you can ask about" hidden></ul>
            <label class="ws-attach" title="Add files to this project"><span class="sr-only">Add files to this project</span>
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 11.5l-8.2 8.2a5 5 0 0 1-7.1-7.1l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4l7.8-7.8"/></svg>
              <input type="file" id="ws-files" multiple accept="${h(exts)}" class="sr-only"></label>
            <button type="button" class="ws-attach ws-phone" data-pair title="Send pages from your phone"><span class="sr-only">Send pages from your phone</span>${PHONE_ICON}</button>
            <label for="q" class="sr-only">Ask a question</label>
            <textarea id="q" rows="1" placeholder="Ask about ${h(curProject().builtin ? "your files" : curProject().name)}, or type @ for one file" title="Ask a question. Drop a file from the list on the right to ask about it, or drop new files to add them" aria-autocomplete="list" aria-controls="ws-mention"></textarea>
            <button class="btn primary" type="submit" aria-label="Send">Ask</button>
          </form>
        </section>
        <details class="ws-right" id="ws-right" open>
          <summary><span>Work in this project</span> <span class="ws-count" id="ws-count"></span></summary>
          <ol class="ws-jobs" id="ws-jobs" aria-live="polite"></ol>
        </details>
      </div>`;
    if (NARROW.matches) { $("#ws-right").open = false; if (!chat.turns.length) $("#ws-hist").open = false; }
    bindProjectSelect($("#ws-proj"), () => { newChatState(); chat.project = proj.id; viewAsk(r); });
    $("#ws-new").addEventListener("click", () => { newChatState(); $("#ws-temp").checked = !chat.saved; drawThread(); drawChats(); $("#q").focus(); });
    $("#ws-temp").addEventListener("change", async (e) => {
      chat.saved = !e.target.checked;
      if (chat.id) {
        try { await api(`/chats/${enc(chat.id)}`, { method: "POST", body: { saved: chat.saved } }); } catch (err) { toast(err.message); }
        if (!chat.saved) toast("This chat is now temporary. What was saved of it has been deleted.");
      }
      drawChats();
    });
    if (proj.justMade === proj.id) { $("#ws-psetd").open = true; $("#ws-hist").open = true; proj.justMade = null; }
    drawProjectNotes($("#ws-notes"), curProject());
    drawProjectSettings();
    drawThread();
    drawChats();
    drawWork();
    every(2500, drawWork);
    const q = $("#q");
    q.addEventListener("input", () => { q.style.height = "auto"; q.style.height = Math.min(200, q.scrollHeight) + "px"; drawMention(); });
    q.addEventListener("keydown", (e) => {
      const menu = $("#ws-mention");
      if (!menu.hidden) {
        const opts = $$("[data-mj]", menu);
        let i = opts.findIndex((o) => o.getAttribute("aria-selected") === "true");
        if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); i = (i + (e.key === "ArrowDown" ? 1 : -1) + opts.length) % opts.length; opts.forEach((o, k) => o.setAttribute("aria-selected", String(k === i))); return; }
        if ((e.key === "Enter" || e.key === "Tab") && opts[i]) { e.preventDefault(); pickMention(opts[i].dataset.mj); return; }
        if (e.key === "Escape") { e.preventDefault(); menu.hidden = true; return; }
      }
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#ask-form").requestSubmit(); }
    });
    q.addEventListener("blur", () => setTimeout(() => { const m = $("#ws-mention"); if (m) m.hidden = true; }, 150));
    drawScope();
    if (r.q.get("job")) { const jid = r.q.get("job"); history.replaceState(null, "", "#/ask"); newChatState(); setFocus(jid).then(() => drawThread()); }
    $("#ask-form").addEventListener("submit", (e) => { e.preventDefault(); send(q.value); });
    $("#ws-files").addEventListener("change", (e) => { upload(Array.from(e.target.files)).then(drawWork); });
    const wsMain = $("#ws-main");
    ["dragenter", "dragover"].forEach((t) => wsMain.addEventListener(t, (e) => { e.preventDefault(); wsMain.classList.add("over"); }));
    ["dragleave", "drop"].forEach((t) => wsMain.addEventListener(t, () => wsMain.classList.remove("over")));
    wsMain.addEventListener("drop", (e) => {
      e.preventDefault();
      const jid = e.dataTransfer.getData("application/x-m2lab-job");
      if (jid) { setFocus(jid); return; }
      upload(Array.from(e.dataTransfer.files)).then(drawWork);
    });
    $("#thread").addEventListener("click", (e) => {
      const ev = e.target.closest("[data-ev]");
      if (ev) {
        const turn = chat.turns[+ev.closest("[data-turn]").dataset.turn];
        if (turn && turn.job) location.hash = `#/job/${enc(turn.job.id)}?ev=${enc(ev.dataset.ev)}`;
        return;
      }
      const c = e.target.closest("[data-cite]");
      if (!c) return;
      const turn = chat.turns[+c.closest("[data-turn]").dataset.turn];
      const src = turn && (turn.sources || []).find((s) => s.ref === c.dataset.cite);
      if (src) toast(`[${src.ref}] ${src.label}${src.where ? " · " + src.where : ""}`);
    });
    const pre = r.q.get("q");
    if (pre) { history.replaceState(null, "", "#/ask"); send(pre); } else q.focus();
  }

  function mentionQuery() {
    const q = $("#q");
    const upto = q.value.slice(0, q.selectionStart);
    const m = /(^|\s)@([^@\n]{0,40})$/.exec(upto);
    return m ? { text: m[2].toLowerCase(), start: upto.length - m[2].length - 1 } : null;
  }
  function drawMention() {
    const menu = $("#ws-mention");
    if (!menu) return;
    const mq = mentionQuery();
    const list = mq ? wsJobs.filter((j) => askable(j) && docTitle(j.name, j.doc && j.doc.title).toLowerCase().includes(mq.text)).slice(0, 8) : [];
    menu.hidden = !list.length;
    menu.innerHTML = list.map((j, i) => `<li role="option" data-mj="${h(j.id)}" aria-selected="${i === 0}"><span class="dot done" aria-hidden="true"></span>${h(docTitle(j.name, j.doc && j.doc.title))}<small>${h(ago(j.updated_at))}</small></li>`).join("");
    $$("[data-mj]", menu).forEach((li) => li.addEventListener("mousedown", (e) => { e.preventDefault(); pickMention(li.dataset.mj); }));
  }
  function pickMention(id) {
    const q = $("#q");
    const mq = mentionQuery();
    if (mq) q.value = (q.value.slice(0, mq.start) + q.value.slice(q.selectionStart)).replace(/\s{2,}/g, " ");
    $("#ws-mention").hidden = true;
    setFocus(id);
  }

  async function drawChats() {
    const box = $("#ws-chats");
    if (!box) return;
    let list = [];
    try { list = await api(`/projects/${enc(proj.id)}/chats`); } catch { /* offline */ }
    if (!box.isConnected) return;
    const cur = chat.id && !chat.saved ? `<li><span class="ws-chat on temp">Temporary chat</span></li>` : "";
    box.innerHTML = cur + (list.length ? list.map((c) => `
      <li><a class="ws-chat${c.id === chat.id ? " on" : ""}" href="#/ask" data-chat="${h(c.id)}" title="${h(c.title)}"><span>${h(c.title)}</span><small>${h(ago(c.updated_at))}</small></a>
        <button class="ws-del" type="button" data-delchat="${h(c.id)}" aria-label="Delete chat “${h(c.title)}”">×</button></li>`).join("")
      : (cur ? "" : `<li class="small muted ws-none">${curProject().keep_history ? "Your chats in this project are saved here." : "This project doesn't keep chats."}</li>`));
    $$("[data-chat]", box).forEach((a) => a.addEventListener("click", async (e) => {
      e.preventDefault();
      try {
        const c = await api(`/chats/${enc(a.dataset.chat)}`);
        const jobs = {};
        for (const jid of new Set(c.messages.map((m) => m.job_id).filter(Boolean))) {
          try { jobs[jid] = { id: jid, data: await api(`/jobs/${enc(jid)}`) }; } catch { /* the job was deleted */ }
        }
        Object.assign(chat, { id: c.id, saved: c.saved, history: [], focus: null, turns: c.messages.map((m) => (m.role === "user" ? { role: "user", text: m.text } : { role: "bot", text: m.text || "No answer came back from the model. Ask again to get one.", sources: m.sources, suggestions: m.suggestions, job: jobs[m.job_id] || null, note: m.mode === "offline" ? "No model connected: these are the matching facts, not a summary." : m.note })) });
        drawScope();
        $("#ws-temp").checked = !chat.saved;
        drawThread(); drawChats();
      } catch (err) { toast(err.message); }
    }));
    $$("[data-delchat]", box).forEach((b) => b.addEventListener("click", async () => {
      try { await api(`/chats/${enc(b.dataset.delchat)}`, { method: "DELETE" }); } catch (err) { toast(err.message); return; }
      if (chat.id === b.dataset.delchat) { newChatState(); drawThread(); }
      toast("Chat deleted."); drawChats();
    }));
  }

  async function drawProjectSettings() {
    const box = $("#ws-pset");
    if (!box) return;
    const p = curProject();
    let files = [];
    if (!p.builtin) {
      try { files = collapseRepeats(await api(`/jobs?limit=200&project=${enc(p.id)}`)).map((g) => g.job); } catch { /* offline */ }
      if (!box.isConnected) return;
    }
    const fileRow = (j) => {
      const t = docTitle(j.name, j.doc && j.doc.title);
      const busy = RUNNING.has(j.status);
      return `<li><a href="#/job/${enc(j.id)}" class="pf-name" title="${h(j.name)}">${h(t)}</a>${busy ? `<span class="muted pf-busy">${h(j.status_text)}</span>` : `
        <button type="button" class="linkish" data-move="${h(j.id)}" data-title="${h(t)}" data-from="${h(p.id)}">Move</button>
        <button type="button" class="linkish" data-unlink="${h(j.id)}" aria-label="Remove ${h(t)} from this project">Remove</button>`}</li>`;
    };
    box.innerHTML = p.builtin
      ? `<p class="muted">“All files” looks at everything in your inbox. A project keeps a piece of work apart: its own files, and chats that only look at those files.</p>
         <button class="btn sm primary" type="button" id="ws-newp"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>New project</button>
         ${proj.list.length > 1 ? `<p class="muted">Your projects: ${proj.list.filter((x) => !x.builtin).map((x) => `<button type="button" class="linkish" data-gop="${h(x.id)}">${h(x.name)}</button>`).join(", ")}</p>` : ""}
         <label class="ws-temp"><input type="checkbox" id="ws-keep"${p.keep_history ? " checked" : ""}> Save new chats here</label>
         <div class="row"><button class="btn sm" type="button" id="ws-clear">Delete all chats</button></div>`
      : `<p class="pf-h">Files in this project <span class="ws-count">${files.length || ""}</span></p>
         ${files.length ? `<ul class="pf-list">${files.map(fileRow).join("")}</ul>` : `<p class="muted">No files yet. Add some from your inbox, or drop new files on the chat.</p>`}
         <button class="btn sm" type="button" id="ws-addf"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>Add files from your inbox</button>
         <p class="muted">Removing a file only takes it out of the project. It stays in your inbox with its results.</p>
         <p class="pf-h">Settings</p>
         <p class="muted">Folder: <span class="mono">${h((app.state.settings.inbox_label || app.state.settings.inbox) + "/" + p.folder)}</span></p>
         <label class="ws-temp"><input type="checkbox" id="ws-keep"${p.keep_history ? " checked" : ""}> Save new chats in this project</label>
         <p class="muted">Chats are kept on this computer only. Turn this off to make every new chat temporary.</p>
         <div class="row">
           <button class="btn sm" type="button" id="ws-clear">Delete all chats</button>
           <button class="btn sm ghost" type="button" id="ws-rename">Rename</button><button class="btn sm danger" type="button" id="ws-delp">Remove project</button>
         </div>`;
    $("#ws-newp")?.addEventListener("click", async () => { if (await newProject()) render(); });
    $$("[data-gop]", box).forEach((b) => b.addEventListener("click", () => { setProject(b.dataset.gop); proj.justMade = b.dataset.gop; render(); }));
    bindStopButtons(box, () => { drawProjectSettings(); drawWork(); });
    $$("[data-unlink]", box).forEach((b) => b.addEventListener("click", (e) => {
      e.preventDefault();
      armConfirm(b, "Remove it?", async () => {
        b.disabled = true;
        try { await api(`/jobs/${enc(b.dataset.unlink)}/move`, { method: "POST", body: { project: "all" } }); toast("Removed from the project. The file is still in your inbox."); }
        catch (err) { toast(err.message); }
        drawProjectSettings(); drawWork();
      });
    }));
    $("#ws-addf")?.addEventListener("click", async () => {
      const ids = await pickFiles(p);
      if (!ids.length) return;
      let ok = 0;
      for (const id of ids) {
        try { await api(`/jobs/${enc(id)}/move`, { method: "POST", body: { project: p.id } }); ok++; } catch (err) { toast(err.message); }
      }
      if (ok) toast(`Added ${ok} file${ok > 1 ? "s" : ""} to “${p.name}”.`);
      drawProjectSettings(); drawWork();
    });
    $("#ws-keep").addEventListener("change", async (e) => {
      try { await api(`/projects/${enc(p.id)}`, { method: "POST", body: { keep_history: e.target.checked } }); await loadProjects(); toast(e.target.checked ? "New chats will be saved." : "New chats won't be saved."); }
      catch (err) { toast(err.message); }
      drawChats();
    });
    $("#ws-clear").addEventListener("click", async (e) => {
      const b = e.target;
      if (b.dataset.sure !== "1") { b.dataset.sure = "1"; b.textContent = "Click again to delete all chats"; return; }
      try { const r = await api(`/projects/${enc(p.id)}/chats`, { method: "DELETE" }); toast(`Deleted ${r.deleted} chat(s).`); } catch (err) { toast(err.message); }
      newChatState(); drawThread(); drawChats(); drawProjectSettings();
    });
    $("#ws-rename")?.addEventListener("click", async () => {
      const name = await askText("Rename project", "", "Rename", p.name);
      if (!name) return;
      try { await api(`/projects/${enc(p.id)}`, { method: "POST", body: { name } }); await loadProjects(); render(); } catch (err) { toast(err.message); }
    });
    $("#ws-delp")?.addEventListener("click", async (e) => {
      const b = e.target;
      if (b.dataset.sure !== "1") { b.dataset.sure = "1"; b.textContent = "Click again: chats are deleted, files stay"; return; }
      try { await api(`/projects/${enc(p.id)}`, { method: "DELETE" }); setProject("all"); await loadProjects(); toast("Project removed. Its folder and files are still in your inbox."); render(); }
      catch (err) { toast(err.message); }
    });
  }
  // ── projects page: every project at a glance, and one project's files ──────
  async function viewProjects(r) {
    await loadProjects();
    if (r.arg) return viewProject(r.arg);
    let all = [];
    try { all = collapseRepeats(await api("/jobs?limit=500")).map((g) => g.job); } catch { /* offline */ }
    const stats = (pid) => {
      const js = pid === "all" ? all.filter((j) => !j.project || j.project === "all") : all.filter((j) => j.project === pid);
      return { n: js.length, review: js.filter((j) => j.status === "needs_review").length, busy: js.filter((j) => RUNNING.has(j.status)).length,
        last: js.reduce((m, j) => Math.max(m, j.updated_at || j.created_at || 0), 0) };
    };
    const card = (pr) => {
      const st = stats(pr.id);
      const bits = [`${st.n} file${st.n === 1 ? "" : "s"}`, pr.chats ? `${pr.chats} chat${pr.chats === 1 ? "" : "s"}` : "",
        st.review ? `${st.review} waiting for you` : "", st.busy ? `${st.busy} being read` : ""].filter(Boolean).join(" · ");
      return `<li class="pj-card${st.review ? " has-review" : ""}">
          <a class="pj-open" href="#/projects/${enc(pr.id)}"><strong>${h(pr.builtin ? "Not in a project" : pr.name)}</strong>
            <span class="small muted">${h(bits)}</span>
            <span class="small muted">${st.last ? `Last change ${h(ago(st.last))}` : pr.builtin ? "Files in your inbox outside every project" : "No files yet"}</span></a>
          <div class="pj-acts">
            <button type="button" class="linkish" data-pj-ask="${h(pr.id)}">Chat</button>
            <button type="button" class="linkish" data-pj-inbox="${h(pr.id)}">Inbox</button>
          </div></li>`;
    };
    const mine = proj.list.filter((x) => !x.builtin), loose = proj.list.find((x) => x.builtin);
    main.innerHTML = `
      <div class="row pj-head"><h1>Projects</h1><button class="btn primary" type="button" id="pj-new"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>New project</button></div>
      <p class="lede">A project keeps a piece of work together: its own files, its chats, and answers that only look at those files.</p>
      ${mine.length ? `<ul class="pj-grid">${mine.map(card).join("")}</ul>` : `<div class="card"><p>No projects yet. Make one for a piece of work, for example “Pump redesign” or “Seabird papers”, then add files from your inbox.</p></div>`}
      ${loose ? `<h2>Everything else</h2><ul class="pj-grid">${card(loose)}</ul>` : ""}`;
    $("#pj-new").addEventListener("click", async () => { const pr = await newProject(); if (pr) location.hash = `#/projects/${enc(pr.id)}`; });
    $$("[data-pj-ask]").forEach((b) => b.addEventListener("click", () => { setProject(b.dataset.pjAsk); location.hash = "#/ask"; }));
    $$("[data-pj-inbox]").forEach((b) => b.addEventListener("click", () => { setProject(b.dataset.pjInbox); location.hash = "#/inbox"; }));
  }
  async function viewProject(pid) {
    const pr = proj.list.find((x) => x.id === pid);
    if (!pr) { main.innerHTML = `<p><a href="#/projects">← Projects</a></p><div class="card"><p>This project no longer exists.</p></div>`; return; }
    let files = [];
    try {
      const js = await api(`/jobs?limit=500${pr.builtin ? "" : `&project=${enc(pr.id)}`}`);
      files = collapseRepeats(pr.builtin ? js.filter((j) => !j.project || j.project === "all") : js).map((g) => g.job);
    } catch { /* offline */ }
    const name = pr.builtin ? "Not in a project" : pr.name;
    const row = (j) => {
      const t = docTitle(j.name, j.doc && j.doc.title), busy = RUNNING.has(j.status);
      return `<li class="pj-file"><a href="#/job/${enc(j.id)}" title="${h(j.name)}"><strong>${h(t)}</strong>
          <span class="small muted">${h(j.status_text || j.status)} · ${h(ago(j.updated_at || j.created_at))}</span></a>
          ${busy ? "" : `<span class="pj-facts"><button type="button" class="linkish" data-move="${h(j.id)}" data-title="${h(t)}">Move</button>
          ${pr.builtin ? "" : `<button type="button" class="linkish" data-unlink="${h(j.id)}" aria-label="Remove ${h(t)} from this project">Remove</button>`}</span>`}</li>`;
    };
    main.innerHTML = `
      <p class="small"><a href="#/projects">← Projects</a></p>
      <div class="row pj-head"><h1>${h(name)}</h1>
        <div class="row"><button class="btn primary" type="button" id="pj-chat">Chat about it</button>${pr.builtin ? "" : `<button class="btn" type="button" id="pj-dash" title="Free check first: what the files are, whether they belong together and what a dashboard would cost.">${DASH_ICON}Build dashboard</button>`}<button class="btn" type="button" id="pj-inbox">Show in Inbox</button></div></div>
      <p class="lede">${pr.builtin ? "Files in your inbox that are not in any project." : `Folder: <span class="mono">${h((app.state.settings.inbox_label || app.state.settings.inbox) + "/" + pr.folder)}</span>`}</p>
      <div class="pj-notes" id="pj-notes"></div>
      <h2>Files <span class="st-count">${files.length || ""}</span></h2>
      <div class="card">${files.length ? `<ul class="pj-files">${files.map(row).join("")}</ul>` : `<p class="muted">No files yet.</p>`}
        ${pr.builtin ? "" : `<button class="pj-add" type="button" id="pj-add"><span class="pj-plus"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg></span>
          <span><strong>Add files from your inbox</strong><small>Pick files Studio has already read. They move into this project's folder.</small></span></button>
        <p class="small muted">Removing a file only takes it out of the project. It stays in your inbox with its results.</p>`}</div>
      ${pr.builtin ? "" : `<h2>Settings</h2>
      <div class="card stack">
        <label class="small"><input type="checkbox" id="pj-keep"${pr.keep_history ? " checked" : ""}> Save new chats in this project</label>
        <div class="row"><button class="btn sm ghost" type="button" id="pj-rename">Rename</button><button class="btn sm danger" type="button" id="pj-del">Remove project</button></div>
        <p class="small muted">Removing a project deletes its chats. Its folder and files stay in your inbox.</p>
      </div>`}`;
    drawProjectNotes($("#pj-notes"), pr);
    const again = () => viewProject(pid);
    $("#pj-chat").addEventListener("click", () => { setProject(pid); location.hash = "#/ask"; });
    $("#pj-inbox").addEventListener("click", () => { setProject(pid); location.hash = "#/inbox"; });
    $("#pj-dash")?.addEventListener("click", () => dashboardCheck(pr));
    $$("[data-move]").forEach((b) => b.addEventListener("click", async () => { if (await moveJob(b.dataset.move, b.dataset.title, pid)) { await loadProjects(); again(); } }));
    $$("[data-unlink]").forEach((b) => b.addEventListener("click", () => armConfirm(b, "Remove it?", async () => {
      try { await api(`/jobs/${enc(b.dataset.unlink)}/move`, { method: "POST", body: { project: "all" } }); toast("Removed from the project. The file is still in your inbox."); }
      catch (err) { toast(err.message); }
      again();
    })));
    $("#pj-add")?.addEventListener("click", async () => {
      const ids = await pickFiles(pr);
      let ok = 0;
      for (const id of ids) { try { await api(`/jobs/${enc(id)}/move`, { method: "POST", body: { project: pr.id } }); ok++; } catch (err) { toast(err.message); } }
      if (ok) toast(`Added ${ok} file${ok > 1 ? "s" : ""} to “${pr.name}”.`);
      again();
    });
    $("#pj-keep")?.addEventListener("change", async (e) => {
      try { await api(`/projects/${enc(pid)}`, { method: "POST", body: { keep_history: e.target.checked } }); await loadProjects(); toast(e.target.checked ? "New chats will be saved." : "New chats won't be saved."); }
      catch (err) { toast(err.message); }
    });
    $("#pj-rename")?.addEventListener("click", async () => {
      const nm = await askText("Rename project", "", "Rename", pr.name);
      if (!nm) return;
      try { await api(`/projects/${enc(pid)}`, { method: "POST", body: { name: nm } }); await loadProjects(); again(); } catch (err) { toast(err.message); }
    });
    $("#pj-del")?.addEventListener("click", (e) => armConfirm(e.currentTarget, "Click again: chats are deleted, files stay", async () => {
      try { await api(`/projects/${enc(pid)}`, { method: "DELETE" }); if (proj.id === pid) setProject("all"); await loadProjects(); toast("Project removed. Its folder and files are still in your inbox."); location.hash = "#/projects"; }
      catch (err) { toast(err.message); }
    }));
  }
  /* "Build dashboard", the free first step: inventory, relatedness and price check. Calls no model.
     The paid preview and full run come next; until then the dialog says so instead of offering them. */
  const DASH_ICON = `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="3.5" width="7" height="9" rx="1.5"/><rect x="13.5" y="3.5" width="7" height="5" rx="1.5"/><rect x="13.5" y="11.5" width="7" height="9" rx="1.5"/><rect x="3.5" y="15.5" width="7" height="5" rx="1.5"/></svg>`;
  async function dashboardCheck(pr) {
    let r;
    try { r = await api(`/projects/${enc(pr.id)}/dashboard`); } catch (e) { toast(e.message); return; }
    const usd = (v) => (v == null ? "unknown" : v < 0.01 ? "under 1 cent" : `~$${v.toFixed(2)}`);
    const cost = r.price || {}, sp = r.spend || {}, rel = r.related || {};
    const KIND = { drawing: "drawing", pdf: "PDF", word: "text document", spreadsheet: "spreadsheet", csv: "CSV", text: "text file" };
    const kindLine = (f) => [KIND[f.kind] || f.kind, f.pages ? `${f.pages} page${f.pages > 1 ? "s" : ""}` : "", f.rows ? `${f.rows.toLocaleString()} rows` : "", f.series.length ? "time series" : ""].filter(Boolean).join(" · ");
    const groups = rel.groups || [];
    const showGroups = ["separate", "mostly"].includes(rel.verdict) && groups.length > 1;
    const head = { separate: "These files are not related", mostly: "Mostly related", related: "These files belong together", single: "One file" }[rel.verdict] || "";
    const tier = (on, name, text, v) => `<div class="dsh-tier${on ? " on" : ""}"><i aria-hidden="true"></i><div><b>${name}</b><span>${text}</span></div><span class="dsh-usd">${usd(v)}</span></div>`;
    const after = sp.after_preview ?? sp.spent ?? 0;
    const pct = sp.cap ? Math.min(100, Math.round((after / sp.cap) * 100)) : 0;
    const waitNote = r.waiting.length ? `<p class="small muted">Not counted yet: ${r.waiting.map((w) => h(w.name)).join(", ")} (still being read or waiting for your review).</p>` : "";
    const body = !r.files.length
      ? `<p>${h(r.ready)}</p>${waitNote}`
      : `<p>${h(r.summary)}</p>${waitNote}
        <div class="dsh-rel ${h(rel.verdict)}"><b>${head}</b><p class="small">${h(rel.summary)}</p>
          ${showGroups ? `<div class="dsh-groups">${groups.map((g) => `<div><b>${h(g.label)}</b><small>${g.files.length} file${g.files.length > 1 ? "s" : ""}${g.shares.length ? ` · ${h(g.shares.slice(0, 2).join(", "))}` : ""}</small></div>`).join("")}</div>` : ""}</div>
        <details class="small"><summary>What Studio found in each file</summary><ul class="dsh-files">${r.files.map((f) => `<li><strong>${h(f.title || f.name)}</strong><span class="muted">${h(kindLine(f))}</span></li>`).join("")}</ul></details>
        ${cost.can ? `${tier(true, "Preview first", "Reads the start of each file for a rough first pass and a sketch layout, marked Preview. About 15% of the full price, never over $1.", cost.preview_usd)}
          ${tier(false, "Full dashboard", `Every page${r.files.some((f) => f.kind === "drawing") ? ", drawings with your reading model" : ""}, every number traced to its page or cell.`, cost.full_usd)}
          <p class="small muted">${cost.local ? "Your model runs on this computer, so there is nothing to pay." : `Priced with ${h(cost.model)}${cost.eyes_model && cost.eyes_model !== cost.model ? ` and ${h(cost.eyes_model)} for drawings` : ""}. A rough estimate.`}</p>
          ${sp.cap ? `<div class="small">This month <b>$${(sp.spent || 0).toFixed(2)}</b> of your <b>$${sp.cap.toFixed(2)}</b> cap. After the preview: $${after.toFixed(2)}.${sp.fits_full ? "" : " The full run would pass your cap, so only the preview would be offered."}</div><div class="dsh-meter" aria-hidden="true"><i class="w${Math.round(pct / 5) * 5}"></i></div>` : ""}`
          : `<p class="small">${h(cost.reason || "")}</p>`}
        ${r.series.length ? `<p class="small">Forecast included: ${h(r.series.map((x) => `${x.file} (${x.frequency}, ${x.periods} periods)`).join("; "))}. It runs on this computer, so it costs nothing.</p>` : ""}`;
    await openSheet(`<h2 id="sheet-h">Build a dashboard for “${h(pr.name)}”?</h2>
      <p class="small muted dsh-free">Free check: Studio used what it had already read. No model was asked and nothing was spent.</p>
      ${body}
      ${r.files.length ? `<p class="small dsh-next"><b>${h(r.ready)}</b> Building it with a model is the next step and is not switched on yet.</p>` : ""}
      <div class="row"><span class="spacer"></span><button class="btn ghost" type="button" data-x>Close</button>${r.files.length && cost.can ? `<button class="btn primary" type="button" disabled title="Coming in the next update">Run preview · ${usd(cost.preview_usd)}</button>` : ""}</div>`, null, (d) => {
      $("form", d).classList.add("dsh-sheet");
      $("form", d).addEventListener("submit", (e) => e.preventDefault());
      $("[data-x]", d).focus({ preventScroll: true });
    });
  }
  /* Choose files from the inbox (or other projects) to add to this project. Resolves to job ids. */
  async function pickFiles(p) {
    let jobs = [];
    try { jobs = collapseRepeats(await api("/jobs?limit=300")).map((g) => g.job).filter((j) => j.project !== p.id && !RUNNING.has(j.status)); } catch (e) { toast(e.message); return []; }
    const pname = (id) => { const x = proj.list.find((q) => q.id === id); return !x || x.builtin ? "" : x.name; };
    return openSheet(`<h2 id="sheet-h">Add files to “${h(p.name)}”</h2>
          <p class="small muted">The files you pick move into this project. Nothing is copied or deleted, and their results stay.</p>
          ${jobs.length ? `<input type="search" placeholder="Find a file" aria-label="Find a file" id="pf-q">
            <ul class="mv-list pf-pick">${jobs.map((j) => `<li><label class="mv-opt"><input type="checkbox" value="${h(j.id)}"><span>${h(docTitle(j.name, j.doc && j.doc.title))}<small>${h([pname(j.project) && "In " + pname(j.project), ago(j.updated_at)].filter(Boolean).join(" · "))}</small></span></label></li>`).join("")}</ul>`
            : `<p class="muted">Every file is already in this project, or still being worked on. Drop new files on the chat to add them.</p>`}
          <div class="row"><button class="btn primary" type="submit" disabled>Add to project</button><button class="btn ghost" type="button" data-x>Cancel</button></div>`, [], (d, done) => {
      const ok = $("[type=submit]", d);
      const picked = () => $$("input[type=checkbox]:checked", d).map((c) => c.value);
      d.addEventListener("change", () => { const n = picked().length; ok.disabled = !n; ok.textContent = n > 1 ? `Add ${n} files` : "Add to project"; });
      $("#pf-q", d)?.addEventListener("input", (e) => { const q = e.target.value.toLowerCase(); $$(".pf-pick li", d).forEach((li) => { li.hidden = !li.textContent.toLowerCase().includes(q); }); });
      $("form", d).addEventListener("submit", (e) => { e.preventDefault(); done(picked()); });
      ($("#pf-q", d) || ok).focus();
    });
  }

  /* The work in this project, as a list of slim threads with live progress. */
  const STAGE = { stopping: 95, cancelled: 100, queued: 5, extracting: 20, checking: 40, planning: 45, thinking: 60, forecasting: 70, needs_review: 75, publishing: 90, done: 100, failed: 100, rejected: 100, skipped: 100 };
  const wsOpen = new Set();
  async function drawWork(opts = {}) {
    const box = $("#ws-jobs");
    if (!box) return;
    let jobs;
    try { jobs = await api(`/jobs?limit=60&project=${enc(proj.id)}`); } catch { return; }
    if (!box.isConnected) return;
    jobs = collapseRepeats(jobs).map((g) => g.job);
    if (!opts.activeOnly) wsJobs = jobs;
    const running = jobs.filter((j) => RUNNING.has(j.status) || j.status === "needs_review");
    if (opts.activeOnly) jobs = jobs.filter((j) => RUNNING.has(j.status));  // reviews are already listed on the left
    $("#ws-count").textContent = opts.activeOnly ? (jobs.length || "") : running.length ? `${running.length} active` : jobs.length ? `${jobs.length}` : "";
    box.closest(".ibx")?.classList.toggle("quiet", !!opts.activeOnly && !jobs.length);
    if (!jobs.length) {
      box.innerHTML = opts.activeOnly
        ? `<li class="small muted ws-none">Nothing is being processed right now. Drop a file and you can follow each step here while the agent works.</li>`
        : `<li class="small muted ws-none">Nothing processed here yet. Drop files on the chat or use the clip, and each one appears here as it is worked on.</li>`;
      return;
    }
    jobs.sort((a, b) => (b.status === "needs_review") - (a.status === "needs_review") || RUNNING.has(b.status) - RUNNING.has(a.status) || b.created_at - a.created_at);
    const html = await Promise.all(jobs.slice(0, 30).map(async (j) => {
      const dot = RUNNING.has(j.status) ? "running" : j.status;
      const pct = STAGE[j.status] ?? 50;
      const c = j.counts || {};
      const sev = [["critical", "critical"], ["major", "major"]].filter(([k]) => c[k]).map(([k]) => `<span class="sev ${k}">${c[k]} ${k}</span>`).join("");
      let detail = "";
      if (wsOpen.has(j.id)) {
        let evs = [];
        try { evs = await api(`/jobs/${enc(j.id)}/events?after=0`); } catch { /* ignore */ }
        detail = `<ol class="ws-evs">${evs.filter((e) => !["step", "recipe"].includes(e.kind)).slice(-5).map((e) => `<li><time>${h(clock(e.ts))}</time> ${h(e.title)}</li>`).join("")}</ol>
          <div class="ws-jacts"><a class="btn sm${j.status === "needs_review" ? " primary" : ""}" href="#/job/${enc(j.id)}">${j.status === "needs_review" ? "Review now" : "Open"}</a>${RUNNING.has(j.status) ? "" : `<button type="button" class="btn sm ghost" data-move="${h(j.id)}" data-title="${h(docTitle(j.name, j.doc && j.doc.title))}" data-from="${h(j.project || "all")}">Move to project</button>`}</div>`;
      }
      const ask = askable(j) && !opts.activeOnly;
      return `<li class="ws-job${j.status === "needs_review" ? " attention" : ""}${wsOpen.has(j.id) ? " open" : ""}${ask ? " askable" : ""}"${ask ? ` draggable="true" data-dragjob="${h(j.id)}" title="Drag onto the chat to ask about it"` : ""}>
        <button type="button" class="ws-jhead" data-wsj="${h(j.id)}" aria-expanded="${wsOpen.has(j.id)}">
          <span class="dot ${h(dot)}" aria-hidden="true"></span>
          <span class="ws-jname">${h(docTitle(j.name, j.doc && j.doc.title))}</span>
          <span class="ws-jtime">${h(ago(j.updated_at))}</span>
          <span class="ws-jstat">${h(j.status_text)}${sev ? " " + sev : ""}</span>
          <span class="ws-bar" aria-hidden="true"><i class="w${Math.round(pct / 5) * 5}"></i></span>
        </button>${canStop(j.status) ? `<button class="ws-stop" type="button" data-stop="${h(j.id)}" title="Stop processing this file">Stop</button>` : ""}${ask ? `<button type="button" class="ws-ask" data-wsask="${h(j.id)}" aria-label="Ask about ${h(docTitle(j.name, j.doc && j.doc.title))}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5h14v10H9l-4 4z"/></svg>Ask</button>` : ""}${detail}</li>`;
    }));
    if (!box.isConnected) return;
    box.innerHTML = html.join("");
    $$("[data-wsask]", box).forEach((b) => b.addEventListener("click", () => {
      if (route().name === "ask") setFocus(b.dataset.wsask); else location.hash = `#/ask?job=${enc(b.dataset.wsask)}`;
    }));
    $$("[data-dragjob]", box).forEach((li) => li.addEventListener("dragstart", (e) => {
      e.dataTransfer.setData("application/x-m2lab-job", li.dataset.dragjob);
      e.dataTransfer.setData("text/plain", $(".ws-jname", li).textContent);
      e.dataTransfer.effectAllowed = "link";
    }));
    $$("[data-wsj]", box).forEach((b) => b.addEventListener("click", () => {
      const id = b.dataset.wsj;
      wsOpen.has(id) ? wsOpen.delete(id) : wsOpen.add(id);
      drawWork(opts);
    }));
    bindStopButtons(box, () => { drawWork(opts); drawProjectSettings(); });
  }

  function drawThread() {
    const t = $("#thread");
    if (!t) return;
    if (!chat.turns.length && chat.focus) {
      const f = chat.focus;
      t.innerHTML = `<div class="hello"><h1>${h(f.name)}</h1>
        <p class="muted">Answers use only this file and point to the page they came from. Remove it above the box to ask all your files.</p>
        <div class="suggest">${["Summarise this document in five points", "What are the main conclusions?", "Which methods and data does it use?"].map((s2) => `<button class="chip" type="button" data-ask="${h(s2)}">${h(s2)}</button>`).join("")}</div></div>`;
      return;
    }
    if (!chat.turns.length) {
      const g = app.state.graph.nodes || {};
      const n = Object.values(g).reduce((a, b) => a + b, 0);
      const p = curProject();
      t.innerHTML = `<div class="hello"><h1>${p.builtin ? "Ask your files" : h(p.name)}</h1>
        <p class="muted">${p.builtin ? (n ? `Answers come from ${n} things linked in your knowledge graph and the text of processed files, with sources.` : "Process a few files first, then ask anything about them.")
          : "Answers use only this project's files. Drop files here to add them."}
          ${chat.saved ? "" : " <strong>This chat is temporary:</strong> nothing is saved."}</p>
        <div class="suggest">${["Which files have critical issues?", "What parts are used in the pump assembly?", "Which drawings reference ISO 2768?"].map((s) => `<button class="chip" type="button" data-ask="${h(s)}">${h(s)}</button>`).join("")}</div></div>`;
      return;
    }
    t.innerHTML = chat.turns.map((x, i) => x.role === "user"
      ? `<div class="msg user">${h(x.text)}</div>`
      : `<div class="msg bot md ans" data-turn="${i}">${x.job ? `<p class="ans-about"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 3h7l5 5v13H7z M14 3v5h5"/></svg>${h(jobDoc(x.job.data.job, x.job.data.result).title)}</p>` : ""}
          ${answerHtml(x, x.job)}
          ${!x.pending && (x.suggestions || []).length ? `<div class="next">${x.suggestions.map((s) => `<button class="chip" type="button" data-ask="${h(s)}">${h(s)}</button>`).join("")}</div>` : ""}
        </div>`).join("");
    window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" });
  }
  async function send(text) {
    text = (text || "").trim();
    if (!text) return;
    $("#q").value = "";
    if (!chat.id) {
      try { const c = await api(`/projects/${enc(proj.id)}/chats`, { method: "POST", body: { saved: chat.saved } }); chat.id = c.id; } catch { /* ask anyway */ }
    }
    chat.turns.push({ role: "user", text });
    const focus = chat.focus;
    const bot = { role: "bot", pending: true, job: focus ? focus.js : null };
    chat.turns.push(bot);
    drawThread();
    if (focus) {
      try {
        const r = await api(`/jobs/${enc(focus.id)}/ask`, { method: "POST", body: { question: text, history: chat.history.slice(-6), chat_id: chat.id } });
        Object.assign(bot, { pending: false, text: r.answer, sources: r.sources, note: r.mode === "offline" ? "No model is connected, so these are the matching passages, not a written answer." : r.note || "" });
        chat.history.push({ role: "user", content: text }, { role: "assistant", content: r.answer, via: r.via });
      } catch (e) { Object.assign(bot, { pending: false, text: e.message }); }
      drawThread(); drawChats(); announce("Answer ready");
      return;
    }
    try {
      const r = await api("/ask", { method: "POST", body: { question: text, project: proj.id, chat_id: chat.id, history: chat.saved ? [] : chat.history } });
      Object.assign(bot, { pending: false, text: r.answer || "No answer came back from the model. Try again, or pick another model in Settings.", sources: r.sources, suggestions: r.suggestions, graph: r.graph, q: text, note: r.mode === "offline" ? "No model connected: these are the matching facts, not a summary." : r.note || "" });
      chat.history.push({ role: "user", content: text }, { role: "assistant", content: r.answer, via: r.via });
    } catch (e) {
      Object.assign(bot, { pending: false, text: e.message });
    }
    drawThread();
    drawChats();
    announce("Answer ready");
  }
  // In-page ask chips (when already on #/ask) should not navigate away.
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest("[data-ask]");
    if (a && route().name === "ask") { ev.stopImmediatePropagation(); send(a.dataset.ask); }
  }, true);

  // ── graph ─────────────────────────────────────────────────────────────────
  /* Kinds of thing in the graph: a colour, a plural name for the filter chips, and a one-letter mark. */
  const KINDS = {
    project: ["#c9861f", "Projects", "P"], document: ["#3d7a3d", "Documents", "D"], file: ["#6e6c66", "Files", "F"],
    person: ["#2f6f9f", "People", "@"], journal: ["#5b6b2f", "Journals", "J"], section: ["#8a7a5a", "Sections", "§"],
    figure: ["#1f8a8a", "Figures", "▣"], table: ["#7a6a12", "Tables", "▦"], formula: ["#8a4f9e", "Formulas", "∑"],
    reference: ["#a0567a", "References", "R"], concept: ["#5f7f6a", "Concepts", "•"], drawing: ["#b8641f", "Drawings", "⌗"],
    part: ["#c27a3a", "Parts", "◆"], revision: ["#8a4f9e", "Revisions", "r"], material: ["#7a6a12", "Materials", "m"],
    standard: ["#2f5f8f", "Standards", "S"], assembly: ["#b8641f", "Assemblies", "A"], supplier: ["#6e6c66", "Suppliers", "$"],
    claim: ["#b5446e", "Claims", "!"], number: ["#2b7a8c", "Key numbers", "#"],
  };
  const colorOf = (t) => (KINDS[t] || ["#888"])[0];
  const kindName = (t) => (KINDS[t] || [0, t[0].toUpperCase() + t.slice(1) + "s"])[1];
  /* "Cold case: The death… · Figure 5" is unique in the graph; people only need "Figure 5". */
  const nodeName = (n) => (/^(figure|table|formula)$/.test(n.type) && String(n.label).includes(" · ") ? String(n.label).split(" · ").pop() : String(n.label));
  const HUBS = new Set(["project", "document", "drawing"]);

  /* ── graph look: Glow (force-graph, MIT), served from this computer ── */
  const LIGHT = {
    project: "#e08a00", document: "#1fa55a", file: "#7a8191", person: "#1d8fd8", journal: "#7d9a12", section: "#b08a3e",
    figure: "#0fb3a6", table: "#c9a400", formula: "#8b4fe0", reference: "#e0457f", concept: "#3fa572", drawing: "#e0701a",
    part: "#e08f3a", revision: "#8b4fe0", material: "#c9a400", standard: "#3a72d8", assembly: "#e0701a", supplier: "#7a8191",
    claim: "#d6336c", number: "#1597b0",
  };
  // brighter hues that glow on the dark theme
  const GLOW = {
    project: "#ffb547", document: "#5ee08a", file: "#a8b0bf", person: "#5cc8ff", journal: "#c6e06a", section: "#e8c98a",
    figure: "#3ff0e0", table: "#f0d24a", formula: "#c58cff", reference: "#ff7ab8", concept: "#8fe0b0", drawing: "#ff9d4a",
    part: "#ffb86b", revision: "#c58cff", material: "#f0d24a", standard: "#6fa8ff", assembly: "#ff9d4a", supplier: "#a8b0bf",
    claim: "#ff6fa3", number: "#4fd8f0",
  };
  const isDark = () => document.documentElement.dataset.theme === "dark";
  const col = (t) => (isDark() ? GLOW[t] || "#cfd6e4" : LIGHT[t] || "#7a8191");
  const _scripts = {};
  const loadScript = (src) => _scripts[src] || (_scripts[src] = new Promise((ok, fail) => {
    const s = document.createElement("script");
    s.src = src; s.onload = ok; s.onerror = () => { delete _scripts[src]; fail(new Error("Could not load the graph view. Reload the page.")); };
    document.head.appendChild(s);
  }));
  const VENDOR = "/static/studio/vendor/";
  /* A gentle pull to the middle, so small separate clusters stay near the rest instead of drifting off. */
  const gravity = (k) => {
    let nodes = [];
    const f = (alpha) => nodes.forEach((n) => { n.vx -= n.x * k * alpha; n.vy -= n.y * k * alpha; });
    f.initialize = (ns) => { nodes = ns; };
    return f;
  };
  /* When a job read its file: job ids start with the date and time (20261212-190937-…). */
  const jobTime = (id) => { const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})/.exec(id || ""); return m ? new Date(+m[1], m[2] - 1, +m[3], +m[4], +m[5], +m[6]).getTime() : null; };
  const _thumbs = {};
  const thumbImg = (src) => {
    if (!_thumbs[src]) { const im = new Image(); im.src = src; _thumbs[src] = im; }
    const im = _thumbs[src];
    return im.complete && im.naturalWidth ? im : null;
  };

  /* Filtering, the timeline, the side panel, "How is it connected to…", and clean-up. */
  function lookModel(data, scope, ui) {
    const all = data.nodes.map((n) => ({ ...n }));
    const byId = Object.fromEntries(all.map((n) => [n.id, n]));
    const allLinks = data.edges.filter((e) => byId[e.src] && byId[e.dst]).map((e) => ({ source: e.src, target: e.dst, rel: e.rel, t: jobTime(e.job_id) }));
    // a thing appears when the first file that mentions it was read
    allLinks.forEach((l) => { [l.source, l.target].forEach((id) => { const n = byId[id]; if (l.t && (!n.t || l.t < n.t)) n.t = l.t; }); });
    const m = { byId, all, allLinks, focus: null, path: null, linking: null, near: new Set(), hot: !!ui.hot };
    const lid = (x) => (x && x.id) || x;
    m.view = () => {
      const keep = all.filter((n) => !scope.hidden.has(n.type) && (!scope.until || !n.t || n.t <= scope.until));
      const ok = new Set(keep.map((n) => n.id));
      const links = allLinks.filter((l) => ok.has(lid(l.source)) && ok.has(lid(l.target)) && (!scope.until || !l.t || l.t <= scope.until));
      const deg = {};
      links.forEach((l) => { const a = lid(l.source), b = lid(l.target); deg[a] = (deg[a] || 0) + 1; deg[b] = (deg[b] || 0) + 1; });
      keep.forEach((n) => { n.deg = deg[n.id] || 0; });
      if (ui.stat) ui.stat.textContent = keep.length ? `${keep.length} things · ${links.length} links` : "";
      return { nodes: keep, links };
    };
    m.setFocus = (n, links) => {
      m.focus = n; m.near = new Set();
      if (m.path) { m.path.forEach((id) => m.near.add(id)); return; }
      if (!n) return;
      m.near.add(n.id);
      links.forEach((l) => { if (lid(l.source) === n.id) m.near.add(lid(l.target)); if (lid(l.target) === n.id) m.near.add(lid(l.source)); });
    };
    m.onPath = (l) => m.path && m.path.includes(lid(l.source)) && m.path.includes(lid(l.target)) && Math.abs(m.path.indexOf(lid(l.source)) - m.path.indexOf(lid(l.target))) === 1;
    m.lit = (l) => (m.path ? m.onPath(l) : m.focus ? lid(l.source) === m.focus.id || lid(l.target) === m.focus.id : m.hot);
    m.connect = (a, b) => {
      const adj = {};
      allLinks.forEach((l) => { const s = lid(l.source), t = lid(l.target); (adj[s] = adj[s] || []).push(t); (adj[t] = adj[t] || []).push(s); });
      const prev = { [a.id]: null }, q = [a.id];
      while (q.length && !(b.id in prev)) { const c = q.shift(); (adj[c] || []).forEach((d) => { if (!(d in prev)) { prev[d] = c; q.push(d); } }); }
      m.linking = null;
      const hint = ui.hint;
      hint.hidden = false;
      if (!(b.id in prev)) { m.path = null; hint.textContent = `“${nodeName(a)}” and “${nodeName(b)}” are not connected in this view.`; return null; }
      const ids = [];
      for (let c = b.id; c; c = prev[c]) ids.unshift(c);
      m.path = ids;
      const steps = ids.map((id) => nodeName(byId[id]));
      hint.innerHTML = `${h(steps.join(" → "))} <button type="button" class="linkish" data-ask="${h(`How is ${steps[0]} connected to ${steps[steps.length - 1]}? Explain the link in plain words.`)}">Explain it</button>`;
      if (ui.side) ui.side.hidden = true;
      return ids;
    };
    m.startLink = (n) => {
      m.linking = n;
      ui.hint.hidden = false;
      ui.hint.textContent = `Now click another thing to see how it connects to “${nodeName(n)}”. Press Esc to stop.`;
    };
    m.clear = () => { m.path = null; m.linking = null; if (ui.hint) ui.hint.hidden = true; };
    // stop the animation once the graph leaves the page
    m.watch = (box, destroy) => {
      const t = setInterval(() => { if (!box.isConnected || !box.querySelector(".g-live")) { clearInterval(t); try { destroy(); } catch { /* gone */ } } }, 1000);
      const esc = (e) => { if (!box.isConnected) return document.removeEventListener("keydown", esc); if (e.key === "Escape") m.clear(); };
      document.addEventListener("keydown", esc);
    };
    return m;
  }

  const LAYOUTS = { cloud: null, tree: "td", radial: "radialout" };
  /* A position that is not a number spreads to every dot through the forces and leaves an empty map.
     Put any such dot back near the middle, and let go of pins a tree layout left behind. */
  const finite = (() => {
    let nodes = [];
    const f = () => nodes.forEach((n) => {
      for (const k of ["fx", "fy"]) if (n[k] != null && !Number.isFinite(n[k])) n[k] = undefined;
      if (!Number.isFinite(n.x) || !Number.isFinite(n.y)) { n.x = (Math.random() - 0.5) * 40; n.y = (Math.random() - 0.5) * 40; n.vx = 0; n.vy = 0; }
      if (!Number.isFinite(n.vx)) n.vx = 0;
      if (!Number.isFinite(n.vy)) n.vy = 0;
    });
    f.initialize = (ns) => { nodes = ns; };
    return f;
  })();
  const radiusOf = (n) => Math.sqrt(n.type === "project" ? 260 : HUBS.has(n.type) ? 150 : 22 + (n.deg || 0) * 10);

  /* opts: box (where to draw), mini (a small graph under an Ask answer), hot (light up every link). */
  async function drawGlow(data, scope, opts = {}) {
    await loadScript(VENDOR + "force-graph.min.js");
    const box = opts.box || $("#gbox"), host = document.createElement("div");
    host.className = "g-live";
    box.prepend(host);
    const ui = opts.mini ? { hot: true } : { stat: $("#gstat"), hint: $("#ghint"), side: $("#gside"), hot: opts.hot };
    const m = lookModel(data, scope, ui);
    let v = m.view();
    const dim = (n) => (m.focus || m.path) && !m.near.has(n.id);
    const inLoop = new Set();
    const dark = isDark();
    const ink = dark
      ? { lit: "rgba(255,255,255,0.85)", faint: "rgba(140,160,200,0.08)", line: "rgba(140,170,220,0.22)", arrowLit: "rgba(255,255,255,0.85)", arrowFaint: "rgba(140,160,200,0.1)", arrow: "rgba(140,170,220,0.4)",
          hub: "#ffffff", label: "rgba(220,230,245,0.85)", halo: "rgba(0,0,0,0.9)", ring: "#ffffff", glow: ["cc", "44"] }
      : { lit: "rgba(40,50,70,0.65)", faint: "rgba(60,70,90,0.06)", line: "rgba(70,90,130,0.2)", arrowLit: "rgba(40,50,70,0.75)", arrowFaint: "rgba(60,70,90,0.08)", arrow: "rgba(70,90,130,0.35)",
          hub: "#1d1d1f", label: "rgba(60,62,70,0.9)", halo: "rgba(255,255,255,0.95)", ring: "#1d1d1f", glow: ["55", "22"] };
    const fg = window.ForceGraph()(host)
      .width(box.clientWidth).height(box.clientHeight)
      .backgroundColor("rgba(0,0,0,0)")
      .graphData(v)
      .nodeId("id").nodeLabel(() => "")
      .nodeRelSize(1)
      .nodeVal((n) => radiusOf(n) ** 2)
      .linkColor((l) => (m.lit(l) ? ink.lit : m.focus || m.path ? ink.faint : ink.line))
      .linkWidth((l) => (m.lit(l) ? 1.5 : 0.6))
      .linkCurvature(() => (scope.layout && scope.layout !== "cloud" ? 0 : 0.12))
      .linkDirectionalArrowLength((l) => (m.lit(l) ? 5 : 3))
      .linkDirectionalArrowRelPos(0.96)
      .linkDirectionalArrowColor((l) => (m.lit(l) ? ink.arrowLit : m.focus || m.path ? ink.arrowFaint : ink.arrow))
      .linkDirectionalParticles((l) => (m.lit(l) ? 4 : 1))
      .linkDirectionalParticleWidth((l) => (m.lit(l) ? 3 : 1.6))
      .linkDirectionalParticleSpeed(0.005)
      .linkDirectionalParticleColor((l) => col((m.byId[(l.target && l.target.id) || l.target] || {}).type))
      .d3VelocityDecay(0.3)
      .cooldownTime(6000)
      // a loop (two papers citing each other) has no level in a tree: those few dots float freely instead
      .onDagError((loop) => { (loop || []).forEach((id) => inLoop.add(id)); })
      .dagNodeFilter((n) => !inLoop.has(n.id))
      .nodeCanvasObject((n, ctx, k) => {
        if (!Number.isFinite(n.x) || !Number.isFinite(n.y)) return;  // never let one bad dot blank the whole map
        const r = radiusOf(n);
        const c = col(n.type);
        ctx.globalAlpha = dim(n) ? 0.18 : 1;
        const g = ctx.createRadialGradient(n.x, n.y, r * 0.2, n.x, n.y, r * 2.6);
        g.addColorStop(0, c + ink.glow[0]); g.addColorStop(dark ? 0.35 : 0.4, c + ink.glow[1]); g.addColorStop(1, c + "00");
        ctx.fillStyle = g; ctx.beginPath(); ctx.arc(n.x, n.y, r * 2.6, 0, Math.PI * 2); ctx.fill();
        const img = n.thumb && (k > 1.1 || HUBS.has(n.type) || m.near.has(n.id)) ? thumbImg(n.thumb) : null;
        if (img) {
          // a small picture of the page, in a frame of the kind's colour
          const s = r * (HUBS.has(n.type) ? 2.2 : 2.8), w = img.naturalWidth >= img.naturalHeight ? s : s * img.naturalWidth / img.naturalHeight, hh = img.naturalWidth >= img.naturalHeight ? s * img.naturalHeight / img.naturalWidth : s;
          ctx.save();
          ctx.beginPath(); ctx.roundRect(n.x - w / 2, n.y - hh / 2, w, hh, 2.5); ctx.clip();
          ctx.drawImage(img, n.x - w / 2, n.y - hh / 2, w, hh);
          ctx.restore();
          ctx.strokeStyle = c; ctx.lineWidth = 1.6 / Math.max(1, k / 2); ctx.beginPath(); ctx.roundRect(n.x - w / 2, n.y - hh / 2, w, hh, 2.5); ctx.stroke();
          n._w = w / 2;
        } else {
          ctx.fillStyle = c; ctx.beginPath(); ctx.arc(n.x, n.y, r * 0.75, 0, Math.PI * 2); ctx.fill();
          ctx.fillStyle = "#ffffff"; ctx.globalAlpha *= 0.85; ctx.beginPath(); ctx.arc(n.x - r * 0.2, n.y - r * 0.2, r * 0.25, 0, Math.PI * 2); ctx.fill();
          n._w = r;
        }
        if (n.thumb && !_thumbs[n.thumb] && (HUBS.has(n.type) || k > 0.9)) thumbImg(n.thumb);
        ctx.globalAlpha = dim(n) ? 0.18 : 1;
        if (n === m.focus) { ctx.strokeStyle = ink.ring; ctx.lineWidth = 1.5 / k; ctx.beginPath(); ctx.arc(n.x, n.y, Math.max(r, n._w) * 1.3, 0, Math.PI * 2); ctx.stroke(); }
        const show = HUBS.has(n.type) || m.near.has(n.id) || k > 3.2 || (n.type === "person" && k > 1.4) || (opts.mini && k > 2.6);
        if (show && !dim(n)) {
          const fs = (HUBS.has(n.type) ? 13 : 11) / k, max = HUBS.has(n.type) ? 42 : 28;
          ctx.font = `${HUBS.has(n.type) ? 600 : 400} ${fs}px system-ui, sans-serif`;
          const txt = nodeName(n).slice(0, max) + (nodeName(n).length > max ? "…" : "");
          ctx.fillStyle = HUBS.has(n.type) ? ink.hub : ink.label;
          ctx.shadowColor = ink.halo; ctx.shadowBlur = dark ? 4 : 3;
          ctx.fillText(txt, n.x + Math.max(r, n._w || 0) + 3 / k, n.y + fs / 3);
          ctx.shadowBlur = 0;
        }
        ctx.globalAlpha = 1;
      })
      .nodePointerAreaPaint((n, color, ctx) => { const r = Math.max(radiusOf(n), n._w || 0) + 3; ctx.fillStyle = color; ctx.beginPath(); ctx.arc(n.x, n.y, r, 0, Math.PI * 2); ctx.fill(); })
      .onNodeHover((n) => { host.style.cursor = n ? "pointer" : "grab"; if (!m.focus && !m.path) m.setFocus(n || null, v.links); })
      .onNodeClick((n) => {
        if (opts.onPick) return opts.onPick(n);
        if (m.linking && n.id !== m.linking.id) { m.connect(m.linking, n); m.setFocus(null, v.links); refresh(); fg.zoomToFit(900, 80, (x) => m.near.has(x.id)); return; }
        select(n.id);
      })
      .onBackgroundClick(() => { if (opts.mini) return; m.clear(); m.setFocus(null, v.links); ui.side.hidden = true; refresh(); });
    const forces = () => {
      const tree = !!LAYOUTS[scope.layout || "cloud"];
      fg.dagMode(LAYOUTS[scope.layout || "cloud"]).dagLevelDistance(scope.layout === "radial" ? 80 : 90);
      fg.d3Force("charge").strength((n) => (HUBS.has(n.type) ? (tree ? -120 : -320) : (tree ? -25 : -60))).distanceMax(400);
      fg.d3Force("gravity", tree ? null : gravity(opts.mini ? 0.05 : 0.015));
      fg.d3Force("link").distance((l) => (HUBS.has((l.source || {}).type) && HUBS.has((l.target || {}).type) ? 140 : 45));
      fg.d3Force("finite", finite);
    };
    forces();
    let fitted = false;
    const fitNow = (ms = 800) => fg.zoomToFit(ms, opts.mini ? 20 : 50);
    fg.onEngineStop(() => { if (!fitted) { fitted = true; fitNow(); } });
    setTimeout(() => { if (!fitted) fitNow(); }, 1500);
    const refresh = () => fg.linkDirectionalParticles(fg.linkDirectionalParticles()).nodeCanvasObject(fg.nodeCanvasObject());
    function select(id) {
      m.clear();
      const n = id && m.byId[id];
      if (!n || !v.nodes.includes(n)) return;
      m.setFocus(n, v.links); refresh();
      fg.centerAt(n.x + 60 / Math.max(1, fg.zoom()), n.y, 900); fg.zoom(Math.max(2.4, fg.zoom()), 900);
      showNode(n.id, { focus: () => fg.zoomToFit(900, 80, (x) => m.near.has(x.id)), link: () => m.startLink(n), reload: opts.reload });
    }
    // follow the box when the window or the side bar changes size
    let refit = 0;
    const ro = new ResizeObserver(() => {
      if (!box.clientWidth) return;
      fg.width(box.clientWidth).height(box.clientHeight);
      // the window changed size: bring everything back into view, unless a dot is open
      clearTimeout(refit);
      refit = setTimeout(() => { if (!m.focus && !m.path) fg.zoomToFit(400, opts.mini ? 20 : 50); }, 250);
    });
    ro.observe(box);
    m.watch(box, () => { ro.disconnect(); fg._destructor(); });
    return {
      model: m,
      refilter: () => { v = m.view(); fg.graphData(v); },
      relayout: () => { if (!LAYOUTS[scope.layout || "cloud"]) v.nodes.forEach((n) => { n.fx = undefined; n.fy = undefined; }); forces(); fg.graphData(v = m.view()); fitted = false; fg.d3ReheatSimulation(); setTimeout(() => fitNow(), 1600); },
      fit: () => fitNow(700),
      zoom: (f) => fg.zoom(fg.zoom() * f, 400),
      select,
      picture: () => host.querySelector("canvas"),
    };
  }

  /* The current view as a PNG on white, with a small caption: for slides and reports. */
  function saveGraphPicture(canvas, caption) {
    if (!canvas) return;
    const pad = 24 * (window.devicePixelRatio || 1), out = document.createElement("canvas");
    out.width = canvas.width; out.height = canvas.height + pad * 1.6;
    const ctx = out.getContext("2d");
    ctx.fillStyle = isDark() ? "#05070d" : "#ffffff"; ctx.fillRect(0, 0, out.width, out.height);
    ctx.drawImage(canvas, 0, 0);
    ctx.fillStyle = isDark() ? "#9aa3b2" : "#6e6c66"; ctx.font = `${Math.round(pad * 0.55)}px system-ui, sans-serif`;
    ctx.fillText(caption, pad * 0.7, canvas.height + pad);
    out.toBlob((blob) => {
      if (!blob) return toast("Could not make the picture.");
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `knowledge-graph-${new Date().toISOString().slice(0, 10)}.png`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
      toast("Picture saved to your Downloads.");
    }, "image/png");
  }

  /* "Deepen with AI": say which papers, which model and about what it costs; run only on the person's click. */
  async function deepenDialog(what, done) {
    const box = $("#gdeepbox");
    if (!box) return;
    box.hidden = false;
    box.innerHTML = `<p class="muted small">Working out the cost…</p>`;
    const qs = new URLSearchParams(what.job ? { job: what.job } : { project: what.project || "all" });
    let info;
    try { info = await api(`/graph/deepen?${qs}`); } catch (e) { box.innerHTML = `<p>${h(e.message)}</p><div class="row"><button class="btn sm" type="button" data-x>Close</button></div>`; $("[data-x]", box).onclick = () => { box.hidden = true; }; return; }
    const close = () => { box.hidden = true; };
    const money = (v) => (v == null ? "an unknown amount" : v < 0.01 ? "less than 1 cent" : `about $${v.toFixed(2)}`);
    if (info.run && info.run.running) return watch();
    const titles = info.docs.filter((d) => !d.done).map((d) => d.title);
    let model = info.model;
    if (!info.can) {
      box.innerHTML = `<h3>Deepen with AI</h3><p class="small">${h(info.reason || (info.docs.length ? "Every paper here is already deepened. Its claims, key numbers and concepts are in the graph." : "There is no paper with enough text here yet."))}</p>
        <div class="row"><span class="spacer"></span><button class="btn sm" type="button" data-x>Close</button></div>`;
      $("[data-x]", box).onclick = close;
      return;
    }
    box.innerHTML = `<h3>Deepen with AI</h3>
      <p class="small">Studio reads ${titles.length === 1 ? `“${h(titles[0])}”` : `${titles.length} papers`} once more and adds their key claims, numbers and concepts. Each one is linked to its section, figures and references. It reuses the text Studio already read, so nothing is scanned again.</p>
      <label class="field small">Model
        <select id="gdmodel">${info.models.map((m) => `<option value="${h(m.id)}"${m.id === model ? " selected" : ""}>${h(m.id)} · ${money(m.est_usd)}${m.role === "eyes" ? " (your reading model)" : " (your main model)"}</option>`).join("")}
          ${info.other_models ? `<option value="__other">Another model…</option>` : ""}</select></label>
      <label class="field small" id="gdother" hidden>OpenRouter model id<input type="text" id="gdotherid" placeholder="e.g. google/gemini-2.5-flash" spellcheck="false"></label>
      <p class="small">Cost: <strong id="gdcost">${money(info.est_usd)}</strong>${titles.length > 1 ? " in all" : ""}, counted in your monthly spend. It's saved in your graph, so you only pay once.</p>
      ${titles.length > 1 ? `<details class="small"><summary>Which papers</summary><ul>${titles.slice(0, 30).map((t) => `<li>${h(t)}</li>`).join("")}</ul></details>` : ""}
      <div class="row"><span class="spacer"></span><button class="btn sm ghost" type="button" data-x>Cancel</button><button class="btn sm primary" type="button" data-go>Deepen</button></div>`;
    $("[data-x]", box).onclick = close;
    const price = async (id) => {
      try {
        const p = await api(`/graph/deepen?${qs}&model=${enc(id)}`);
        if (p.model !== id) { $("#gdcost").textContent = "unknown: Studio does not know that model"; $("[data-go]", box).disabled = true; return; }
        model = id; $("#gdcost").textContent = money(p.est_usd); $("[data-go]", box).disabled = false;
      } catch (e) { toast(e.message); }
    };
    $("#gdmodel").onchange = (e) => {
      const other = e.target.value === "__other";
      $("#gdother").hidden = !other;
      if (other) { $("[data-go]", box).disabled = true; $("#gdotherid").focus(); } else price(e.target.value);
    };
    $("#gdotherid").onchange = (e) => price(e.target.value.trim());
    $("[data-go]", box).onclick = async () => {
      try { await api("/graph/deepen", { method: "POST", body: { ...(what.job ? { job: what.job } : { project: what.project || "all" }), model } }); }
      catch (e) { toast(e.message); return; }
      watch();
    };
    function watch() {
      const tick = async () => {
        if (!box.isConnected || box.hidden) return;
        let r;
        try { r = (await api(`/graph/deepen?${qs}`)).run || {}; } catch { r = {}; }
        if (r.running) {
          box.innerHTML = `<h3>Deepening…</h3><p class="small">${r.model ? `With ${h(r.model)}. ` : ""}${r.done} of ${r.total} done${r.current ? `. Now reading “${h(r.current)}”` : ""}.</p><progress max="${r.total || 1}" value="${r.done}"></progress>
            <div class="row"><span class="small muted">${r.stop ? "Stopping after this paper…" : ""}</span><span class="spacer"></span><button class="btn sm ghost" type="button" data-stop ${r.stop ? "disabled" : ""} title="Stop after the paper being read now. What is done stays in your graph.">Stop</button></div>`;
          $("[data-stop]", box).onclick = async () => { try { await api("/graph/deepen", { method: "POST", body: { stop: true } }); } catch (e) { toast(e.message); } };
          setTimeout(tick, 2500);
          return;
        }
        box.innerHTML = `<h3>${r.stopped ? "Stopped" : "Done"}</h3><p class="small">${r.stopped ? `${r.done} of ${r.total} papers read before you stopped. ` : ""}${r.added || 0} new link${r.added === 1 ? "" : "s"} in your graph: claims, key numbers and concepts. Use the filters to show or hide them.</p>
          ${r.retries ? `<p class="small muted">${r.retries} paper${r.retries === 1 ? "" : "s"} needed a second try because the model thought before answering, so the cost was a little higher.</p>` : ""}
          ${(r.errors || []).length ? `<p class="small">${r.errors.map(h).join("<br>")}</p>` : ""}
          <div class="row"><span class="spacer"></span><button class="btn sm primary" type="button" data-x>Show me</button></div>`;
        $("[data-x]", box).onclick = close;
        if (done) done();
      };
      tick();
    }
  }

  /* "Graph used" under an Ask answer can open a small live graph of just those links. */
  const ASK_GRAPHS = {};
  let askGraphN = 0;
  document.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-gshow]");
    if (!b) return;
    e.preventDefault();
    const wrap = b.closest(".ans-graph-wrap");
    let box = wrap && $(".ans-gbox", wrap);
    if (!box) return;
    if (!box.hidden) { box.hidden = true; $$(".g-live", box).forEach((x) => x.remove()); b.textContent = "Show it"; return; }
    box.hidden = false; b.textContent = "Hide it";
    const g = ASK_GRAPHS[b.dataset.gshow];
    try {
      await drawGlow({ nodes: g.nodes, edges: g.edges }, { hidden: new Set(), layout: "cloud" },
        { box, mini: true, onPick: (n) => { location.hash = `#/graph?q=${enc(g.q)}&focus=${enc(n.id)}`; } });
    } catch (err) { toast(err.message); }
  });

  async function viewGraph(r) {
    await loadProjects();
    main.classList.add("is-wide");  // the map uses the whole window
    const scope = { project: proj.id, hidden: new Set(JSON.parse(localStorage.getItem("m2lab.graph.hidden") || "[]")),
                    layout: localStorage.getItem("m2lab.graph.layout") || "cloud", until: null };
    if (!(scope.layout in LAYOUTS)) scope.layout = "cloud";
    const LOOKS = [["glow", "Glow"], ["map", "Map"]];
    let look = localStorage.getItem("m2lab.graph.look") || "glow";
    if (!LOOKS.some(([k]) => k === look)) look = "glow";
    const LAYOUT_NAMES = [["cloud", "Cloud"], ["tree", "Tree"], ["radial", "Radial"]];
    main.innerHTML = `
      <div class="row g-head"><h1>Knowledge graph</h1>
      <form class="g-search" id="gform" role="search">
        <svg class="g-search-i" viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.2-4.2"/></svg>
        <label class="sr-only" for="gq">Search your graph, or ask a question</label>
        <input type="search" id="gq" autocomplete="off" spellcheck="false" role="combobox" aria-autocomplete="list" aria-controls="gsugg" aria-expanded="false"
          placeholder="Search people, claims, figures… or ask">
        <kbd class="g-kbd" title="Press / to search">/</kbd>
        <div class="g-sugg card" id="gsugg" role="listbox" aria-label="Suggestions" hidden></div>
      </form>
        <div class="seg g-looks" role="group" aria-label="Look">${LOOKS.map(([k, l]) => `<button type="button" data-look="${k}" aria-pressed="${k === look}">${l}</button>`).join("")}</div>
        <label class="g-scope"><span class="sr-only">Show</span><select id="gproj" aria-label="Which project">${proj.list.map((p) => `<option value="${h(p.id)}"${p.id === scope.project ? " selected" : ""}>${p.builtin ? "All projects" : h(p.name)}</option>`).join("")}</select></label></div>
      <p class="small muted g-sub">Everything Studio found in your files and how it connects. Click anything to see where it comes from. <span id="gstat"></span></p>
      <div class="graph-box" id="gbox"><canvas id="gc" role="img" aria-label="Knowledge graph"></canvas>
        <div class="g-ctl" role="toolbar" aria-label="Map tools"><button type="button" class="btn sm ghost" id="gfit" title="Fit everything in view">Fit</button><button type="button" class="btn sm ghost" id="gplus" aria-label="Zoom in">+</button><button type="button" class="btn sm ghost" id="gminus" aria-label="Zoom out">−</button>
          <span class="g-sep" aria-hidden="true"></span>
          <div class="seg g-layout" role="group" aria-label="Layout">${LAYOUT_NAMES.map(([k, l]) => `<button type="button" data-layout="${k}" aria-pressed="${k === scope.layout}">${l}</button>`).join("")}</div>
          <span class="g-sep" aria-hidden="true"></span>
          <button type="button" class="btn sm ghost g-deep-btn" id="gdeep" title="Add key claims, numbers and concepts with AI. Shows the cost first.">✦ Deepen with AI</button>
          <button type="button" class="btn sm ghost" id="gsave" title="Save this view as a picture (PNG)"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11M7 10l5 5 5-5M5 19h14"/></svg><span class="sr-only">Save picture</span></button></div>
        <div class="g-time" id="gtime" hidden><button type="button" class="btn sm ghost" id="gplay" aria-label="Play: watch the graph grow">▶</button>
          <label class="sr-only" for="grange">Show the graph as it was</label><input type="range" id="grange" min="0" max="1000" value="1000"><span class="small" id="gwhen">Now</span></div>
        <p class="g-hint small" id="ghint" hidden></p>
        <div class="card g-deep" id="gdeepbox" role="dialog" aria-label="Deepen with AI" hidden></div>
        <div class="side card" id="gside" hidden></div>
        <div class="g-chips" id="gchips" role="group" aria-label="Show these kinds"></div></div>`;
    let data = { nodes: [], edges: [] }, g = null, times = [];
    const fmtTime = (t) => new Date(t).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    const load = async (q) => {
      const qs = new URLSearchParams();
      if (q) qs.set("q", q);
      if (scope.project !== "all") qs.set("project", scope.project);
      try { data = await api(`/graph?${qs}`); } catch (e) { toast(e.message); data = { nodes: [], edges: [] }; }
      scope.until = null;
      chips();
      await draw(!!q);
      const focus = route().q.get("focus");
      if (focus && g) setTimeout(() => g.select(focus), 1800);
    };
    async function draw(hot) {
      const box = $("#gbox");
      $$(".g-live", box).forEach((x) => x.remove());
      $("#gside").hidden = true; $("#ghint").hidden = true;
      box.classList.toggle("glow-light", look === "glow");
      $(".g-layout").hidden = look !== "glow";
      $("#gsave").hidden = look !== "glow";
      if (look === "map" || !data.nodes.length) { $("#gtime").hidden = true; $("#gc").hidden = false; g = drawGraph(data, scope); return; }
      // the map's own animation stops once its canvas is replaced
      const fresh = $("#gc").cloneNode(false);
      $("#gc").replaceWith(fresh);
      fresh.hidden = true;
      try {
        g = await drawGlow(data, scope, { hot, reload: () => load($("#gq").value.trim()) });
        timeline();
      } catch (e) { toast(e.message); look = "map"; box.classList.remove("glow-light"); fresh.hidden = false; g = drawGraph(data, scope); }
    }
    /* The timeline: drag to see the graph as it was, or press play to watch it grow file by file. */
    function timeline() {
      times = [...new Set(g.model.allLinks.map((l) => l.t).filter(Boolean))].sort((a, b) => a - b);
      const bar = $("#gtime");
      bar.hidden = times.length < 2;
      if (bar.hidden) return;
      const range = $("#grange");
      range.max = String(times.length - 1);
      range.value = String(times.length - 1);
      $("#gwhen").textContent = "Now";
    }
    const showStep = (i) => {
      const last = i >= times.length - 1;
      scope.until = last ? null : times[i];
      $("#gwhen").textContent = last ? "Now" : fmtTime(times[i]);
      g && g.refilter();
    };
    $("#grange").addEventListener("input", (e) => { stopPlay(); showStep(+e.target.value); });
    let playing = null;
    const stopPlay = () => { clearInterval(playing); playing = null; $("#gplay").textContent = "▶"; };
    $("#gplay").addEventListener("click", () => {
      if (playing) return stopPlay();
      let i = 0;
      $("#gplay").textContent = "❚❚";
      showStep(i); $("#grange").value = "0";
      playing = setInterval(() => {
        i += 1;
        if (i >= times.length || !$("#gplay")) return stopPlay();
        $("#grange").value = String(i); showStep(i);
      }, Math.max(350, Math.min(1200, 7000 / times.length)));
    });
    const onTheme = () => { if (!$("#gbox")) return document.removeEventListener("m2lab-theme", onTheme); if (look === "glow") draw(!!$("#gq").value.trim()); };
    document.addEventListener("m2lab-theme", onTheme);
    $$("[data-layout]").forEach((b) => b.addEventListener("click", () => {
      scope.layout = b.dataset.layout;
      localStorage.setItem("m2lab.graph.layout", scope.layout);
      $$("[data-layout]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      g && g.relayout && g.relayout();
    }));
    $("#gdeep").addEventListener("click", () => deepenDialog({ project: scope.project }, () => load($("#gq").value.trim())));
    $("#gsave").addEventListener("click", () => {
      const p = proj.list.find((x) => x.id === scope.project);
      g && g.picture && saveGraphPicture(g.picture(), `Knowledge graph · ${p && !p.builtin ? p.name : "All projects"} · ${new Date().toLocaleDateString()} · M2Lab Studio`);
    });
    $$("[data-look]").forEach((b) => b.addEventListener("click", () => {
      look = b.dataset.look;
      localStorage.setItem("m2lab.graph.look", look);
      $$("[data-look]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      draw(!!$("#gq").value.trim());
    }));
    function chips() {
      const count = {};
      data.nodes.forEach((n) => { count[n.type] = (count[n.type] || 0) + 1; });
      const kinds = Object.keys(count).sort((a, b) => count[b] - count[a]);
      const allOn = kinds.every((k) => !scope.hidden.has(k)), noneOn = kinds.every((k) => scope.hidden.has(k));
      $("#gchips").innerHTML = `<div class="g-chips-all"><button type="button" data-kinds="all" aria-pressed="${allOn}">All</button><button type="button" data-kinds="none" aria-pressed="${noneOn}">None</button></div>` + kinds.map((k) => `<button type="button" class="g-chip" data-kind="${h(k)}" aria-pressed="${!scope.hidden.has(k)}"><i data-c="${h(k)}"></i>${h(kindName(k))} <span>${count[k]}</span></button>`).join("");
      $$("#gchips i").forEach((i) => { i.style.background = colorOf(i.dataset.c); });  // the page's CSP refuses style="" attributes
      $$("[data-kind]").forEach((b) => b.addEventListener("click", () => {
        const k = b.dataset.kind;
        if (scope.hidden.has(k)) scope.hidden.delete(k); else scope.hidden.add(k);
        localStorage.setItem("m2lab.graph.hidden", JSON.stringify([...scope.hidden]));
        b.setAttribute("aria-pressed", String(!scope.hidden.has(k)));
        syncAll(kinds);
        g && g.refilter();
      }));
      $$("[data-kinds]").forEach((b) => b.addEventListener("click", () => {
        if (b.dataset.kinds === "all") kinds.forEach((k) => scope.hidden.delete(k)); else kinds.forEach((k) => scope.hidden.add(k));
        localStorage.setItem("m2lab.graph.hidden", JSON.stringify([...scope.hidden]));
        $$("#gchips [data-kind]").forEach((c) => c.setAttribute("aria-pressed", String(!scope.hidden.has(c.dataset.kind))));
        syncAll(kinds);
        g && g.refilter();
      }));
    }
    function syncAll(kinds) {
      $("[data-kinds=all]").setAttribute("aria-pressed", String(kinds.every((k) => !scope.hidden.has(k))));
      $("[data-kinds=none]").setAttribute("aria-pressed", String(kinds.every((k) => scope.hidden.has(k))));
    }
    $("#gproj").addEventListener("change", (e) => { scope.project = e.target.value; setProject(scope.project); load($("#gq").value.trim()); });
    /* The search: live suggestions grouped by kind as you type; pick one to fly to it. A question goes to Ask. */
    const QUESTION = /\?\s*$|^(what|why|how|who|whom|which|where|when|is|are|was|were|does|do|did|can|could|should|explain|compare|summari[sz]e|tell me|show me)\b/i;
    const sugg = $("#gsugg"), gq = $("#gq");
    let rows = [], active = -1;
    const isQuestion = (q) => QUESTION.test(q) || q.split(/\s+/).length >= 5;
    const mark = (label, q) => {
      let i = label.toLowerCase().indexOf(q.toLowerCase());
      if (i < 0) {  // highlight the first word of the question that it holds
        const w = q.toLowerCase().split(/[^\p{L}\p{N}%-]+/u).filter((x) => x.length > 3).find((x) => label.toLowerCase().includes(x));
        if (!w) return h(label);
        q = w; i = label.toLowerCase().indexOf(w);
      }
      return `${h(label.slice(0, i))}<mark>${h(label.slice(i, i + q.length))}</mark>${h(label.slice(i + q.length))}`;
    };
    function closeSugg() { sugg.hidden = true; gq.setAttribute("aria-expanded", "false"); rows = []; active = -1; }
    function suggest() {
      const q = gq.value.trim();
      if (!q) return closeSugg();
      const t = q.toLowerCase();
      const hits = [];
      data.nodes.forEach((n) => {
        const name = nodeName(n), l = name.toLowerCase(), i = l.indexOf(t);
        if (i < 0) return;
        hits.push({ n, name, score: (i === 0 ? 0 : /\W/.test(l[i - 1] || " ") ? 1 : 2) + name.length / 400 });
      });
      if (!hits.length) {
        // no name holds the whole phrase: look for its words instead ("what backs the climate explanation?" finds Climate)
        const STOP = /^(what|which|where|when|does|did|that|this|with|from|about|have|were|there|their|they|them|into|than|then|show|tell|explain|backs?|the|and|for|are|was|how|why|who)$/;
        const words = t.replace(/[^\p{L}\p{N}\s%-]/gu, " ").split(/\s+/).filter((w) => w.length > 3 && !STOP.test(w));
        if (words.length) data.nodes.forEach((n) => {
          const name = nodeName(n), l = name.toLowerCase(), got = words.filter((w) => l.includes(w)).length;
          if (got) hits.push({ n, name, score: 3 - got / words.length + name.length / 400 });
        });
      }
      hits.sort((a, b) => a.score - b.score);
      const kinds = {};
      hits.forEach((x) => { (kinds[x.n.type] = kinds[x.n.type] || []).push(x); });
      const order = Object.keys(kinds).sort((a, b) => kinds[a][0].score - kinds[b][0].score).slice(0, 5);
      rows = [];
      const ask = { kind: "ask", q }, all = { kind: "all", q };
      if (isQuestion(q)) rows.push(ask);
      order.forEach((k) => kinds[k].slice(0, 4).forEach((x) => rows.push({ kind: "node", n: x.n, name: x.name, k })));
      if (hits.length > 1) rows.push(all);
      if (!isQuestion(q)) rows.push(ask);
      // Enter asks when it reads like a question, otherwise it flies to the best match
      active = isQuestion(q) ? 0 : rows.findIndex((r) => r.kind === "node");
      if (active < 0) active = 0;
      let last = "";
      sugg.innerHTML = rows.map((r, i) => {
        let head = "";
        if (r.kind === "node" && r.k !== last) { last = r.k; head = `<p class="g-sugg-h"><i data-c="${h(r.k)}"></i>${h(kindName(r.k))}</p>`; }
        if (r.kind !== "node") last = "";
        const body = r.kind === "ask"
          ? `<span class="g-sugg-ai">✦</span><span>Ask: <strong>${h(r.q)}</strong></span><span class="g-sugg-k">answers from your files</span>`
          : r.kind === "all"
            ? `<span class="g-sugg-i">⌕</span><span>Show everything about “${h(r.q)}”</span><span class="g-sugg-k">${hits.length} matches</span>`
            : `<span class="g-sugg-dot"><i data-c="${h(r.k)}"></i></span><span class="g-sugg-t">${mark(r.name, q)}</span>`;
        return `${head}<button type="button" role="option" class="g-sugg-r" data-i="${i}" aria-selected="${i === active}">${body}</button>`;
      }).join("") || `<p class="small muted g-sugg-h">Nothing by that name yet.</p>`;
      $$("[data-c]", sugg).forEach((i) => { i.style.background = colorOf(i.dataset.c); });  // CSP: colours from JS
      $$(".g-sugg-r", sugg).forEach((b) => {
        b.addEventListener("mousedown", (e) => e.preventDefault());  // keep the focus in the box
        b.addEventListener("click", () => pick(rows[+b.dataset.i]));
      });
      sugg.hidden = false;
      gq.setAttribute("aria-expanded", "true");
    }
    function pick(r) {
      if (!r) return;
      closeSugg();
      if (r.kind === "ask") { location.hash = `#/ask?q=${enc(r.q)}`; return; }
      if (r.kind === "all") { load(r.q); return; }
      // a kind that is switched off is switched back on, so the dot can be shown
      if (scope.hidden.has(r.n.type)) { $(`[data-kind="${r.n.type}"]`)?.click(); }
      scope.until = null;
      if ($("#grange")) { $("#grange").value = $("#grange").max; $("#gwhen").textContent = "Now"; }
      g && g.refilter && g.refilter();
      setTimeout(() => g && g.select(r.n.id), 60);
      gq.blur();
    }
    gq.addEventListener("input", suggest);
    gq.addEventListener("focus", () => { if (gq.value.trim()) suggest(); });
    gq.addEventListener("blur", () => setTimeout(closeSugg, 120));
    gq.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { if (!sugg.hidden) { e.stopPropagation(); closeSugg(); } else if (gq.value) { gq.value = ""; load(""); } return; }
      if (sugg.hidden || !rows.length) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        active = (active + (e.key === "ArrowDown" ? 1 : -1) + rows.length) % rows.length;
        $$(".g-sugg-r", sugg).forEach((b) => b.setAttribute("aria-selected", String(+b.dataset.i === active)));
        $(`.g-sugg-r[data-i="${active}"]`, sugg)?.scrollIntoView({ block: "nearest" });
      }
    });
    $("#gform").addEventListener("submit", (e) => {
      e.preventDefault();
      const q = gq.value.trim();
      if (!sugg.hidden && rows[active]) return pick(rows[active]);
      if (!q) return load("");
      if (isQuestion(q)) location.hash = `#/ask?q=${enc(q)}`; else load(q);
    });
    const slash = (e) => {
      if (!gq.isConnected) return document.removeEventListener("keydown", slash);
      if (e.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || "") && !document.activeElement?.isContentEditable) {
        e.preventDefault(); gq.focus(); gq.select();
      }
    };
    document.addEventListener("keydown", slash);
    $("#gfit").addEventListener("click", () => g && g.fit(true));
    $("#gplus").addEventListener("click", () => g && g.zoom(1.25));
    $("#gminus").addEventListener("click", () => g && g.zoom(0.8));
    const q0 = (r && r.q.get("q")) || "";
    if (q0) $("#gq").value = q0;
    load(q0);
  }

  function drawGraph(data, scope) {
    const canvas = $("#gc"), box = $("#gbox");
    const dpr = window.devicePixelRatio || 1;
    const W = box.clientWidth, H = box.clientHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    const css = getComputedStyle(document.documentElement);
    const ink = getComputedStyle(document.body).color, muted = css.getPropertyValue("--muted").trim() || "#888";
    const line = css.getPropertyValue("--line").trim() || "#ccc", panel = css.getPropertyValue("--panel").trim() || "#fff";
    const all = data.nodes.map((n, i) => ({ ...n, x: W / 2 + Math.cos(i * 2.4) * (40 + i * 4), y: H / 2 + Math.sin(i * 2.4) * (40 + i * 4), vx: 0, vy: 0 }));
    const byId = Object.fromEntries(all.map((n) => [n.id, n]));
    const allEdges = data.edges.filter((e) => byId[e.src] && byId[e.dst]);
    let nodes = [], edges = [], deg = {}, groupOf = {};
    $("#gside").hidden = true;
    let view = { x: 0, y: 0, k: 1 }, hover = null, selected = null, drag = null, alpha = 1, userView = false, path = null, linking = null;

    function refilter() {
      nodes = all.filter((n) => !scope.hidden.has(n.type));
      const ok = new Set(nodes.map((n) => n.id));
      edges = allEdges.filter((e) => ok.has(e.src) && ok.has(e.dst));
      deg = {};
      edges.forEach((e) => { deg[e.src] = (deg[e.src] || 0) + 1; deg[e.dst] = (deg[e.dst] || 0) + 1; });
      // each thing belongs to the document (or drawing) it hangs from, for the soft halos
      groupOf = {};
      edges.forEach((e) => { const a = byId[e.src], b = byId[e.dst]; if (HUBS.has(a.type) && a.type !== "project" && !HUBS.has(b.type)) groupOf[b.id] = groupOf[b.id] || a.id; });
      $("#gstat").textContent = nodes.length ? `${nodes.length} things · ${edges.length} links` : "";
      alpha = Math.max(alpha, 0.5);
      if (selected && !ok.has(selected.id)) { selected = null; $("#gside").hidden = true; }
    }
    refilter();
    if (!all.length) {
      ctx.fillStyle = ink; ctx.font = "15px system-ui"; ctx.textAlign = "center";
      ctx.fillText(scope.project === "all" ? "Nothing linked yet. Read some files in the Inbox." : "Nothing linked in this project yet.", W / 2, H / 2);
      return null;
    }
    const radius = (n) => (n.type === "project" ? 20 : HUBS.has(n.type) ? 15 : 6 + Math.min(9, (deg[n.id] || 0) * 1.4));

    function tick() {
      if (alpha < 0.004) return false;
      const N = nodes.length;
      for (let i = 0; i < N; i++) {
        const a = nodes[i];
        for (let j = i + 1; j < N; j++) {
          const b = nodes[j];
          const dx = a.x - b.x, dy = a.y - b.y, d2 = dx * dx + dy * dy || 0.01;
          if (d2 > 90000) continue;
          const f = ((HUBS.has(a.type) && HUBS.has(b.type) ? 2600 : 900) / d2) * alpha;
          a.vx += dx * f; a.vy += dy * f; b.vx -= dx * f; b.vy -= dy * f;
        }
        a.vx += (W / 2 - a.x) * 0.004 * alpha; a.vy += (H / 2 - a.y) * 0.004 * alpha;
      }
      edges.forEach((e) => {
        const a = byId[e.src], b = byId[e.dst];
        const want = HUBS.has(a.type) && HUBS.has(b.type) ? 150 : 70;
        const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 1;
        const f = ((d - want) / d) * 0.06 * alpha;
        a.vx += dx * f; a.vy += dy * f; b.vx -= dx * f; b.vy -= dy * f;
      });
      nodes.forEach((n) => { if (n !== drag) { n.x += n.vx; n.y += n.vy; } n.vx *= 0.55; n.vy *= 0.55; });
      alpha *= 0.982;
      return true;
    }
    let goal = null;
    function fit(force) {
      if (userView && !force) return;
      if (force) userView = false;
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      nodes.forEach((n) => { x0 = Math.min(x0, n.x - 30); y0 = Math.min(y0, n.y - 30); x1 = Math.max(x1, n.x + 110); y1 = Math.max(y1, n.y + 30); });
      const side = $("#gside").hidden ? 0 : Math.min(340, W * 0.4);
      const k = Math.min(1.8, Math.min((W - side - 40) / Math.max(1, x1 - x0), (H - 40) / Math.max(1, y1 - y0)));
      goal = { k, x: 20 - x0 * k + (W - side - 40 - (x1 - x0) * k) / 2, y: 20 - y0 * k + (H - 40 - (y1 - y0) * k) / 2 };
    }
    const X = (n) => n.x * view.k + view.x, Y = (n) => n.y * view.k + view.y;
    function pill(text, x, y, strong) {
      ctx.font = `${strong ? 600 : 400} ${strong ? 13 : 12}px system-ui, sans-serif`;
      const w = ctx.measureText(text).width;
      ctx.fillStyle = panel; ctx.globalAlpha *= 0.86;
      ctx.beginPath(); ctx.roundRect(x - 3, y - 11, w + 6, 16, 5); ctx.fill();
      ctx.globalAlpha /= 0.86;
      ctx.fillStyle = strong ? ink : muted; ctx.fillText(text, x, y + 1);
    }
    function paint() {
      fit(false);
      if (goal) { view.k += (goal.k - view.k) * 0.15; view.x += (goal.x - view.x) * 0.15; view.y += (goal.y - view.y) * 0.15; if (Math.abs(goal.k - view.k) < 0.001) goal = null; }
      ctx.clearRect(0, 0, W, H);
      const focus = selected || hover;
      const near = new Set();
      if (path) path.forEach((id) => near.add(id));
      else if (focus) { near.add(focus.id); edges.forEach((e) => { if (e.src === focus.id) near.add(e.dst); if (e.dst === focus.id) near.add(e.src); }); }
      const dim = near.size > 0;
      // soft halos: one per document, around the things that hang from it
      const groups = {};
      nodes.forEach((n) => { const gid = HUBS.has(n.type) && n.type !== "project" ? n.id : groupOf[n.id]; if (gid) (groups[gid] = groups[gid] || []).push(n); });
      Object.entries(groups).forEach(([gid, ms]) => {
        if (ms.length < 3) return;
        const cx = ms.reduce((s, n) => s + X(n), 0) / ms.length, cy = ms.reduce((s, n) => s + Y(n), 0) / ms.length;
        const rr = Math.max(...ms.map((n) => Math.hypot(X(n) - cx, Y(n) - cy))) + 26 * Math.min(1.4, view.k);
        ctx.globalAlpha = dim ? 0.04 : 0.08; ctx.fillStyle = colorOf(byId[gid].type);
        ctx.beginPath(); ctx.arc(cx, cy, rr, 0, Math.PI * 2); ctx.fill();
      });
      ctx.globalAlpha = 1;
      edges.forEach((e) => {
        const a = byId[e.src], b = byId[e.dst];
        const on = dim && near.has(a.id) && near.has(b.id) && (!path || Math.abs(path.indexOf(a.id) - path.indexOf(b.id)) === 1);
        ctx.strokeStyle = on ? colorOf(focus && focus === b ? a.type : b.type) : line;
        ctx.globalAlpha = dim && !on ? 0.35 : 1;
        ctx.lineWidth = on ? 2 : 1;
        const mx = (X(a) + X(b)) / 2 + (Y(b) - Y(a)) * 0.08, my = (Y(a) + Y(b)) / 2 - (X(b) - X(a)) * 0.08;
        ctx.beginPath(); ctx.moveTo(X(a), Y(a)); ctx.quadraticCurveTo(mx, my, X(b), Y(b)); ctx.stroke();
        if (on && !path) { ctx.globalAlpha = 1; pill(e.rel.replace(/_/g, " "), mx - 20, my, false); }
      });
      ctx.lineWidth = 1;
      nodes.forEach((n) => {
        const r = radius(n) * Math.min(1.3, Math.max(0.75, view.k));
        ctx.globalAlpha = dim && !near.has(n.id) ? 0.22 : 1;
        ctx.fillStyle = colorOf(n.type);
        ctx.beginPath(); ctx.arc(X(n), Y(n), r, 0, Math.PI * 2); ctx.fill();
        ctx.strokeStyle = panel; ctx.lineWidth = 2; ctx.stroke();
        if (n === selected) { ctx.strokeStyle = ink; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(X(n), Y(n), r + 4, 0, Math.PI * 2); ctx.stroke(); }
        ctx.lineWidth = 1;
        if (r >= 11) { ctx.fillStyle = "#fff"; ctx.font = `600 ${Math.round(r * 0.9)}px system-ui`; ctx.textAlign = "center"; ctx.fillText((KINDS[n.type] || [0, 0, "•"])[2], X(n), Y(n) + r * 0.32); ctx.textAlign = "left"; }
        const show = near.has(n.id) || HUBS.has(n.type) || n.type === "person" || view.k > 1.25 || nodes.length < 30;
        if (show) pill(nodeName(n).slice(0, HUBS.has(n.type) ? 44 : 30) + (nodeName(n).length > (HUBS.has(n.type) ? 44 : 30) ? "…" : ""), X(n) + r + 5, Y(n) + 4, HUBS.has(n.type) || n === focus);
      });
      ctx.globalAlpha = 1;
    }
    let raf = 0;
    const loop = () => { if (!canvas.isConnected) return; tick(); paint(); raf = requestAnimationFrame(loop); };
    loop();

    const toWorld = (e) => { const r = canvas.getBoundingClientRect(); return { x: (e.clientX - r.left - view.x) / view.k, y: (e.clientY - r.top - view.y) / view.k }; };
    const hit = (p) => nodes.slice().reverse().find((n) => (n.x - p.x) ** 2 + (n.y - p.y) ** 2 < ((radius(n) + 5) / view.k) ** 2);
    let pan = null, moved = false;
    canvas.addEventListener("pointerdown", (e) => {
      canvas.setPointerCapture(e.pointerId); moved = false;
      const n = hit(toWorld(e));
      if (n) { drag = n; alpha = Math.max(alpha, 0.25); } else pan = { x: e.clientX - view.x, y: e.clientY - view.y };
    });
    canvas.addEventListener("pointermove", (e) => {
      const p = toWorld(e);
      if (drag) { drag.x = p.x; drag.y = p.y; moved = true; userView = true; return; }
      if (pan) { view.x = e.clientX - pan.x; view.y = e.clientY - pan.y; goal = null; moved = true; userView = true; return; }
      hover = hit(p) || null;
      canvas.style.cursor = hover ? "pointer" : "grab";
    });
    canvas.addEventListener("pointerup", (e) => {
      const n = hit(toWorld(e));
      if (!moved) {
        if (linking && n && n.id !== linking.id) connect(linking, n);
        else select(n ? n.id : null);
      }
      drag = null; pan = null;
    });
    canvas.addEventListener("wheel", (e) => {
      e.preventDefault();
      const r = canvas.getBoundingClientRect();
      zoom(e.deltaY < 0 ? 1.1 : 0.9, e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });
    function zoom(f, mx = W / 2, my = H / 2) {
      userView = true; goal = null;
      const k = Math.min(5, Math.max(0.25, view.k * f));
      view.x = mx - ((mx - view.x) * k) / view.k; view.y = my - ((my - view.y) * k) / view.k; view.k = k;
    }
    function select(id) {
      path = null; linking = null; $("#ghint").hidden = true;
      selected = id ? byId[id] || null : null;
      if (selected) showNode(selected.id, { focus: () => focusOn(selected), link: () => startLink(selected) });
      else $("#gside").hidden = true;
    }
    function focusOn(n) {
      userView = false;
      const keep = new Set([n.id]);
      allEdges.forEach((e) => { if (e.src === n.id) keep.add(e.dst); if (e.dst === n.id) keep.add(e.src); });
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      nodes.filter((m) => keep.has(m.id)).forEach((m) => { x0 = Math.min(x0, m.x - 40); y0 = Math.min(y0, m.y - 40); x1 = Math.max(x1, m.x + 120); y1 = Math.max(y1, m.y + 40); });
      const side = Math.min(340, W * 0.4), k = Math.min(2.2, Math.min((W - side - 40) / (x1 - x0), (H - 40) / (y1 - y0)));
      goal = { k, x: 20 - x0 * k + (W - side - 40 - (x1 - x0) * k) / 2, y: 20 - y0 * k + (H - 40 - (y1 - y0) * k) / 2 };
      userView = true;
    }
    function startLink(n) {
      linking = n;
      const hint = $("#ghint");
      hint.hidden = false;
      hint.textContent = `Now click another thing to see how it connects to “${nodeName(n)}”. Press Esc to stop.`;
    }
    function connect(a, b) {
      // shortest path over all links, both directions
      const adj = {};
      allEdges.forEach((e) => { (adj[e.src] = adj[e.src] || []).push(e.dst); (adj[e.dst] = adj[e.dst] || []).push(e.src); });
      const prev = { [a.id]: null }, q = [a.id];
      while (q.length && !(b.id in prev)) { const c = q.shift(); (adj[c] || []).forEach((d) => { if (!(d in prev)) { prev[d] = c; q.push(d); } }); }
      linking = null;
      const hint = $("#ghint");
      if (!(b.id in prev)) { path = null; hint.hidden = false; hint.textContent = `“${nodeName(a)}” and “${nodeName(b)}” are not connected in this view.`; return; }
      const ids = [];
      for (let c = b.id; c; c = prev[c]) ids.unshift(c);
      path = ids;
      selected = null;
      const steps = ids.map((id) => nodeName(byId[id]));
      hint.hidden = false;
      hint.innerHTML = `${h(steps.join(" → "))} <button type="button" class="linkish" data-ask="${h(`How is ${steps[0]} connected to ${steps[steps.length - 1]}? Explain the link in plain words.`)}">Explain it</button>`;
      $("#gside").hidden = true;
    }
    document.addEventListener("keydown", function esc(e) {
      if (!canvas.isConnected) { document.removeEventListener("keydown", esc); return; }
      if (e.key === "Escape") { linking = null; path = null; $("#ghint").hidden = true; }
    });
    return { refilter, fit, zoom, select };
  }

  async function showNode(id, act) {
    const side = $("#gside");
    side.hidden = false;
    side.innerHTML = `<p class="muted">Loading…</p>`;
    try {
      const d = await api(`/graph/node?id=${enc(id)}`);
      const n = d.node, p = n.props || {}, lbl = (k) => { const x = d.labels[k] || k; return /·/.test(x) ? x.split(" · ").pop() : x; };
      const ev = d.edges.find((e) => e.dst === id && e.job_id) || d.edges.find((e) => e.job_id);
      const props = Object.assign({}, ...d.edges.filter((e) => e.dst === id).map((e) => { try { return JSON.parse(e.props || "{}"); } catch { return {}; } }), p);
      const groups = {};
      d.edges.forEach((e) => { const out = e.src === id; const k = `${out ? "" : "← "}${e.rel.replace(/_/g, " ")}`; (groups[k] = groups[k] || []).push({ id: out ? e.dst : e.src, e }); });
      side.innerHTML = `
        <div class="row"><span class="g-kind"><i data-c="${h(n.type)}"></i>${h(kindName(n.type).replace(/s$/, ""))}</span><span class="spacer"></span><button class="btn ghost sm" type="button" id="gclose" aria-label="Close">✕</button></div>
        <h3>${h(nodeName(n))}</h3>
        ${props.caption ? `<p class="small">${h(props.caption)}</p>` : ""}
        ${props.latex ? `<p class="g-latex mono small">${h(props.latex)}</p>` : ""}
        ${props.full ? `<p class="small muted">${h(props.full)}</p>` : ""}
        ${ev ? `<p class="small"><a href="#/job/${enc(ev.job_id)}">${h(docTitle(ev.file || "Open the file"))}${ev.loc ? ` · ${h(ev.loc)}` : ""}</a></p>` : ""}
        ${Object.entries(groups).slice(0, 12).map(([rel, xs]) => `<p class="g-rel">${h(rel)}</p><ul class="g-links">${xs.slice(0, 12).map((x) => `<li><button type="button" class="linkish" data-gnode="${h(x.id)}">${h(lbl(x.id))}</button></li>`).join("")}${xs.length > 12 ? `<li class="muted">and ${xs.length - 12} more</li>` : ""}</ul>`).join("")}
        <div class="g-acts">
          <button class="btn sm" type="button" data-ask="${h(`Tell me about ${nodeName(n)}${ev ? ` in ${docTitle(ev.file)}` : ""}. Cite where it appears.`)}">Ask about it</button>
          <button class="btn sm ghost" type="button" id="gfocus">Focus</button>
          <button class="btn sm ghost" type="button" id="glink" title="Pick another thing to see the path between them">How is it connected to…</button>
          ${n.type === "document" && ev ? `<button class="btn sm ghost" type="button" id="gdeepone" title="Add this paper's key claims, numbers and concepts with AI. Shows the cost first.">✦ Deepen this paper</button>` : ""}
        </div>`;
      $$(".g-kind i", side).forEach((i) => { i.style.background = colorOf(i.dataset.c); });
      $("#gclose").addEventListener("click", () => { side.hidden = true; });
      $("#gfocus").addEventListener("click", () => act && act.focus());
      $("#glink").addEventListener("click", () => act && act.link());
      const one = $("#gdeepone");
      if (one) one.addEventListener("click", () => deepenDialog({ job: ev.job_id }, act && act.reload));
      $$("[data-gnode]", side).forEach((b) => b.addEventListener("click", () => showNode(b.dataset.gnode, act)));
    } catch (e) { side.innerHTML = `<p class="muted">${h(e.message)}</p>`; }
  }

  // ── recipes ───────────────────────────────────────────────────────────────
  const STEP_ICON = {
    doc: `<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4M9 12h6M9 16h4"/>`,
    shield: `<path d="M12 3l7 3v5c0 4.5-3 8-7 10-4-2-7-5.5-7-10V6z"/><path d="M9 12l2 2 4-4"/>`,
    check: `<path d="M4 12l5 5L20 6"/>`,
    spark: `<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/>`,
    hand: `<path d="M8 13V6.5a1.5 1.5 0 0 1 3 0V12M11 11V5a1.5 1.5 0 0 1 3 0v6M14 11V6.5a1.5 1.5 0 0 1 3 0V14c0 4-2.5 7-6 7-2.5 0-4-1.5-5.5-3.5L4 15a1.5 1.5 0 0 1 2.4-1.8L8 15"/>`,
    download: `<path d="M12 4v11M7 10l5 5 5-5M5 20h14"/>`,
    book: `<path d="M4 5.5C6 4.5 9 4.5 12 6.5c3-2 6-2 8-1v13c-2-1-5-1-8 1-3-2-6-2-8-1z"/><path d="M12 6.5v13"/>`,
    graph: `<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="8" r="2.5"/><circle cx="10" cy="18" r="2.5"/><path d="M8.2 7.2l7.4.6M7 8.3l2.2 7.3M16.6 10l-5 6"/>`,
    chart: `<path d="M4 19h16M6 16l4-5 3 3 5-7"/>`,
  };
  const stepIcon = (name) => `<svg viewBox="0 0 24 24" aria-hidden="true">${STEP_ICON[name] || STEP_ICON.doc}</svg>`;
  const AI_STEPS = new Set(["agent", "forecast_plan", "forecast"]);
  const OUT_OF = { export: "Report and Excel", knowledge: "Searchable in Ask", graph: "Links in the graph", forecast: "A tested forecast", approval: "Your sign-off" };
  // the one icon that says what a recipe is about
  const recipeIcon = (x) => {
    const ids = (x.steps || []).map((st) => st.id);
    if (/receipt|expense|travel/i.test(x.id + x.name)) return "download";
    if (ids.includes("forecast")) return "chart";
    if (/scan|page/i.test(x.id + x.name)) return "book";
    if (/draw/i.test(x.id + x.name)) return "graph";
    if (!ids.some((i) => AI_STEPS.has(i))) return "shield";
    if (/bom/i.test(x.id + x.name)) return "check";
    if (/digest|doc/i.test(x.id + x.name)) return "doc";
    return "spark";
  };
  // "drawings/**, *.dxf" → "the drawings folder, .dxf files"
  function patternWords(match) {
    if (!match || !match.length || match.every((m) => m === "**")) return "Anything you drop";
    const words = match.map((m) => {
      let r;
      if ((r = /^([\w .-]+)\/\*\*$/.exec(m))) return `the ${r[1]} folder`;
      if ((r = /^\*\.(\w+)$/.exec(m))) return `.${r[1]} files`;
      const w = (m.replace(/\.\w+$/, "").match(/[A-Za-z][\w-]*[A-Za-z]/) || [""])[0].replace(/-+$/, "");
      return w ? `files named “${w}”` : m;
    });
    const uniq = [...new Set(words)];
    return uniq.slice(0, 2).join(", ") + (uniq.length > 2 ? ` and ${uniq.length - 2} more` : "");
  }
  const outWords = (steps) => [...new Set(steps.map((st) => OUT_OF[st.id]).filter(Boolean))].join(" · ") || "A checked result";
  const usesAI = (steps) => steps.some((st) => AI_STEPS.has(st.id));
  const DRAFT_IDEAS = [
    "Check supplier datasheets for missing specs and never send them to the cloud",
    "Summarise meeting notes and list who does what by when",
    "Compare each quote with the drawing it belongs to and flag differences",
  ];

  async function viewRecipes(r) {
    const data = await api("/recipes");
    const editing = r.arg ? data.recipes.find((x) => x.id === r.arg) : null;
    if (r.arg === "new" || editing) return recipeEditor(data, editing || { name: "", description: "", match: [], steps: [{ id: "read" }, { id: "checks" }, { id: "export" }] });
    main.innerHTML = `
      <h1>Recipes</h1>
      <p class="lede">A recipe is what happens to your files after you drop them: who reads them, who checks them, and what you get back.</p>
      <form class="card rc-hero" id="draft-form">
        <div class="rc-hero-i" aria-hidden="true">${stepIcon("spark")}</div>
        <div class="rc-hero-body">
          <label for="goal" class="rc-hero-h">Describe what you want. The agent drafts the recipe.</label>
          <div class="rc-hero-row">
            <textarea id="goal" rows="2" placeholder="e.g. ${h(DRAFT_IDEAS[0])}"></textarea>
            <button class="btn primary" type="submit">${stepIcon("spark")}<span>Draft it</span></button>
          </div>
          <div class="rc-ideas" aria-label="Ideas">${DRAFT_IDEAS.map((x) => `<button type="button" class="rc-idea" data-idea="${h(x)}">${h(x)}</button>`).join("")}</div>
        </div>
      </form>
      <div class="rc-sec"><h2>Your recipes</h2><span class="small muted">${data.recipes.length} ready to use</span></div>
      <div class="rc-grid">${data.recipes.map((x) => {
        const ai = usesAI(x.steps);
        return `
        <a class="card rc-card" href="#/recipes/${enc(x.id)}">
          <div class="rc-card-top"><span class="rc-ic">${stepIcon(recipeIcon(x))}</span>
            ${x.default ? '<span class="chip sm">default</span>' : ""}<span class="rc-ai ${ai ? "on" : ""}">${ai ? "Uses AI" : "No AI"}</span></div>
          <h3>${h(x.name)}</h3>
          <p class="rc-desc">${h(x.description)}</p>
          <dl class="rc-io"><div><dt>In</dt><dd>${h(patternWords(x.match))}</dd></div><div><dt>Out</dt><dd>${h(outWords(x.steps))}</dd></div></dl>
          <ol class="rc-flow" aria-label="${x.steps_view.length} steps">${x.steps_view.map((st) => `<li title="${h(st.title)}" class="${AI_STEPS.has(st.id) ? "ai" : ""}">${stepIcon(st.icon)}<span class="sr-only">${h(st.title)}</span></li>`).join("")}</ol>
        </a>`;
      }).join("")}
        <a class="card rc-card rc-new" href="#/recipes/new"><span class="rc-ic">+</span><h3>Start from scratch</h3><p class="rc-desc">Pick the steps yourself.</p></a>
      </div>`;
    const goal = $("#goal");
    $$("[data-idea]").forEach((b) => b.addEventListener("click", () => { goal.value = b.dataset.idea; goal.focus(); }));
    goal.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#draft-form").requestSubmit(); } });
    $("#draft-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const g = goal.value.trim();
      if (!g) return goal.focus();
      const btn = $("#draft-form button[type=submit]");
      btn.disabled = true; btn.lastChild.textContent = "Drafting…";
      try { const d = await api("/recipes/draft", { method: "POST", body: { goal: g } }); recipeEditor(data, d, true); }
      catch (err) { toast(err.message); btn.disabled = false; btn.lastChild.textContent = "Draft it"; }
    });
  }

  function recipeEditor(data, recipe, drafted = false) {
    const cat = data.catalog;
    const rc = JSON.parse(JSON.stringify(recipe));
    rc.steps = rc.steps.map((st) => ({ id: st.id, params: { ...(cat[st.id].params || {}), ...(st.params || {}) } }));
    let files = null;
    const draw = () => {
      const used = new Set(rc.steps.map((st) => st.id));
      const ai = rc.steps.filter((st) => AI_STEPS.has(st.id));
      const localOnly = rc.steps.some((st) => st.id === "agent" && st.params.local_only);
      main.innerHTML = `
        <a class="back" href="#/recipes">← Recipes</a>
        <div class="rc-ed-head"><span class="rc-ic big">${stepIcon(recipeIcon(rc))}</span>
          <div class="rc-ed-title">
            <label class="sr-only" for="rname">Name</label><input id="rname" class="rc-name" value="${h(rc.name)}" placeholder="Name this recipe">
            <label class="sr-only" for="rdesc">What it's for</label><input id="rdesc" class="rc-about" value="${h(rc.description)}" placeholder="What it's for, in one line">
          </div></div>
        ${drafted ? `<p class="rc-drafted">${stepIcon("spark")}<span>The agent drafted this from your description. Check the steps, change anything, then save.</span></p>` : ""}
        <div class="rc-ed">
          <section>
            <h2 class="rc-ed-h">Steps <span class="small muted">in order, top to bottom</span></h2>
            <ol class="rc-tl">${rc.steps.map((st, i) => {
              const m = cat[st.id];
              const locked = st.id === "read";
              const extra = st.id === "agent"
                ? `<label class="field small">Extra instructions for the agent<textarea data-param="instructions" data-i="${i}" rows="2">${h(st.params.instructions || "")}</textarea></label>
                   <label class="small rc-opt"><input type="checkbox" data-local="${i}"${st.params.local_only ? " checked" : ""}> Keep these files on this computer (only use a local model)</label>
                   ${Object.entries(data.agent_tools).map(([k, v]) => `<label class="small rc-opt"><input type="checkbox" data-tool="${h(k)}" data-i="${i}"${(st.params.tools || []).includes(k) ? " checked" : ""}> Let the agent use the ${h(v)}</label>`).join("")}`
                : st.id === "approval"
                  ? `<div class="seg" role="group" aria-label="When to ask">${[["auto", "Only when something looks wrong"], ["always", "Every time"]].map(([v, l]) => `<button type="button" data-when="${v}" data-i="${i}" aria-pressed="${st.params.when === v}">${l}</button>`).join("")}</div>` : "";
              return `<li class="rc-step${AI_STEPS.has(st.id) ? " ai" : ""}">
                <span class="rc-dot">${stepIcon(m.icon)}</span>
                <div class="rc-step-body">
                  <div class="rc-step-top"><strong>${h(m.title)}</strong>
                    <span class="rc-who" title="Who does this step">${h(m.worker)}</span>
                    ${AI_STEPS.has(st.id) ? `<span class="rc-ai on">AI</span>` : ""}
                    <span class="spacer"></span>
                    ${locked ? `<span class="small muted">always first</span>` : `
                    <button class="st-ic" type="button" data-up="${i}" aria-label="Move ${h(m.title)} up"${i <= 1 ? " disabled" : ""}>↑</button>
                    <button class="st-ic" type="button" data-down="${i}" aria-label="Move ${h(m.title)} down"${i === rc.steps.length - 1 ? " disabled" : ""}>↓</button>
                    <button class="st-ic" type="button" data-rm="${i}" aria-label="Remove ${h(m.title)}">✕</button>`}</div>
                  <p class="small muted">${h(m.about)}</p>
                  ${extra ? `<div class="stack rc-extra">${extra}</div>` : ""}
                </div></li>`;
            }).join("")}</ol>
            ${Object.keys(cat).some((k) => !used.has(k)) ? `<div class="rc-add"><span class="small muted">Add a step</span>${Object.entries(cat).filter(([k]) => !used.has(k)).map(([k, v]) => `<button class="rc-add-b" type="button" data-add="${k}">${stepIcon(v.icon)}<span>${h(v.title)}</span></button>`).join("")}</div>` : ""}
          </section>
          <aside class="rc-side">
            <div class="card rc-sum">
              <dl class="rc-io"><div><dt>In</dt><dd>${h(patternWords(rc.match))}</dd></div><div><dt>Out</dt><dd>${h(outWords(rc.steps))}</dd></div></dl>
              <p class="rc-cost">${ai.length
                ? `${stepIcon("spark")}<span><strong>Uses your AI model</strong> in ${ai.length} step${ai.length === 1 ? "" : "s"}${localOnly ? ", and only a local one" : ""}. About the cost of a normal drop, usually a cent or two per file.</span>`
                : `${stepIcon("shield")}<span><strong>No AI.</strong> Runs entirely on this computer, free.</span>`}</p>
            </div>
            ${recipe.id ? `<div class="card rc-run">
              <h3>Try it</h3>
              <label class="field small">Run on a file you already dropped<select id="rfile"><option value="">Loading your files…</option></select></label>
              <button class="btn sm" id="rrun" type="button" disabled>Run this recipe</button>
              <p class="small muted">It reads the file again with these steps. Save your changes first.</p>
            </div>` : ""}
            <details class="card rc-adv"><summary>Advanced: which files use it</summary>
              <label class="field small">Folder or name patterns, comma separated<input type="text" id="rmatch" value="${h(rc.match.join(", "))}" placeholder="e.g. suppliers/**, *.pdf"></label>
              <p class="small muted">Files that match go through this recipe automatically. Leave empty to use it only when you pick it.</p>
            </details>
            <div class="rc-actions" id="ractions"><button class="btn primary" id="rsave" type="button">Save recipe</button>
              ${recipe.id && !recipe.builtin ? '<button class="btn danger sm" id="rdel" type="button">Delete</button>' : ""}</div>
            ${recipe.builtin ? '<p class="small muted">Saving a built-in recipe keeps your changes. Delete them to get the original back.</p>' : ""}
          </aside>
        </div>`;
      const keep = () => {
        rc.name = $("#rname").value; rc.description = $("#rdesc").value;
        rc.match = $("#rmatch").value.split(",").map((x) => x.trim()).filter(Boolean);
        $$("[data-param]").forEach((t) => { rc.steps[+t.dataset.i].params[t.dataset.param] = t.value; });
        $$("[data-local]").forEach((c) => { rc.steps[+c.dataset.local].params.local_only = c.checked; });
        $$("[data-tool]").forEach((c) => {
          const pp = rc.steps[+c.dataset.i].params; pp.tools = (pp.tools || []).filter((x) => x !== c.dataset.tool);
          if (c.checked) pp.tools.push(c.dataset.tool);
        });
      };
      const mv = (i, d) => { keep(); const [st] = rc.steps.splice(i, 1); rc.steps.splice(i + d, 0, st); draw(); };
      $$("[data-up]").forEach((b) => b.addEventListener("click", () => mv(+b.dataset.up, -1)));
      $$("[data-down]").forEach((b) => b.addEventListener("click", () => mv(+b.dataset.down, 1)));
      $$("[data-rm]").forEach((b) => b.addEventListener("click", () => { keep(); rc.steps.splice(+b.dataset.rm, 1); draw(); }));
      $$("[data-add]").forEach((b) => b.addEventListener("click", () => { keep(); const id = b.dataset.add; rc.steps.push({ id, params: { ...(cat[id].params || {}) } }); draw(); }));
      $$("[data-when]").forEach((b) => b.addEventListener("click", () => { keep(); rc.steps[+b.dataset.i].params.when = b.dataset.when; draw(); }));
      $$("[data-local]").forEach((c) => c.addEventListener("change", () => { keep(); draw(); }));
      $("#rsave").addEventListener("click", async () => {
        keep();
        if (!rc.name.trim()) { toast("Give the recipe a name."); $("#rname").focus(); return; }
        try {
          const saved = await api("/recipes", { method: "POST", body: { ...rc, id: recipe.id || undefined } });
          const changed = saved.steps.map((x) => x.id).join() !== rc.steps.map((x) => x.id).join();
          toast(changed ? "Saved. Steps were reordered so nothing is published before your approval." : "Saved.");
          location.hash = "#/recipes";
        } catch (e) { toast(e.message); }
      });
      $("#rdel")?.addEventListener("click", async () => {
        try { await api(`/recipes/${enc(recipe.id)}`, { method: "DELETE" }); toast("Deleted."); location.hash = "#/recipes"; }
        catch (e) { toast(e.message); }
      });
      const sel = $("#rfile");
      if (sel) {
        const fill = (jobs) => {
          sel.innerHTML = jobs.length ? `<option value="">Pick a file…</option>` + jobs.map((j) => `<option value="${h(j.id)}">${h(docTitle(j.name))}</option>`).join("")
            : `<option value="">No files yet: drop one in the Inbox</option>`;
        };
        if (files) fill(files);
        else api("/jobs").then((js) => { files = js.filter((j) => j.status === "done" || j.status === "review").sort((a, b) => b.created_at - a.created_at).slice(0, 30); if (sel.isConnected) fill(files); }).catch(() => fill([]));
        sel.addEventListener("change", () => { $("#rrun").disabled = !sel.value; });
        $("#rrun").addEventListener("click", async () => {
          try {
            const res = await api(`/jobs/${enc(sel.value)}/rerun`, { method: "POST", body: { recipe_id: recipe.id } });
            toast("Running. You'll find the result in the Inbox.");
            location.hash = `#/job/${enc(res.job_id)}`;
          } catch (e) { toast(e.message); }
        });
      }
    };
    draw();
  }

  // ── settings ──────────────────────────────────────────────────────────────
  // which model answers now: the one saved here, or an extension's own for Ask and file reviews
  function modelNow(s) {
    const by = new Map();
    Object.entries((app.state && app.state.answers) || {}).forEach(([w, l]) => by.set(l, [...(by.get(l) || []), w === "ask" ? "Ask" : "file reviews"]));
    const own = [...by].map(([l, works]) => `<strong>${h(l)}</strong> for ${works.join(" and ")}`);
    const here = `<strong>${h(s.model_label || "No AI")}</strong>`;
    if (!own.length) return `In use: ${here}`;
    return `In use: ${own.join(", ")}. ${s.agent_enabled ? `Everything else: ${here}` : "No other model is connected here."}`;
  }
  async function viewSettings() {
    const s = app.state.settings;
    const [pdata, conns, pairing, ldata] = await Promise.all([api("/policy"), api("/connections").catch(() => []), api("/pairing").catch(() => null),
      api("/lessons").catch(() => ({ enabled: false, lessons: [] }))]);
    const p = pdata.policy;
    let provider = s.agent_enabled ? s.provider : "none";
    main.innerHTML = `
      <h1>Settings</h1>
      <p class="lede">Everything is stored on this computer. Changes apply to the next file.</p>

      <h2>Model</h2>
      <div class="card stack">
        <p class="small muted model-now">${modelNow(s)}</p>
        <div class="seg" role="group" aria-label="Provider">${[["openrouter", "OpenRouter"], ["ollama", "Local"], ["none", "No AI"]].map(([v, l]) => `<button type="button" data-prov="${v}" aria-pressed="${(provider === "openai-compatible" ? "ollama" : provider) === v}">${l}</button>`).join("")}</div>
        <div id="provf" class="stack">${providerFields(provider === "openai-compatible" ? "ollama" : provider, s)}</div>
        <div class="row"><button class="btn primary" id="msave" type="button">Save and test</button><span class="small mres" id="mres" role="status" aria-live="polite"></span></div>
        <p class="small muted">Saving checks the model with a tiny message, so you know right away that it works.</p>
      </div>

      ${extSettings.map((x) => `<h2 id="set-${x.name}">${h(x.title)}</h2><div id="set-${x.name}-box"></div>`).join("")}
      <h2 id="spending">Spending</h2>
      <div class="card stack" id="spend-card"><p class="small muted">Checking this month's spend…</p></div>

      <h2>Inbox</h2>
      <div class="card stack">
        ${s.inbox_label ? `<p class="small">Watched folder: <strong>${h(s.inbox_label)}</strong></p><input type="hidden" id="inbox" value="">`
          : `<label class="field">Watched folder<input type="text" id="inbox" value="${h(s.inbox)}" spellcheck="false"></label>`}
        <div class="field">Ask me to review
          <div class="seg" role="group" aria-label="When to ask for review">${[["auto", "When something looks wrong"], ["always", "Every file"], ["off", "Never"]].map(([v, l]) => `<button type="button" data-hitl="${v}" aria-pressed="${s.hitl === v}">${l}</button>`).join("")}</div></div>
        <div><label class="small"><input type="checkbox" id="notify" aria-describedby="notify-note"> Tell me when a file needs my review</label>
          <p class="small muted" id="notify-note" role="status"></p></div>
        <label class="small"><input type="checkbox" id="vision"${s.vision ? " checked" : ""}> Let the model look at page images (needs a vision model; images are not redacted)</label>
        <div class="row"><button class="btn primary" id="isave" type="button">Save</button></div>
      </div>

      <h2>Lessons from your edits</h2>
      <div class="card stack" id="lessons">${lessonsCard(ldata)}</div>

      <h2 id="backup">Backup</h2>
      <div class="card stack" id="backup-card"><p class="small muted">Looking for backups…</p></div>

      <h2>Privacy and safety policy</h2>
      <div class="card stack">
        <p class="small muted">Every AI call, from the agent and from chat, passes this policy first. Saved in <span class="mono">${h(pdata.path)}</span>.</p>
        <div class="field">Mode
          <div class="seg" role="group" aria-label="Policy mode">${[["standard", "Standard"], ["local-only", "Local models only"], ["offline", "No AI at all"]].map(([v, l]) => `<button type="button" data-mode="${v}" aria-pressed="${p.mode === v}">${l}</button>`).join("")}</div></div>
        <label class="small"><input type="checkbox" id="p-pii"${p.redaction.pii ? " checked" : ""}> Hide personal data (emails, phone numbers, IDs) before sending</label>
        <label class="small"><input type="checkbox" id="p-sec"${p.redaction.secrets ? " checked" : ""}> Hide secrets (keys, passwords, tokens) before sending</label>
        <label class="small"><input type="checkbox" id="p-zdr"${p.openrouter.zdr ? " checked" : ""}> OpenRouter: only providers with zero data retention</label>
        <label class="small"><input type="checkbox" id="p-dc"${p.openrouter.data_collection === "deny" ? " checked" : ""}> OpenRouter: never route to providers that train on or store prompts</label>
        <label class="field small">Blocked models (comma separated, * allowed)<input type="text" id="p-block" value="${h(p.models.block.join(", "))}"></label>
        <label class="field small">Allowed models (empty = any)<input type="text" id="p-allow" value="${h(p.models.allow.join(", "))}" placeholder="e.g. anthropic/*, openai/gpt-5*"></label>
        <label class="field small">Keep these folders on this computer (local models only)<input type="text" id="p-local" value="${h(p.folders.filter((f) => f.local_only).map((f) => f.match).join(", "))}" placeholder="e.g. confidential/**"></label>
        <label class="field small">Never send these folders to any AI<input type="text" id="p-nollm" value="${h(p.folders.filter((f) => f.block_llm).map((f) => f.match).join(", "))}" placeholder="e.g. hr/**"></label>
        <label class="field small">Extra patterns to hide (one regular expression per line)<textarea id="p-custom" rows="2">${h(p.redaction.custom_patterns.join("\n"))}</textarea></label>
        <div class="row small"><label>AI calls per file <input type="number" id="p-calls" min="1" max="1000" value="${h(p.limits.max_calls_per_job)}"></label>
          <label>Input tokens per file <input type="number" id="p-tok" min="1000" step="1000" value="${h(p.limits.max_input_tokens_per_job)}"></label></div>
        <div class="row"><button class="btn primary" id="psave" type="button">Save policy</button></div>
      </div>

      <h2>Audit log</h2>
      <div class="card"><p class="small muted">One line per AI call: where it went, how much was sent, what was hidden. Content is not logged.</p><div id="audit"></div></div>

      <h2>Connected tools</h2>
      <div class="card"><ul class="small plain">${conns.map((c) => `<li><span class="dot ${c.installed ? "done" : ""}" aria-hidden="true"></span> <strong>${h(c.name)}</strong>: ${h(c.used_for)} ${c.installed ? "" : '<span class="muted">(not installed)</span>'}</li>`).join("")}</ul></div>

      <h2>Phone</h2>
      <div class="card stack">
        <p>${pairing && pairing.enabled ? "Phone access is on." : "Phone access is off, so the Studio only answers this computer."} Your phone becomes a scanner: it can send pages in, and cannot see your files, answers or settings.</p>
        <div class="row"><button class="btn primary" type="button" data-pair>${PHONE_ICON}Use your phone</button>
          ${pairing && pairing.phones && pairing.phones.length ? `<button class="btn ghost" type="button" id="unpair-all">Unpair all phones</button>` : ""}</div>
        ${pairing && pairing.phones && pairing.phones.length ? `<p class="small muted">${pairing.phones.length} phone${pairing.phones.length === 1 ? "" : "s"} paired: ${h(pairing.phones.map((p) => p.name).join(", "))}.</p>` : ""}
        ${pairing && pairing.enabled && pairing.code ? `<details class="small"><summary>Pair by typing a code instead</summary>
          <p>On the phone, open <span class="mono">http://${h(pairing.address || "<this computer's address>:5001")}/pair?code=${h(pairing.code)}</span>. This code does not expire, so the QR code is safer.</p>
          ${pairing.owner_code ? `<p class="muted">If this computer's own browser is asked to pair (with Docker it arrives over the network), use the owner code instead, which gives full access: <strong class="mono">${h(pairing.owner_code)}</strong>. Never use it on a phone.</p>` : ""}</details>` : ""}
      </div>`;

    $("#unpair-all")?.addEventListener("click", async (ev) => {
      if (!confirm("Unpair every phone? Each one must scan a new QR code to send pages again, and the typed pairing code changes.")) return;
      ev.target.disabled = true;
      try { const r = await api("/pairing/unpair-all", { method: "POST" }); toast(`Unpaired ${r.removed} phone${r.removed === 1 ? "" : "s"}. The typed code changed too.`); viewSettings(); }
      catch (e) { toast(e.message); ev.target.disabled = false; }
    });
    $$("[data-prov]").forEach((b) => b.addEventListener("click", () => {
      provider = b.dataset.prov;
      $$("[data-prov]").forEach((x) => x.setAttribute("aria-pressed", x === b));
      $("#provf").innerHTML = providerFields(provider, app.state.settings);
      bindModelChoice(); bindAgentMode();
    }));
    bindModelChoice(); bindAgentMode();
    const mres = (text, state = "") => { const el = $("#mres"); el.textContent = text; el.className = `small mres ${state}`; };
    $("#provf").addEventListener("input", () => mres(""));
    $$("[data-prov]").forEach((b) => b.addEventListener("click", () => mres("")));
    $("#msave").addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true;
      mres("Saving…", "busy");
      try {
        const r = await api("/setup", { method: "POST", body: collectProvider(provider) });
        await loadState();
        drawSpendCard();
        $(".model-now strong").textContent = app.state.settings.model_label || "No AI";
        if (r.settings && $("#model") && r.settings.model && provider === "openrouter") $("#model").dataset.id = r.settings.model;
        if (!r.settings || !r.settings.agent_enabled) { mres(provider === "none" ? "✓ Saved. No AI is used." : "Saved, but the model is not complete yet.", provider === "none" ? "ok" : "err"); return; }
        mres(`${r.note ? r.note + " " : ""}Testing the connection…`, "busy");
        const t = await api("/test-model", { method: "POST" });
        const saved = r.note ? `${r.note} ` : "";
        mres(t.ok ? `✓ ${saved}Saved and working: ${t.message.replace(/^Connected to /, "")}` : `${saved}Saved, but the test failed. ${t.message}`, t.ok ? "ok" : "err");
      } catch (e) { mres(e.message, "err"); }
      finally { btn.disabled = false; }
    });
    let hitl = s.hitl;
    $$("[data-hitl]").forEach((b) => b.addEventListener("click", () => { hitl = b.dataset.hitl; $$("[data-hitl]").forEach((x) => x.setAttribute("aria-pressed", x === b)); }));
    $("#isave").addEventListener("click", async () => {
      try { await api("/setup", { method: "POST", body: { provider: app.state.settings.provider, inbox: $("#inbox").value, hitl, vision: $("#vision").checked } }); await loadState(); toast("Saved."); }
      catch (e) { toast(e.message); }
    });
    bindNotify();
    bindLessons(ldata);
    drawBackup();
    drawSpendCard();
    Promise.all(extSettings.map(async (x) => { try { await x.fn($(`#set-${x.name}-box`)); } catch (e) { console.error("Studio extension failed", e); } })).then(() => {
      const open = extSettings.find((x) => x.name === route().q.get("open"));
      if (open && route().name === "settings") $(`#set-${open.name}`)?.scrollIntoView({ block: "start" });
    });
    if (route().q.get("spend")) setTimeout(() => $("#spending")?.scrollIntoView({ block: "start" }), 50);
    let mode = p.mode;
    $$("[data-mode]").forEach((b) => b.addEventListener("click", () => { mode = b.dataset.mode; $$("[data-mode]").forEach((x) => x.setAttribute("aria-pressed", x === b)); }));
    const list = (id) => $(id).value.split(",").map((x) => x.trim()).filter(Boolean);
    $("#psave").addEventListener("click", async () => {
      const np = JSON.parse(JSON.stringify(p));
      np.mode = mode;
      np.redaction.pii = $("#p-pii").checked; np.redaction.secrets = $("#p-sec").checked;
      np.redaction.custom_patterns = $("#p-custom").value.split("\n").map((x) => x.trim()).filter(Boolean);
      np.openrouter.zdr = $("#p-zdr").checked; np.openrouter.data_collection = $("#p-dc").checked ? "deny" : "allow";
      np.models.block = list("#p-block"); np.models.allow = list("#p-allow");
      const other = p.folders.filter((f) => !f.local_only && !f.block_llm);
      np.folders = [...other, ...list("#p-local").map((m) => ({ match: m, local_only: true })), ...list("#p-nollm").map((m) => ({ match: m, block_llm: true }))];
      np.limits.max_calls_per_job = +$("#p-calls").value; np.limits.max_input_tokens_per_job = +$("#p-tok").value;
      if (app.spend) { np.limits.monthly_budget_usd = app.spend.cap_source === "studio" ? app.spend.cap : 0; np.limits.stop_at_monthly_cap = app.spend.stop_at_cap; }
      try { await api("/policy", { method: "POST", body: { policy: np } }); toast("Policy saved."); refreshSpend(); } catch (e) { toast(e.message); }
    });
    const audit = await api("/audit?limit=50").catch(() => []);
    $("#audit").innerHTML = audit.length
      ? table(audit.map((a) => ({ time: a.ts, purpose: a.purpose || "", where: `${a.provider || ""} ${a.model || ""}`, sent: a.chars_sent != null ? `${a.chars_sent} chars` : "", hidden: a.redactions ? Object.values(a.redactions).reduce((x, y) => x + y, 0) : 0, cost: a.cost_usd != null ? `~$${(+a.cost_usd).toFixed(4)}` : "", result: a.blocked ? "blocked" : "sent" })), ["time", "purpose", "where", "sent", "hidden", "cost", "result"])
      : `<p class="muted">No AI calls yet.</p>`;
  }

  // ── spending card (Settings) ─────────────────────────────────────────────
  async function drawSpendCard(fresh = false) {
    const box = $("#spend-card");
    if (!box) return;
    const sp = await refreshSpend(fresh ? "?refresh=1" : "");
    if (!sp) { box.innerHTML = `<p class="small muted">Spending could not be loaded. Try again in a moment.</p>`; return; }
    const or = sp.openrouter;
    const source = sp.spent_source === "openrouter"
      ? "From OpenRouter for this key, so it includes any other app that uses the same key."
      : `Counted by Studio from its own AI calls${sp.openrouter_note ? `. ${sp.openrouter_note.replace(/\.$/, "")}` : ""}.`;
    const more = (sp.others || []).map((o) => `<p class="small muted"><strong>${h(o.name)}</strong>: ${h(otherWords(o))} This is apart from the cap here.${o.open ? ` <a href="#/settings?open=${enc(o.open)}">Change the limit</a>` : ""}</p>`).join("");
    const own = sp.cap_source === "studio" ? sp.cap : "";
    box.innerHTML = `
      <div class="spend-head">${ring([sp.pct], true)}<div><p class="spend-amt">${sp.cap ? `${cash(sp.spent)} of ${cash(sp.cap)}` : `${cash(sp.spent)} spent`}</p>
        <p class="small muted">${h(spendWords(sp))} Figures are approximate.</p></div></div>
      <p class="small muted">${h(source)}${sp.spent_source === "openrouter" && sp.studio_spent ? ` Studio's own calls: about ${cash(sp.studio_spent)}.` : ""}</p>
      ${or && or.limit ? `<p class="small muted">OpenRouter limit on this key: ${cash(or.limit)}${or.limit_reset ? ` (resets ${h(or.limit_reset)})` : ""}${or.limit_remaining != null ? `, about ${cash(or.limit_remaining)} left` : ""}.</p>` : ""}
      <label class="field small">Monthly cap in dollars (0 for none)<input type="number" id="cap" min="0" max="100000" step="0.5" inputmode="decimal" value="${h(own)}" placeholder="${or && or.limit ? `${or.limit} (your OpenRouter limit)` : "e.g. 4"}"></label>
      <label class="small"><input type="checkbox" id="cap-stop"${sp.stop_at_cap ? " checked" : ""}> Pause AI calls when the cap is reached</label>
      <p class="small muted">You get a short notice at 50%, 75% and 100% of the cap. With no cap here, your OpenRouter key's monthly limit is used if it has one.</p>
      <div class="row"><button class="btn primary" id="cap-save" type="button">Save cap</button><button class="btn ghost" id="cap-refresh" type="button">Check again</button></div>${more}`;
    $("#cap-save").addEventListener("click", async () => {
      const v = $("#cap").value.trim();
      try {
        const r = await api("/spend", { method: "POST", body: { cap: v === "" ? 0 : +v, stop_at_cap: $("#cap-stop").checked } });
        drawSpend(r); toast(r.cap_source === "studio" ? `Cap saved: ${cash(r.cap)} a month.` : "Cap removed."); drawSpendCard();
      } catch (e) { toast(e.message); }
    });
    $("#cap-refresh").addEventListener("click", () => drawSpendCard(true));
  }

  // ── lessons from your edits (kept on this computer only) ─────────────────
  function lessonsCard(d) {
    const items = d.lessons || [];
    return `
      <label class="small"><input type="checkbox" id="learn"${d.enabled ? " checked" : ""}> Learn from my edits</label>
      <p class="small muted">When you dismiss or change an issue, Studio keeps a short lesson so the reviewer stops repeating it. Lessons stay on this computer, are only used by your own agent, and are never shared.</p>
      <div id="learn-ask" class="row small" hidden></div>
      ${items.length ? `<ul class="plain small lessons">${items.map((x) => `<li class="row"><span>${h(x.text)}</span>
          <button class="btn sm ghost" type="button" data-lesson="${h(x.id)}" aria-label="Delete this lesson">Delete</button></li>`).join("")}</ul>
        <div class="row"><button class="btn sm ghost" type="button" id="lessons-clear">Delete all lessons</button></div>`
        : `<p class="small muted">${d.enabled ? "No lessons yet. They appear here after you dismiss or edit an issue." : "Learning is off."}</p>`}`;
  }

  function bindLessons(d) {
    const box = $("#lessons");
    const redraw = async () => { const nd = await api("/lessons"); box.innerHTML = lessonsCard(nd); bindLessons(nd); };
    $("#learn").addEventListener("change", async (ev) => {
      const cb = ev.currentTarget;
      const on = cb.checked;
      const n = (d.lessons || []).length;
      if (on || !n) {
        try { await api("/lessons", { method: "POST", body: { enabled: on } }); toast(on ? "Learning is on." : "Learning is off."); await redraw(); }
        catch (e) { toast(e.message); cb.checked = !on; }
        return;
      }
      const ask = $("#learn-ask");
      ask.innerHTML = `<span>Also delete your ${n} saved lesson${n === 1 ? "" : "s"}?</span>
        <button class="btn sm" type="button" data-learn-del="1">Delete them</button>
        <button class="btn sm ghost" type="button" data-learn-del="0">Keep them</button>`;
      ask.hidden = false;
      ask.querySelectorAll("[data-learn-del]").forEach((b) => b.addEventListener("click", async () => {
        const del = b.dataset.learnDel === "1";
        try {
          await api("/lessons", { method: "POST", body: { enabled: false, delete: del } });
          toast(del ? "Learning is off and your lessons are deleted." : "Learning is off. Your lessons are kept but not used.");
          await redraw();
        } catch (e) { toast(e.message); }
      }));
    });
    box.querySelectorAll("[data-lesson]").forEach((b) => b.addEventListener("click", async () => {
      try { await api(`/lessons/${enc(b.dataset.lesson)}`, { method: "DELETE" }); toast("Lesson deleted."); await redraw(); }
      catch (e) { toast(e.message); }
    }));
    $("#lessons-clear")?.addEventListener("click", async () => {
      try { await api("/lessons", { method: "DELETE" }); toast("All lessons deleted."); await redraw(); }
      catch (e) { toast(e.message); }
    });
  }

  // ── backup and restore (this computer's owner only) ────────────────────────
  async function drawBackup() {
    const box = $("#backup-card");
    if (!box) return;
    let d;
    try { d = await api("/backups"); }
    catch { box.innerHTML = `<p class="small muted">Backups are made from this computer's own browser.</p>`; return; }
    const size = (n) => n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;
    const when = (n) => n.replace(/^m2lab-backup-(\d{4}-\d{2}-\d{2})-(\d{2})(\d{2})\d{2}.*$/, "$1 $2:$3");
    box.innerHTML = `
      <p class="small muted">One zip with your jobs, projects and chats, lessons, recipes, receipts, the knowledge base and graph,
        settings and policy, and the reports in the outbox. Never your API key or phone pairings. Your original files stay in the inbox.</p>
      <div class="row"><button class="btn primary" id="bk-make" type="button">Make a backup now</button>
        <label class="small"><input type="checkbox" id="bk-out" checked> Include reports and Excel files</label></div>
      ${d.backups.length ? `<ul class="plain small">${d.backups.map((b) => `<li class="row"><span>${h(when(b.name))}${b.name.includes("before-restore") ? " (saved before a restore)" : ""} · ${size(b.bytes)}</span>
          <a class="btn sm ghost" href="/api/studio/backups/${enc(b.name)}" download>Download</a></li>`).join("")}</ul>` : ""}
      <p class="small muted">Saved in <span class="mono">${h(d.folder)}</span>. Copy them somewhere safe, like iCloud Drive or a USB disk.</p>
      <h3 class="small">Restore</h3>
      ${d.pending ? `<p class="small"><strong>A backup from ${h(d.pending.created || "?")} will be restored the next time Studio starts.</strong>
          <button class="btn sm ghost" type="button" id="bk-cancel">Cancel the restore</button></p>`
        : `<p class="small muted">Choose a backup zip. It is checked now and put back when Studio next starts; what is here now is saved first. Your API key and inbox folder stay as they are.</p>
          <div class="row"><input type="file" id="bk-file" accept=".zip,application/zip"><button class="btn sm" type="button" id="bk-restore">Restore at next start</button></div>`}`;
    $("#bk-make").addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true; btn.textContent = "Making the backup…";
      try { const r = await api("/backups", { method: "POST", body: { outputs: $("#bk-out").checked } }); toast(`Backup saved (${size(r.bytes)}).`); await drawBackup(); }
      catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "Make a backup now"; }
    });
    $("#bk-cancel")?.addEventListener("click", async () => {
      try { await api("/restore", { method: "DELETE" }); toast("Restore cancelled."); await drawBackup(); }
      catch (e) { toast(e.message); }
    });
    $("#bk-restore")?.addEventListener("click", async () => {
      const f = $("#bk-file").files[0];
      if (!f) { toast("Choose a backup zip first."); return; }
      const fd = new FormData();
      fd.append("file", f);
      try { const r = await api("/restore", { method: "POST", body: fd }); toast(`Checked: ${r.files} files. Restart Studio to put them back.`, 5000); await drawBackup(); }
      catch (e) { toast(e.message, 5000); }
    });
  }

  // ── boot ──────────────────────────────────────────────────────────────────
  if ("serviceWorker" in navigator && location.protocol !== "file:") {
    navigator.serviceWorker.register("/studio/sw.js", { scope: "/studio" }).catch(() => {});
  }
  bootExtensions();
  render();
})();
