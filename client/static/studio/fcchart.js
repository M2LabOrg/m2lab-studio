/* M2Lab Studio: interactive forecast charts.
 *
 * Plain SVG and DOM, no library and nothing loaded from elsewhere, so it runs under
 * the Studio's CSP. Views: Forecast (history, forecast, 80% and 95% ranges, anomalies),
 * What-if (baseline against each scenario), Breakdown (any node of the hierarchy) and
 * Models (backtest accuracy). Crosshair tooltip, drawing animation, drag-to-zoom and an
 * overview brush, series toggles in the legend, keyboard support and a table view.
 *
 * All names come from user files: they are only ever set with textContent.
 */
(function () {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const STATE = new Map();          // per chart key: view, window, hidden series, node, table
  let uid = 0;
  const reduceMotion = () => window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* ── small helpers ─────────────────────────────────────────────────────── */
  function el(tag, attrs, parent) {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v !== undefined && v !== null) n.setAttribute(k, v);
    if (parent) parent.appendChild(n);
    return n;
  }
  function hel(tag, cls, parent, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    if (parent) parent.appendChild(n);
    return n;
  }
  const isNum = (v) => typeof v === "number" && isFinite(v);
  function fmt(v) {
    if (!isNum(v)) return "–";
    const a = Math.abs(v);
    return v.toLocaleString(undefined, { maximumFractionDigits: a >= 100 ? 0 : a >= 10 ? 1 : 2 });
  }
  function fmtAxis(v, step) {
    const a = Math.max(Math.abs(v), Math.abs(step));
    if (a >= 10000) return new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(v);
    return v.toLocaleString(undefined, { maximumFractionDigits: step < 1 ? 2 : 0 });
  }
  function pct(v) { return isNum(v) ? `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(1)}%` : "–"; }
  function niceTicks(lo, hi, n) {
    if (!(hi > lo)) { hi = lo + 1; }
    const raw = (hi - lo) / n;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map((s) => s * mag).find((s) => s >= raw) || raw;
    const t0 = Math.floor(lo / step) * step;
    const out = [];
    for (let v = t0; out.length < 14; v += step) { out.push(+v.toFixed(10)); if (v >= hi - step * 1e-9) break; }
    return { ticks: out, step };
  }
  function pathOf(xs, ys) {
    let d = "", pen = false;
    for (let k = 0; k < xs.length; k++) {
      if (!isNum(ys[k])) { pen = false; continue; }
      d += `${pen ? "L" : "M"}${xs[k].toFixed(1)},${ys[k].toFixed(1)}`;
      pen = true;
    }
    return d;
  }
  function areaOf(xs, lo, hi) {
    const pts = xs.map((x, k) => [x, lo[k], hi[k]]).filter((p) => isNum(p[1]) && isNum(p[2]));
    if (pts.length < 2) return "";
    return "M" + pts.map((p) => `${p[0].toFixed(1)},${p[2].toFixed(1)}`).join("L")
      + "L" + pts.reverse().map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join("L") + "Z";
  }

  /* ── series for the time views ─────────────────────────────────────────── */
  // Colours are CSS custom properties (see studio.css .fcx), so light and dark are picked there.
  const SCEN = ["--fc-s1", "--fc-s2", "--fc-s3", "--fc-s4", "--fc-s5", "--fc-s6"];
  const DASH = [null, null, null, "6 4", "2 3", "8 3 2 3"];   // past three scenarios: a dash as well as a colour

  function timeModel(d, view, st) {
    const H = d.forecast.values.length;
    let hist = d.history.values, fc = d.forecast.values, bands = d.forecast.bands || {};
    let title = d.target;
    if (view === "nodes") {
      const node = (d.nodes || [])[st.node] || (d.nodes || [])[0];
      hist = node.history; fc = node.forecast; bands = node.bands || {}; title = node.name;
    }
    const nh = hist.length;
    const labels = d.history.labels.slice(-nh).concat(d.forecast.labels);
    const n = labels.length;
    const pad = (arr, at) => { const a = new Array(n).fill(null); arr.forEach((v, k) => { a[at + k] = v; }); return a; };
    const last = hist[nh - 1];
    // forecast lines start at the last actual so the eye follows them out of the history
    const lead = (arr) => { const a = pad(arr, nh); if (isNum(last)) a[nh - 1] = last; return a; };
    const series = [];
    series.push({ id: "hist", name: "Actual", kind: "line", color: "--fc-hist", values: pad(hist, 0), anim: 0 });
    if (view !== "whatif") {
      if (bands["95"]) series.push({ id: "b95", name: "95% range", kind: "band", color: "--fc-band95", key: "--fc-main",
        lo: lead(bands["95"].low), hi: lead(bands["95"].high) });
      if (bands["80"]) series.push({ id: "b80", name: "80% range", kind: "band", color: "--fc-band80", key: "--fc-main",
        lo: lead(bands["80"].low), hi: lead(bands["80"].high) });
    }
    series.push({ id: "fc", name: view === "whatif" ? "Baseline forecast" : "Forecast", kind: "line", color: "--fc-main",
      values: lead(fc), anim: 1, end: true });
    if (view === "whatif") {
      (d.scenarios || []).forEach((s, k) => series.push({ id: `s${k}`, name: s.name, kind: "line", color: SCEN[k % SCEN.length],
        dash: DASH[k % DASH.length], values: lead(s.values), anim: 1, end: true, scen: s }));
    }
    const anomalies = view === "forecast"
      ? (d.anomalies || []).map((a) => ({ i: labels.indexOf(a.label), v: a.value })).filter((a) => a.i >= 0) : [];
    return { labels, n, nh, H, series, anomalies, title };
  }

  function defaultWindow(m, view, narrow) {
    const want = view === "whatif" || narrow ? Math.max(3 * m.H, 24) + m.H : Math.max(10 * m.H, 120) + m.H;
    return [Math.max(0, m.n - want), m.n - 1];
  }

  /* ── the chart ─────────────────────────────────────────────────────────── */
  function mount(host, d, key) {
    if (!host || !d || !d.history || !d.forecast) return;
    const st = STATE.get(key) || { view: "forecast", hidden: {}, node: null, table: false, animated: false, win: {} };
    STATE.set(key, st);
    if (st.node === null && d.nodes && d.nodes.length) {
      const first = d.nodes.findIndex((x) => x.level === 1);
      st.node = first >= 0 ? first : 0;
    }
    const id = ++uid;
    host.textContent = "";
    host.classList.add("fcx");

    // toolbar: views, then node picker, range presets and the table toggle
    const bar = hel("div", "fcx-bar", host);
    const views = [["forecast", "Forecast"]];
    if ((d.scenarios || []).length) views.push(["whatif", "What-if"]);
    if ((d.nodes || []).length > 1) views.push(["nodes", "Breakdown"]);
    if ((d.models || []).length) views.push(["models", "Models"]);
    if (!views.find(([v]) => v === st.view)) st.view = "forecast";
    const seg = hel("div", "fcx-seg", bar);
    seg.setAttribute("role", "tablist");
    seg.setAttribute("aria-label", "Chart view");
    views.forEach(([v, label]) => {
      const b = hel("button", "", seg, label);
      b.type = "button";
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", String(v === st.view));
      b.addEventListener("click", () => { st.view = v; mount(host, d, key); });
    });
    hel("span", "fcx-spacer", bar);
    if (st.view === "nodes") {
      const sel = hel("select", "fcx-node", bar);
      sel.setAttribute("aria-label", "Part of the hierarchy to show");
      const groups = {};
      d.nodes.forEach((nd, k) => {
        const lvl = (d.levels || [])[nd.level] || `Level ${nd.level}`;
        if (!groups[lvl]) { groups[lvl] = hel("optgroup", "", sel); groups[lvl].label = lvl; }
        const o = hel("option", "", groups[lvl], nd.name);
        o.value = String(k);
        if (k === st.node) o.selected = true;
      });
      sel.addEventListener("change", () => { st.node = +sel.value; mount(host, d, key); });
    }
    const timeView = st.view !== "models";
    let presets = null;
    if (timeView) {
      presets = hel("div", "fcx-seg fcx-range", bar);
      presets.setAttribute("role", "group");
      presets.setAttribute("aria-label", "Time range");
    }
    const tbl = hel("button", "fcx-tbtn", bar, st.table ? "Chart" : "Table");
    tbl.type = "button";
    tbl.setAttribute("aria-pressed", String(st.table));
    tbl.addEventListener("click", () => { st.table = !st.table; mount(host, d, key); });

    const fig = hel("div", "fcx-fig", host);
    const legend = hel("div", "fcx-legend", host);
    const tip = hel("div", "fcx-tip", host);
    tip.setAttribute("role", "status");
    tip.hidden = true;

    if (st.view === "models") {
      if (st.table) return modelTable(fig, d);
      drawModels(fig, legend, tip, d, st, id);
      st.animated = true;
      return;
    }

    const m = timeModel(d, st.view, st);
    const wkey = st.view === "nodes" ? "nodes" : st.view;
    const narrow = () => (fig.clientWidth || host.clientWidth || 640) < 520;
    if (!st.win[wkey]) st.win[wkey] = defaultWindow(m, st.view, (host.clientWidth || 640) < 520);
    const span = Math.max(1, m.n - 1);
    const len = { yearly: 1, quarterly: 4, monthly: 12, weekly: 52, daily: 365 }[(d.frequency || "").toLowerCase()] || 12;
    [["Recent", Math.max(2 * len, 3 * m.H) + m.H], ["5 years", 5 * len + m.H], ["All", m.n]].forEach(([label, w], k, arr) => {
      if (k === 1 && (w >= m.n || w <= arr[0][1])) return;
      const b = hel("button", "", presets, label);
      b.type = "button";
      const lo = Math.max(0, m.n - w);
      b.setAttribute("aria-pressed", String(st.win[wkey][0] === lo && st.win[wkey][1] === m.n - 1));
      b.addEventListener("click", () => { st.win[wkey] = [lo, m.n - 1]; mount(host, d, key); });
    });

    if (st.table) return timeTable(fig, m);

    // legend: one toggle per series; identity never rests on colour alone (names + line style)
    m.series.forEach((s) => {
      const b = hel("button", "fcx-key", legend);
      b.type = "button";
      b.setAttribute("aria-pressed", String(!st.hidden[s.id]));
      const sw = hel("span", `fcx-sw ${s.kind}${s.dash ? " dashed" : ""}`, b);
      sw.style.setProperty("--c", `var(${s.kind === "band" ? s.key : s.color})`);
      if (s.kind === "band") sw.style.setProperty("--a", s.id === "b80" ? ".34" : ".16");
      hel("span", "", b, s.name);
      b.addEventListener("click", () => { st.hidden[s.id] = !st.hidden[s.id]; draw(false); });
    });
    if (m.anomalies.length) {
      const b = hel("button", "fcx-key", legend);
      b.type = "button";
      b.setAttribute("aria-pressed", String(!st.hidden.anom));
      hel("span", "fcx-sw dot", b).style.setProperty("--c", "var(--fc-anom)");
      hel("span", "", b, `Anomalies (${m.anomalies.length})`);
      b.addEventListener("click", () => { st.hidden.anom = !st.hidden.anom; draw(false); });
    }
    hel("span", "fcx-hint", legend, "Drag on the chart to zoom · double-click to reset");

    const svg = el("svg", { class: "fcx-main", role: "img", tabindex: "0" }, fig);
    svg.setAttribute("aria-label", `${m.title}: history and ${m.H}-period forecast. Use the arrow keys to read values, + and − to zoom, 0 to reset.`);
    const over = el("svg", { class: "fcx-over", "aria-hidden": "true" }, fig);
    let cursor = null;

    function draw(animate) {
      const W = Math.max(280, fig.clientWidth || 640);
      const Hh = W < 520 ? 230 : 300;
      const [x0, x1] = st.win[wkey];
      const visible = m.series.filter((s) => !st.hidden[s.id]);
      let lo = Infinity, hi = -Infinity;
      visible.forEach((s) => {
        for (let i = Math.floor(x0); i <= Math.ceil(x1); i++) {
          [s.values && s.values[i], s.lo && s.lo[i], s.hi && s.hi[i]].forEach((v) => { if (isNum(v)) { lo = Math.min(lo, v); hi = Math.max(hi, v); } });
        }
      });
      if (!isFinite(lo)) { lo = 0; hi = 1; }
      const padY = (hi - lo) * 0.08 || Math.abs(hi) * 0.1 || 1;
      if (lo >= 0 && lo - padY < 0) lo = 0; else lo -= padY;
      const { ticks, step } = niceTicks(lo, hi + padY, W < 520 ? 4 : 5);
      const y0 = ticks[0], y1 = ticks[ticks.length - 1];
      const tickText = ticks.map((t) => fmtAxis(t, step));
      const L = Math.max(...tickText.map((t) => t.length)) * 7 + 14, R = 56, T = 14, B = 28;
      const pw = W - L - R, ph = Hh - T - B;
      const X = (i) => L + ((i - x0) / Math.max(x1 - x0, 1e-9)) * pw;
      const Y = (v) => T + ph - ((v - y0) / (y1 - y0)) * ph;
      svg.setAttribute("viewBox", `0 0 ${W} ${Hh}`);
      svg.setAttribute("width", W);
      svg.setAttribute("height", Hh);
      svg.textContent = "";
      const defs = el("defs", {}, svg);
      const clip = el("clipPath", { id: `fcx-clip-${id}` }, defs);
      el("rect", { x: L, y: T - 6, width: pw, height: ph + 12 }, clip);

      // grid and y axis (hairlines, solid)
      const gAxis = el("g", { class: "fcx-axis" }, svg);
      ticks.forEach((t, k) => {
        el("line", { x1: L, x2: L + pw, y1: Y(t), y2: Y(t), class: k ? "grid" : "base" }, gAxis);
        const tx = el("text", { x: L - 8, y: Y(t) + 4, "text-anchor": "end" }, gAxis);
        tx.textContent = tickText[k];
      });
      // x labels: about one per 90 px
      const first = Math.ceil(x0), lastI = Math.floor(x1);
      const every = Math.max(1, Math.ceil((lastI - first + 1) / Math.max(2, Math.floor(pw / 90))));
      for (let i = first; i <= lastI; i++) {
        if ((i - first) % every) continue;
        const tx = el("text", { x: X(i), y: Hh - 8, "text-anchor": "middle" }, gAxis);
        tx.textContent = m.labels[i];
      }

      // where the forecast starts: a dashed reference line with its name
      const gData = el("g", { "clip-path": `url(#fcx-clip-${id})` }, svg);
      const xs = m.labels.map((_, i) => X(i));
      if (m.nh - 1 >= x0 && m.nh - 1 <= x1) {
        const xr = X(m.nh - 1);
        el("line", { x1: xr, x2: xr, y1: T, y2: T + ph, class: "fcx-ref" }, svg);
        const t = el("text", { x: xr + 6, y: T + 10, class: "fcx-reflabel" }, svg);
        t.textContent = "Forecast →";
      }
      const anims = [];
      visible.filter((s) => s.kind === "band").forEach((s) => {
        const p = el("path", { d: areaOf(xs, s.lo.map((v) => (isNum(v) ? Y(v) : null)), s.hi.map((v) => (isNum(v) ? Y(v) : null))), class: `fcx-band ${s.id}` }, gData);
        if (animate) anims.push([p, "fade", 650]);
      });
      visible.filter((s) => s.kind === "line").forEach((s) => {
        const p = el("path", { d: pathOf(xs, s.values.map((v) => (isNum(v) ? Y(v) : null))), class: "fcx-line" }, gData);
        p.style.stroke = `var(${s.color})`;
        if (s.dash) p.setAttribute("stroke-dasharray", s.dash);
        if (animate && !s.dash) anims.push([p, "draw", s.anim ? 650 : 0]);
        else if (animate) anims.push([p, "fade", 650]);
      });
      // end markers and the one label worth printing: the last forecast value
      const gDots = el("g", {}, svg);
      visible.filter((s) => s.end).forEach((s, k) => {
        const i = m.n - 1;
        if (i < x0 || i > x1 || !isNum(s.values[i])) return;
        const c = el("circle", { cx: X(i), cy: Y(s.values[i]), r: 4, class: "fcx-dot" }, gDots);
        c.style.fill = `var(${s.color})`;
        if (s.id === "fc") {
          const t = el("text", { x: X(i) + 8, y: Y(s.values[i]) + 4, class: "fcx-endlabel" }, gDots);
          t.textContent = fmtAxis(s.values[i], Math.abs(s.values[i]) / 100);
        }
        if (animate) anims.push([c, "fade", 1250]);
      });
      if (!st.hidden.anom) {
        m.anomalies.forEach((a) => {
          if (a.i < x0 || a.i > x1 || !isNum(a.v)) return;
          const c = el("circle", { cx: X(a.i), cy: Y(a.v), r: 4.5, class: "fcx-anom" }, gDots);
          if (animate) anims.push([c, "fade", 900]);
        });
      }

      // hover layer: crosshair + one tooltip listing every series at that period
      const hair = el("line", { y1: T, y2: T + ph, class: "fcx-hair", visibility: "hidden" }, svg);
      const gHover = el("g", { visibility: "hidden" }, svg);
      const sel = el("rect", { y: T, height: ph, class: "fcx-sel", visibility: "hidden" }, svg);
      const hit = el("rect", { x: L, y: T, width: pw, height: ph, class: "fcx-hit" }, svg);
      const idxAt = (px) => Math.max(Math.ceil(x0), Math.min(Math.floor(x1), Math.round(x0 + ((px - L) / pw) * (x1 - x0))));
      const show = (i) => {
        cursor = i;
        const x = X(i);
        hair.setAttribute("x1", x); hair.setAttribute("x2", x); hair.setAttribute("visibility", "visible");
        gHover.textContent = "";
        gHover.setAttribute("visibility", "visible");
        visible.filter((s) => s.kind === "line" && isNum(s.values[i])).forEach((s) => {
          const c = el("circle", { cx: x, cy: Y(s.values[i]), r: 4, class: "fcx-dot" }, gHover);
          c.style.fill = `var(${s.color})`;
        });
        fillTip(i);
        const box = svg.getBoundingClientRect(), hb = host.getBoundingClientRect();
        const left = box.left - hb.left + (x / W) * box.width;
        tip.hidden = false;
        const tw = tip.offsetWidth;
        tip.style.left = `${Math.min(Math.max(4, left + 14 + tw > hb.width ? left - tw - 14 : left + 14), Math.max(4, hb.width - tw - 4))}px`;
        const ys = visible.flatMap((s) => (s.kind === "line" ? [s.values[i]] : s.kind === "band" ? [s.hi[i], s.lo[i]] : []))
          .filter(isNum).map(Y);
        const scale = box.height / Hh, tipH = tip.offsetHeight / scale;
        const high = ys.length && Math.min(...ys) < T + tipH + 16;
        tip.style.top = `${box.top - hb.top + (high ? Math.max(T, T + ph - tipH - 6) : T) * scale}px`;
      };
      const hide = () => { hair.setAttribute("visibility", "hidden"); gHover.setAttribute("visibility", "hidden"); tip.hidden = true; };
      function fillTip(i) {
        tip.textContent = "";
        hel("div", "fcx-tip-h", tip, `${m.labels[i]}${i >= m.nh ? " · forecast" : ""}`);
        const base = m.series.find((s) => s.id === "fc");
        visible.forEach((s) => {
          if (s.kind === "line" && (!isNum(s.values[i]) || (s.id !== "hist" && i < m.nh))) return;
          if (s.kind === "band" && (!isNum(s.lo[i]) || i < m.nh)) return;
          const row = hel("div", "fcx-tip-r", tip);
          const k = hel("span", `fcx-tk${s.kind === "band" ? " band" : ""}`, row);
          k.style.setProperty("--c", `var(${s.kind === "band" ? s.key : s.color})`);
          hel("strong", "", row, s.kind === "band" ? `${fmt(s.lo[i])} – ${fmt(s.hi[i])}` : fmt(s.values[i]));
          hel("span", "fcx-tip-n", row, s.name);
          if (s.scen && base && isNum(base.values[i]) && base.values[i]) {
            hel("span", "fcx-tip-d", row, pct((s.values[i] / base.values[i] - 1) * 100));
          }
        });
        const an = !st.hidden.anom && m.anomalies.find((a) => a.i === i);
        if (an) hel("div", "fcx-tip-w", tip, "⚠ Unusual value, flagged as an anomaly");
      }
      let drag = null;
      hit.addEventListener("pointerdown", (e) => {
        e.preventDefault();
        const px = toX(e);
        drag = { px, moved: false, pid: e.pointerId };
        hit.setPointerCapture(e.pointerId);
      });
      hit.addEventListener("pointermove", (e) => {
        const px = toX(e);
        if (drag && Math.abs(px - drag.px) > 6) {
          drag.moved = true;
          const a = Math.max(L, Math.min(px, drag.px)), b = Math.min(L + pw, Math.max(px, drag.px));
          sel.setAttribute("x", a); sel.setAttribute("width", b - a); sel.setAttribute("visibility", "visible");
          hide();
          return;
        }
        show(idxAt(px));
      });
      hit.addEventListener("pointerup", (e) => {
        if (!drag) return;
        const px = toX(e);
        sel.setAttribute("visibility", "hidden");
        if (drag.moved) {
          const a = idxAt(Math.min(px, drag.px)), b = idxAt(Math.max(px, drag.px));
          if (b - a >= 3) { st.win[wkey] = [a, b]; drag = null; draw(false); syncPresets(); return; }
        } else {
          show(idxAt(px));
        }
        drag = null;
      });
      hit.addEventListener("pointerleave", () => { if (!drag) hide(); });
      hit.addEventListener("dblclick", () => { st.win[wkey] = defaultWindow(m, st.view, narrow()); draw(false); syncPresets(); });
      function toX(e) { const r = svg.getBoundingClientRect(); return ((e.clientX - r.left) / r.width) * W; }
      svg.onkeydown = (e) => {
        const [a, b] = st.win[wkey];
        let i = cursor === null ? Math.min(m.n - 1, Math.floor(b)) : cursor;
        if (e.key === "ArrowLeft") i = Math.max(Math.ceil(a), i - 1);
        else if (e.key === "ArrowRight") i = Math.min(Math.floor(b), i + 1);
        else if (e.key === "Home") i = Math.ceil(a);
        else if (e.key === "End") i = Math.floor(b);
        else if (e.key === "+" || e.key === "=" || e.key === "-" || e.key === "_") {
          const w = (b - a) * (e.key === "+" || e.key === "=" ? 0.6 : 1.6);
          const c = Math.min(Math.max(i, a), b);
          let na = Math.round(c - w / 2), nb = Math.round(c + w / 2);
          if (nb - na < 4) return;
          na = Math.max(0, na); nb = Math.min(span, nb);
          st.win[wkey] = [na, nb]; cursor = Math.min(Math.max(i, na), nb); draw(false); syncPresets(); e.preventDefault(); return;
        } else if (e.key === "0") { st.win[wkey] = defaultWindow(m, st.view, narrow()); draw(false); syncPresets(); return; }
        else if (e.key === "Escape") { hide(); return; }
        else return;
        e.preventDefault();
        show(i);
      };
      svg.onfocus = () => show(cursor === null ? Math.min(m.n - 1, Math.floor(st.win[wkey][1])) : cursor);
      svg.onblur = hide;

      drawOverview(W);
      if (animate && !reduceMotion()) runAnims(anims);
    }

    // overview with a brush: drag the window, its edges, or draw a new one
    function drawOverview(W) {
      const Ho = 46, L = 8, R = 8, pw = W - L - R;
      over.setAttribute("viewBox", `0 0 ${W} ${Ho}`);
      over.setAttribute("width", W);
      over.setAttribute("height", Ho);
      over.textContent = "";
      const all = m.series.filter((s) => s.kind === "line" && (s.id === "hist" || s.id === "fc"));
      let lo = Infinity, hi = -Infinity;
      all.forEach((s) => s.values.forEach((v) => { if (isNum(v)) { lo = Math.min(lo, v); hi = Math.max(hi, v); } }));
      const X = (i) => L + (i / span) * pw, Y = (v) => 4 + (Ho - 8) * (1 - (v - lo) / Math.max(hi - lo, 1e-9));
      const xs = m.labels.map((_, i) => X(i));
      el("rect", { x: L, y: 2, width: pw, height: Ho - 4, rx: 6, class: "fcx-over-bg" }, over);
      all.forEach((s) => { const p = el("path", { d: pathOf(xs, s.values.map((v) => (isNum(v) ? Y(v) : null))), class: "fcx-over-line" }, over); if (s.id === "fc") p.classList.add("fc"); });
      const [a, b] = st.win[wkey];
      const win = el("rect", { x: X(a), y: 2, width: Math.max(4, X(b) - X(a)), height: Ho - 4, rx: 6, class: "fcx-win" }, over);
      const hl = el("rect", { x: X(a) - 4, y: Ho / 2 - 10, width: 8, height: 20, rx: 3, class: "fcx-handle" }, over);
      const hr = el("rect", { x: X(b) - 4, y: Ho / 2 - 10, width: 8, height: 20, rx: 3, class: "fcx-handle" }, over);
      const idx = (e) => { const r = over.getBoundingClientRect(); return Math.max(0, Math.min(span, Math.round((((e.clientX - r.left) / r.width) * W - L) / pw * span))); };
      let mode = null, start = 0, w0 = null;
      const begin = (md) => (e) => { e.stopPropagation(); mode = md; start = idx(e); w0 = st.win[wkey].slice(); over.setPointerCapture(e.pointerId); };
      win.addEventListener("pointerdown", begin("move"));
      hl.addEventListener("pointerdown", begin("left"));
      hr.addEventListener("pointerdown", begin("right"));
      over.onpointerdown = (e) => { mode = "new"; start = idx(e); w0 = [start, start]; over.setPointerCapture(e.pointerId); };
      over.onpointermove = (e) => {
        if (!mode) return;
        const i = idx(e);
        let [na, nb] = w0;
        if (mode === "move") { const dlt = Math.max(-na, Math.min(span - nb, i - start)); na += dlt; nb += dlt; }
        else if (mode === "left") na = Math.min(i, nb - 3);
        else if (mode === "right") nb = Math.max(i, na + 3);
        else { na = Math.min(start, i); nb = Math.max(start, i); if (nb - na < 3) return; }
        st.win[wkey] = [na, nb];
        draw(false);
      };
      over.onpointerup = () => { if (mode) syncPresets(); mode = null; };
    }
    function syncPresets() {
      if (!presets) return;
      [...presets.children].forEach((b) => b.setAttribute("aria-pressed", "false"));
    }

    draw(!st.animated);
    st.animated = true;
    if ("ResizeObserver" in window) {
      let lastW = fig.clientWidth;
      const ro = new ResizeObserver(() => {
        if (!host.isConnected) { ro.disconnect(); return; }
        if (Math.abs(fig.clientWidth - lastW) < 2) return;
        lastW = fig.clientWidth;
        draw(false);
      });
      ro.observe(fig);
    }
  }

  function runAnims(list) {
    list.forEach(([node, how, delay]) => {
      if (how === "draw" && node.getTotalLength) {
        const len = node.getTotalLength();
        node.style.strokeDasharray = `${len} ${len}`;
        node.style.strokeDashoffset = String(len);
        node.getBoundingClientRect();
        node.style.transition = `stroke-dashoffset 900ms cubic-bezier(.2,.7,.2,1) ${delay}ms`;
        node.style.strokeDashoffset = "0";
        node.addEventListener("transitionend", () => { node.style.strokeDasharray = ""; node.style.transition = ""; }, { once: true });
      } else {
        node.style.opacity = "0";
        node.getBoundingClientRect();
        node.style.transition = `opacity 500ms ease ${delay}ms`;
        node.style.opacity = "";
      }
    });
  }

  /* ── models: backtest accuracy as ranked bars ──────────────────────────── */
  function drawModels(fig, legend, tip, d, st, id) {
    const ms = d.models.filter((x) => isNum(x.mase));
    const W = Math.max(280, fig.clientWidth || 640);
    const row = 30, T = 8, B = 30;
    const labelW = Math.min(W * 0.42, Math.max(...ms.map((x) => x.label.length)) * 6.6 + 12);
    const L = labelW + 8, R = 52, pw = W - L - R;
    const Hh = T + ms.length * row + B;
    const max = Math.max(1.2, ...ms.map((x) => x.mase)) * 1.05;
    const { ticks } = niceTicks(0, max, W < 520 ? 3 : 5);
    const X = (v) => L + (v / ticks[ticks.length - 1]) * pw;
    const svg = el("svg", { class: "fcx-main", viewBox: `0 0 ${W} ${Hh}`, width: W, height: Hh, role: "img" }, fig);
    svg.setAttribute("aria-label", `Backtest accuracy of ${ms.length} models by MASE; lower is better and below 1 beats the seasonal naive benchmark.`);
    const g = el("g", { class: "fcx-axis" }, svg);
    ticks.forEach((t) => {
      el("line", { x1: X(t), x2: X(t), y1: T, y2: Hh - B, class: t ? "grid" : "base" }, g);
      el("text", { x: X(t), y: Hh - 10, "text-anchor": "middle" }, g).textContent = t.toFixed(t < 10 && t % 1 ? 1 : 0);
    });
    const anims = [];
    ms.forEach((x, k) => {
      const y = T + k * row + (row - 18) / 2;
      const name = el("text", { x: L - 10, y: y + 13, "text-anchor": "end", class: x.best ? "fcx-strong" : "" }, svg);
      name.textContent = x.label;
      const w = Math.max(2, X(x.mase) - L);
      // 4px rounded data end, square at the baseline
      const r = Math.min(4, w);
      const bar = el("path", { d: `M${L},${y}h${w - r}q${r},0 ${r},${r}v${18 - 2 * r}q0,${r} -${r},${r}h-${w - r}z`, class: `fcx-mbar${x.best ? " best" : ""}` }, svg);
      bar.style.transformOrigin = `${L}px 0`;
      el("text", { x: L + w + 6, y: y + 13, class: "fcx-val" }, svg).textContent = x.mase.toFixed(2);
      const hit = el("rect", { x: 0, y: T + k * row, width: W, height: row, class: "fcx-hit", tabindex: "0" }, svg);
      hit.setAttribute("aria-label", `${x.label}: MASE ${x.mase.toFixed(2)}`);
      const on = () => {
        bar.classList.add("hover");
        tip.textContent = "";
        hel("div", "fcx-tip-h", tip, x.label + (x.best ? " · chosen" : ""));
        [["MASE", x.mase, 2], ["MAE", x.mae], ["RMSE", x.rmse], ["MAPE", x.mape, 1, "%"], ["80% range hit", x.coverage_80, 0, "%"]].forEach(([n, v, dp, u]) => {
          if (!isNum(v)) return;
          const rr = hel("div", "fcx-tip-r plain", tip);
          hel("strong", "", rr, dp !== undefined ? `${v.toFixed(dp)}${u || ""}` : fmt(v));
          hel("span", "fcx-tip-n", rr, n);
        });
        tip.hidden = false;
        const box = svg.getBoundingClientRect(), hb = fig.parentNode.getBoundingClientRect();
        tip.style.left = `${Math.min(box.left - hb.left + (Math.min(X(x.mase) + 12, W - 180) / W) * box.width, hb.width - tip.offsetWidth - 4)}px`;
        tip.style.top = `${box.top - hb.top + ((y + 24) / Hh) * box.height}px`;
      };
      const off = () => { bar.classList.remove("hover"); tip.hidden = true; };
      hit.addEventListener("pointerenter", on);
      hit.addEventListener("focus", on);
      hit.addEventListener("pointerleave", off);
      hit.addEventListener("blur", off);
      if (!st.animated && !reduceMotion()) anims.push([bar, k]);
    });
    // reference line: the seasonal naive benchmark
    if (ticks[ticks.length - 1] >= 1) {
      el("line", { x1: X(1), x2: X(1), y1: T - 4, y2: Hh - B, class: "fcx-ref" }, svg);
    }
    anims.forEach(([bar, k]) => {
      bar.style.transform = "scaleX(0)";
      bar.getBoundingClientRect();
      bar.style.transition = `transform 700ms cubic-bezier(.2,.7,.2,1) ${k * 40}ms`;
      bar.style.transform = "";
    });
    const k1 = hel("span", "fcx-key static", legend);
    hel("span", "fcx-sw bar", k1).style.setProperty("--c", "var(--fc-main)");
    hel("span", "", k1, "Chosen model");
    const k2 = hel("span", "fcx-key static", legend);
    hel("span", "fcx-sw bar", k2).style.setProperty("--c", "var(--fc-neutral)");
    hel("span", "", k2, "Other models");
    const k3 = hel("span", "fcx-key static", legend);
    hel("span", "fcx-sw ref", k3);
    hel("span", "", k3, "1 = seasonal naive (lower is better)");
  }

  /* ── table views (the same numbers without the chart) ──────────────────── */
  function timeTable(fig, m) {
    const wrap = hel("div", "fcx-tablewrap", fig);
    const t = hel("table", "fcx-table", wrap);
    const cols = m.series.filter((s) => s.kind === "line").concat(m.series.filter((s) => s.kind === "band").reverse());
    const hr = hel("tr", "", hel("thead", "", t));
    hel("th", "", hr, "Period");
    cols.forEach((s) => hel("th", "", hr, s.name));
    const tb = hel("tbody", "", t);
    for (let i = m.n - 1; i >= 0; i--) {
      const r = hel("tr", i >= m.nh ? "fc" : "", tb);
      hel("td", "", r, m.labels[i]);
      cols.forEach((s) => {
        const show = s.kind === "band" ? (i >= m.nh && isNum(s.lo[i]) ? `${fmt(s.lo[i])} – ${fmt(s.hi[i])}` : "")
          : (s.id === "hist" ? i < m.nh : i >= m.nh) && isNum(s.values[i]) ? fmt(s.values[i]) : "";
        hel("td", "", r, show);
      });
    }
  }
  function modelTable(fig, d) {
    const wrap = hel("div", "fcx-tablewrap", fig);
    const t = hel("table", "fcx-table", wrap);
    const hr = hel("tr", "", hel("thead", "", t));
    ["Model", "MASE", "MAE", "RMSE", "MAPE", "80% range hit"].forEach((c) => hel("th", "", hr, c));
    const tb = hel("tbody", "", t);
    d.models.forEach((x) => {
      const r = hel("tr", x.best ? "fc" : "", tb);
      hel("td", "", r, x.label + (x.best ? " (chosen)" : ""));
      hel("td", "", r, isNum(x.mase) ? x.mase.toFixed(2) : "–");
      hel("td", "", r, fmt(x.mae));
      hel("td", "", r, fmt(x.rmse));
      hel("td", "", r, isNum(x.mape) ? `${x.mape.toFixed(1)}%` : "–");
      hel("td", "", r, isNum(x.coverage_80) ? `${x.coverage_80.toFixed(0)}%` : "–");
    });
  }

  window.M2Chart = { mount };
})();
