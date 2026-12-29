// Charts with drawing tools, all markets, practice trading, buying pressure and streaks.
// Loaded after app.js and uses its helpers ($, esc, get, usd, cents, clock, plot…).
"use strict";
var store = {get(k, d){ try { return JSON.parse(localStorage.getItem("s33k3r_" + k)) ?? d; } catch (e) { return d; } }, set(k, v){ try { localStorage.setItem("s33k3r_" + k, JSON.stringify(v)); } catch (e) {} }};
const calm = () => matchMedia("(prefers-reduced-motion:reduce)").matches;
const price$ = (v, dp = priceDp(v || 1)) => v == null ? "–" : "$" + v.toLocaleString("en-US", {minimumFractionDigits: dp, maximumFractionDigits: dp});
const COIN = {btc: ["#F7931A", "₿"], eth: ["#8C9EFF", "Ξ"], sol: ["#2FD6B5", "S"], xrp: ["#C9C0E2", "X"], doge: ["#D9B84A", "Ð"], bnb: ["#F0C33C", "B"], hype: ["#7FE3D0", "H"]};
const coinDot = c => `<i class="coinic" style="--cc:${(COIN[c] || ["#9A90BB"])[0]}" aria-hidden="true">${(COIN[c] || ["", "?"])[1]}</i>`;
const dur = s => s < 60 ? Math.round(s) + "s" : s < 3600 ? Math.floor(s / 60) + "m" + (s % 60 ? " " + Math.round(s % 60) + "s" : "") : s < 86400 ? Math.floor(s / 3600) + "h " + Math.round(s % 3600 / 60) + "m" : (s / 86400).toFixed(1) + "d";

function toast(text, kind = ""){
  let box = $("toasts"); if (!box){ box = document.createElement("div"); box.id = "toasts"; box.setAttribute("role", "status"); document.body.append(box); }
  const t = document.createElement("div"); t.className = "toast " + kind; t.textContent = text; box.append(t);
  if (kind === "up" && !calm()) for (let i = 0; i < 14; i++){ const s = document.createElement("i"), a = Math.PI * (1 + i / 13); s.className = "spark"; s.style.cssText = `--x:${Math.cos(a) * (50 + i % 4 * 26)}px;--y:${Math.sin(a) * (40 + i % 3 * 24)}px;--r:${i * 47}deg;background:${i % 3 ? "var(--bot)" : "#F6C560"}`; t.append(s); }
  setTimeout(() => t.classList.add("out"), 5200); setTimeout(() => t.remove(), 5600);
}

// the night sky behind the top bar
function stars(){
  const el = $("stars"), hd = el.parentElement, W = hd.clientWidth, H = hd.clientHeight, x0 = hd.getBoundingClientRect().left, r = (a, b) => a + Math.random() * (b - a);
  if (el.dataset.w === W + "x" + H) return; el.dataset.w = W + "x" + H;
  const nav = document.querySelector("nav").getBoundingClientRect(), coin = $("coin").getBoundingClientRect(), row = coin.top < nav.bottom && nav.top < coin.bottom;
  const from = (row ? nav.right : document.querySelector(".brand").getBoundingClientRect().right) - x0 + 14, to = coin.left - x0 - 44, gap = Math.max(0, to - from);
  const lanes = row ? [[4, 20], [80, 95]] : [[2, 8], [45, 52], [92, 98]];   // above and below the words, never on them
  const small = Math.min(60, Math.round(W / 28)), big = Math.min(9, Math.round(gap / 24)), hue = ["#C9B8FF", "#9B87FF", "#F4F2FF"];
  el.innerHTML = Array.from({length: small}, (_, i) => `<i class="s" style="left:${((i + r(.1, .9)) / small * 100).toFixed(1)}%;top:${r(...lanes[Math.floor(Math.random() * lanes.length)]).toFixed(0)}%;--w:${r(1.4, 2.8).toFixed(1)}px;--o:${r(.5, .95).toFixed(2)};--t:${r(2.4, 6).toFixed(1)}s;--d:-${r(0, 6).toFixed(1)}s"></i>`).join("")
    + Array.from({length: big}, (_, i) => `<i class="b" style="left:${(from + (i + r(.25, .75)) / big * gap).toFixed(0)}px;top:${(row ? r(20, 80) : r(12, 34)).toFixed(0)}%;--w:${r(9, 18).toFixed(0)}px;--c:${hue[i % 3]};--o:1;--r:${r(-20, 20).toFixed(0)}deg;--t:${r(2.6, 5).toFixed(1)}s;--d:-${r(0, 5).toFixed(1)}s"></i>`).join("")
    + `<u style="--x0:${(W * .15).toFixed(0)}px;--x1:${(W * .75).toFixed(0)}px"></u>`;
}
stars(); window.addEventListener("resize", stars); if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { $("stars").dataset.w = ""; stars(); });

// ================================================================= DRAWING
const TOOLS = [["cursor", "Move and select", "M5 3l13 8-6 1.5-3 6z"], ["line", "Trend line", "M5 19L19 5"], ["ray", "Ray: a line that keeps going", "M4 17l7-5M11 12l9-6.5"], ["hline", "Price line", "M3 12h18"], ["vline", "Time line", "M12 3v18"],
  ["rect", "Box", "M4 6h16v12H4z"], ["fib", "Fibonacci levels", "M4 5h16M4 10h16M4 14h16M4 19h16"], ["brush", "Draw freely", "M4 18c4 1 3-5 7-5s2 4 9-7"], ["measure", "Measure a move", "M5 19V5h14M5 5l14 14M14 19h5v-5"]];
const ACTS = [["magnet", "Snap to candle highs and lows", "M6 4v8a6 6 0 0 0 12 0V4h-4v8a2 2 0 0 1-4 0V4z"], ["undo", "Undo (Ctrl+Z)", "M8 5L4 9l4 4M4 9h9a6 6 0 0 1 0 12h-3"], ["redo", "Redo (Ctrl+Shift+Z)", "M16 5l4 4-4 4M20 9h-9a6 6 0 0 0 0 12h3"], ["del", "Delete selected (Del)", "M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13"], ["clear", "Clear all drawings on this coin", "M5 5l14 14M19 5L5 19"]];
const INKS = ["#9B87FF", "#F4F2FF", "#42E29B", "#FB7185", "#F6C560"];
const FIBS = [0, .236, .382, .5, .618, .786, 1];
const Draw = {tool: "cursor", ink: store.get("ink", INKS[0]), magnet: store.get("magnet", false), all: store.get("draw", {}), undo: [], redo: [], sel: null, coin: "btc", v: 0,
  list(c){ return this.all[c] || (this.all[c] = []); },
  mark(c){ this.undo.push([c, JSON.stringify(this.list(c))]); if (this.undo.length > 60) this.undo.shift(); this.redo = []; },
  save(){ this.v++; store.set("draw", this.all); paintTools(); },
  step(from, to){ const h = from.pop(); if (!h) return; to.push([h[0], JSON.stringify(this.list(h[0]))]); this.all[h[0]] = JSON.parse(h[1]); this.sel = null; this.save(); },
  drop(){ if (!this.sel) return; const c = Object.keys(this.all).find(k => this.all[k].some(s => s.id === this.sel)); if (!c) return; this.mark(c); this.all[c] = this.all[c].filter(s => s.id !== this.sel); this.sel = null; this.save(); }};
const glyph = d => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
function buildTools(){
  document.querySelectorAll("[data-tools]").forEach(el => {
    el.innerHTML = TOOLS.map(([k, t, d]) => `<button type="button" data-tool="${k}" title="${t}" aria-label="${t}">${glyph(d)}</button>`).join("") + "<hr>"
      + INKS.map(c => `<button type="button" class="ink" data-ink="${c}" style="--k:${c}" aria-label="Draw in ${{"#9B87FF": "purple", "#F4F2FF": "white", "#42E29B": "green", "#FB7185": "red", "#F6C560": "gold"}[c]}"></button>`).join("") + "<hr>"
      + ACTS.map(([k, t, d]) => `<button type="button" data-act="${k}" title="${t}" aria-label="${t}">${glyph(d)}</button>`).join("");
    el.onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      if (b.dataset.tool) pickTool(b.dataset.tool);
      else if (b.dataset.ink){ Draw.ink = b.dataset.ink; store.set("ink", Draw.ink); const s = Object.values(Draw.all).flat().find(x => x.id === Draw.sel); if (s){ Draw.mark(Draw.coin); s.ink = Draw.ink; } Draw.save(); }
      else ({magnet(){ Draw.magnet = !Draw.magnet; store.set("magnet", Draw.magnet); paintTools(); }, undo(){ Draw.step(Draw.undo, Draw.redo); }, redo(){ Draw.step(Draw.redo, Draw.undo); }, del(){ Draw.drop(); },
        clear(){ if (Draw.list(Draw.coin).length){ Draw.mark(Draw.coin); Draw.all[Draw.coin] = []; Draw.sel = null; Draw.save(); toast(`Cleared your ${NAMES[Draw.coin]} drawings. Undo brings them back.`); } }})[b.dataset.act]();
    };
  });
  paintTools();
}
function pickTool(t){ Draw.tool = t; if (t !== "cursor") Draw.sel = null; Draw.v++; Pane.all.forEach(p => { p.draft = null; }); paintTools(); }
function paintTools(){
  document.querySelectorAll("[data-tool]").forEach(b => b.setAttribute("aria-pressed", b.dataset.tool === Draw.tool));
  document.querySelectorAll("[data-ink]").forEach(b => b.setAttribute("aria-pressed", b.dataset.ink === Draw.ink));
  document.querySelectorAll("[data-act]").forEach(b => { const a = b.dataset.act; if (a === "magnet") b.setAttribute("aria-pressed", Draw.magnet); b.disabled = a === "undo" ? !Draw.undo.length : a === "redo" ? !Draw.redo.length : a === "del" ? !Draw.sel : a === "clear" ? !Draw.list(Draw.coin).length : false; });
  document.querySelectorAll(".dv").forEach(s => s.classList.toggle("on", Draw.tool !== "cursor"));
}
document.addEventListener("keydown", e => {
  if (!Pane.all.some(p => p.seen()) || /INPUT|SELECT|TEXTAREA/.test((e.target || {}).tagName)) return;
  if (e.key === "Escape"){ pickTool("cursor"); Draw.sel = null; Draw.v++; paintTools(); }
  else if (e.key === "Delete" || e.key === "Backspace"){ if (Draw.sel){ e.preventDefault(); Draw.drop(); } }
  else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z"){ e.preventDefault(); e.shiftKey ? Draw.step(Draw.redo, Draw.undo) : Draw.step(Draw.undo, Draw.redo); }
  else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y"){ e.preventDefault(); Draw.step(Draw.redo, Draw.undo); }
});

// ================================================================= ONE CANDLE CHART
const TF = {1: "1s", 5: "5s", 10: "10s", 15: "15s", 30: "30s", 60: "1m", 300: "5m", 900: "15m", 3600: "1h", 14400: "4h", 86400: "1D"};
const MAIN_TF = [1, 10, 15, 60, 300, 900, 3600], MORE_TF = [5, 30, 14400, 86400];
class Pane {
  static all = [];
  constructor(host, cfg, save){
    this.cfg = cfg; this.saveCfg = save || (() => {}); this.bars = []; this.key = ""; this.draft = null; this.el = document.createElement("div"); this.el.className = "cp";
    this.el.innerHTML = `<div class="cph"><label class="coinsel"><span class="ci"></span><span class="sr">Coin</span><select>${Object.keys(COIN).map(c => `<option value="${c}">${NAMES[c]}</option>`).join("")}</select></label>
      <b class="px">–</b><span class="chg"></span><span class="grow"></span>
      <div class="seg tfs" role="group" aria-label="Candle size">${MAIN_TF.map(t => `<button type="button" data-t="${t}">${TF[t]}</button>`).join("")}<select aria-label="More candle sizes"><option value="">More</option>${MORE_TF.map(t => `<option value="${t}">${TF[t]}</option>`).join("")}</select></div></div>
      <div class="ohlc"></div><div class="cpc"><div class="lw"></div><svg class="dv"></svg><div class="cpm">Loading candles…</div></div>`;
    host.append(this.el); this.q = s => this.el.querySelector(s); this.svg = this.q(".dv");
    const [cs, ts] = this.el.querySelectorAll("select"); this.cs = cs; this.ts = ts;
    cs.onchange = () => this.set({coin: cs.value}); ts.onchange = () => ts.value && this.set({tf: +ts.value});
    this.q(".tfs").addEventListener("click", e => { const t = e.target.dataset.t; if (t) this.set({tf: +t}); });
    this.make(); this.input(); Pane.all.push(this); this.paintHead(); this.load(true);
    const loop = () => { if (!this.el.isConnected) return; if (this.seen()) this.draw(); requestAnimationFrame(loop); }; requestAnimationFrame(loop);
  }
  seen(){ return this.el.isConnected && this.el.offsetParent !== null && !document.hidden; }
  destroy(){ Pane.all = Pane.all.filter(p => p !== this); this.chart.remove(); this.el.remove(); }
  set(c){ Object.assign(this.cfg, c); this.saveCfg(); this.bars = []; this.key = ""; this.draft = null; this.shown = null; Draw.coin = this.cfg.coin; paintTools(); this.paintHead(); this.q(".cpm").hidden = false; this.q(".cpm").textContent = "Loading candles…"; this.load(true); }
  paintHead(){
    this.cs.value = this.cfg.coin; this.q(".ci").innerHTML = coinDot(this.cfg.coin); this.ts.value = MORE_TF.includes(this.cfg.tf) ? this.cfg.tf : "";
    this.ts.classList.toggle("on", MORE_TF.includes(this.cfg.tf));
    this.el.querySelectorAll("[data-t]").forEach(b => b.setAttribute("aria-pressed", +b.dataset.t === this.cfg.tf));
  }
  make(){
    const f = t => { const d = new Date(t * 1000), o = {timeZone: "UTC"}; return this.cfg.tf >= 86400 ? d.toLocaleDateString([], {...o, month: "short", day: "numeric"}) : this.cfg.tf >= 3600 ? d.toLocaleString([], {...o, month: "short", day: "numeric", hour: "numeric"}) : d.toLocaleTimeString([], {...o, hour: "numeric", minute: "2-digit", ...(this.cfg.tf < 60 ? {second: "2-digit"} : {})}); };
    this.fmt = f;
    this.chart = LightweightCharts.createChart(this.q(".lw"), {autoSize: true, layout: {background: {color: "transparent"}, textColor: CC.text, fontSize: 12, fontFamily: MONO, attributionLogo: false},
      localization: {timeFormatter: f}, grid: {vertLines: {color: "rgba(154,144,187,.05)"}, horzLines: {color: "rgba(154,144,187,.07)"}},
      rightPriceScale: {borderVisible: false, scaleMargins: {top: .08, bottom: .2}}, timeScale: {borderColor: "rgba(154,144,187,.14)", timeVisible: true, secondsVisible: true, tickMarkFormatter: (t, k) => { const d = new Date(t * 1000), o = {timeZone: "UTC"}; return k <= 2 ? d.toLocaleDateString([], {...o, month: "short", day: "numeric"}) : d.toLocaleTimeString([], {...o, hour: "numeric", minute: "2-digit", ...(k === 4 ? {second: "2-digit"} : {})}).replace(/ [AP]M/, ""); }, rightOffset: 6, barSpacing: 8, minBarSpacing: 1.5},
      crosshair: {mode: 0, vertLine: {color: "rgba(167,142,255,.5)", style: 3, labelBackgroundColor: "#3A2E63"}, horzLine: {color: "rgba(167,142,255,.5)", style: 3, labelBackgroundColor: "#3A2E63"}}});
    this.vol = this.chart.addHistogramSeries({priceScaleId: "", priceLineVisible: false, lastValueVisible: false, priceFormat: {type: "volume"}});
    this.vol.priceScale().applyOptions({scaleMargins: {top: .86, bottom: 0}});
    this.ser = this.chart.addCandlestickSeries({upColor: CC.up, downColor: CC.down, borderVisible: false, wickUpColor: CC.up, wickDownColor: CC.down, priceLineStyle: 2});
    this.chart.subscribeCrosshairMove(p => { const b = p.time != null && p.seriesData ? p.seriesData.get(this.ser) : null; this.hover = b ? {...b, volume: (p.seriesData.get(this.vol) || {}).value} : null; this.readout(); });
  }
  async load(full){
    if (this.busy && !full) return; this.busy = true; const {coin, tf} = this.cfg, n = (this.n = (this.n || 0) + (full ? 1 : 0));
    if (this.full && Date.now() - this.full > 60000) full = true;               // refresh the whole chart once a minute
    const last = this.bars[this.bars.length - 1]; let d;
    try { d = await get(`/api/candles?coin=${coin}&tf=${tf}` + (!full && last ? `&since=${last.time - 2 * tf}` : "")); }
    catch (e) { if (n === this.n){ this.busy = false; if (!this.bars.length) this.q(".cpm").textContent = "The exchange didn't answer. Trying again."; } return; }
    if (n !== this.n || coin !== this.cfg.coin || tf !== this.cfg.tf) return;
    this.busy = false; this.info = d;
    const cv = b => ({...b, time: b.time + TZ}), vv = b => ({time: b.time + TZ, value: b.volume, color: b.close >= b.open ? "rgba(66,226,155,.28)" : "rgba(251,113,133,.28)"});
    if (full || !last){
      this.bars = d.bars; this.full = Date.now(); if (d.bars.length){ const dp = priceDp(d.bars[d.bars.length - 1].close); this.ser.applyOptions({priceFormat: {type: "price", precision: dp, minMove: 10 ** -dp}}); }
      this.ser.setData(d.bars.map(cv)); this.vol.setData(d.bars.map(vv));
    } else for (const b of d.bars){ if (b.time < last.time) continue; const e = this.bars[this.bars.length - 1]; if (b.time === e.time) this.bars[this.bars.length - 1] = b; else if (b.time > e.time) this.bars.push(b); else continue; this.ser.update(cv(b)); this.vol.update(vv(b)); }
    const m = this.q(".cpm"); m.hidden = this.bars.length > 1; if (!m.hidden) m.textContent = tf < 60 && !["btc", "eth", "sol", "xrp", "doge"].includes(coin) ? "Seconds aren't available for this coin. Try 1m." : "Building the first candles…";
    const st = d.round && d.round.strike, line = st ? st : null;
    if (this.tl && (this.tlv !== line)){ this.ser.removePriceLine(this.tl); this.tl = null; }
    if (line && !this.tl){ this.tl = this.ser.createPriceLine({price: line, color: CC.target, lineWidth: 1, lineStyle: 0, axisLabelVisible: true, title: "Target"}); this.tlv = line; }
    const T = this.bars.map(b => b.time), snap = t => { let k = T.length - 1; while (k > 0 && T[k] > t) k--; return T[k]; };
    this.ser.setMarkers((d.calls || []).filter(c => T.length && c.opened_ts >= T[0]).map(c => ({time: snap(c.opened_ts) + TZ, position: c.side === "YES" ? "belowBar" : "aboveBar", shape: c.side === "YES" ? "arrowUp" : "arrowDown", color: CC.bot, text: `Bot: ${c.side === "YES" ? "UP" : "DOWN"} ${cents(c.price)}`})));
    this.head();
  }
  head(){
    const b = this.bars, l = b[b.length - 1]; if (!l) return;
    const p = this.q(".px"), t = price$(l.close); if (p.textContent !== t){ const up = this.shown == null || l.close >= this.shown; p.textContent = t; if (this.shown != null){ p.classList.remove("rise", "fall"); void p.offsetWidth; p.classList.add(up ? "rise" : "fall"); } this.shown = l.close; }
    const c = (l.close / b[0].open - 1) * 100; this.q(".chg").textContent = `${sgn(c)}% in ${dur(l.time - b[0].time + this.cfg.tf)}`; this.q(".chg").className = "chg " + cls(c); this.readout();
  }
  readout(){
    const l = this.hover || this.bars[this.bars.length - 1]; if (!l) return; const dp = priceDp(l.close), n = v => v.toLocaleString("en-US", {minimumFractionDigits: dp, maximumFractionDigits: dp}), left = this.bars.length ? this.bars[this.bars.length - 1].time + this.cfg.tf - Date.now() / 1000 : 0;
    this.q(".ohlc").innerHTML = `<span>Open <b>${n(l.open)}</b></span><span>High <b>${n(l.high)}</b></span><span>Low <b>${n(l.low)}</b></span><span>Close <b class="${l.close >= l.open ? "up" : "down"}">${n(l.close)}</b></span>` + (this.hover || this.cfg.tf < 5 || left < 0 ? "" : `<span class="dim3">New candle in ${dur(Math.max(0, left))}</span>`);
  }
  // time and price <-> pixels, also between candles and past the newest one
  geo(){ const s = this.chart.timeScale(), a = s.logicalToCoordinate(0), b = s.logicalToCoordinate(1); return a == null || b == null || !this.bars.length ? null : {a, w: b - a}; }
  logic(t){ const B = this.bars, tf = this.cfg.tf, n = B.length; if (t <= B[0].time) return (t - B[0].time) / tf; if (t >= B[n - 1].time) return n - 1 + (t - B[n - 1].time) / tf; let lo = 0, hi = n - 1; while (hi - lo > 1){ const m = (lo + hi) >> 1; B[m].time <= t ? lo = m : hi = m; } return lo + (t - B[lo].time) / (B[hi].time - B[lo].time); }
  timeAt(L){ const B = this.bars, tf = this.cfg.tf, n = B.length; if (L <= 0) return B[0].time + L * tf; if (L >= n - 1) return B[n - 1].time + (L - n + 1) * tf; const i = Math.floor(L); return B[i].time + (L - i) * (B[i + 1].time - B[i].time); }
  xy(g, p){ return [g.a + this.logic(p.t) * g.w, this.ser.priceToCoordinate(p.p)]; }
  pt(e, snap = true){
    const r = this.svg.getBoundingClientRect(), g = this.geo(); if (!g) return null; const x = e.clientX - r.left, y = e.clientY - r.top, L = (x - g.a) / g.w; let t = this.timeAt(L), p = this.ser.coordinateToPrice(y);
    if (snap && Draw.magnet){ const b = this.bars[Math.max(0, Math.min(this.bars.length - 1, Math.round(L)))]; const best = [b.open, b.high, b.low, b.close].map(v => [Math.abs(this.ser.priceToCoordinate(v) - y), v]).sort((u, v) => u[0] - v[0])[0]; if (best[0] < 14){ p = best[1]; t = b.time; } }
    return {t, p};
  }
  input(){
    const s = this.svg; let act = null;
    this.el.addEventListener("pointerdown", () => { if (Draw.coin !== this.cfg.coin){ Draw.coin = this.cfg.coin; paintTools(); } }, true);
    const two = k => ["line", "ray", "rect", "fib", "measure"].includes(k);
    const finish = () => { const d = this.draft; this.draft = null; act = null; if (!d) return; Draw.mark(this.cfg.coin); Draw.list(this.cfg.coin).push(d); Draw.tool = "cursor"; Draw.sel = d.id; Draw.save(); };
    s.addEventListener("pointerdown", e => {
      if (e.button) return; const p = this.pt(e); if (!p) return; e.preventDefault(); try { s.setPointerCapture(e.pointerId); } catch (x) {}
      if (Draw.tool !== "cursor"){
        if (this.draft && two(this.draft.k)){ this.draft.pts[1] = p; finish(); return; }              // second click
        this.draft = {id: Date.now().toString(36) + Math.random().toString(36).slice(2, 5), k: Draw.tool, ink: Draw.ink, pts: two(Draw.tool) ? [p, p] : [p]};
        if (Draw.tool === "hline" || Draw.tool === "vline"){ finish(); return; }
        act = {k: "new", x: e.clientX, y: e.clientY}; return;
      }
      const hit = e.target.closest("[data-id]"); if (!hit){ return; }
      const sh = Draw.list(this.cfg.coin).find(q => q.id === hit.dataset.id); if (!sh) return;
      Draw.sel = sh.id; Draw.v++; paintTools(); const g = this.geo(); act = {k: "move", sh, h: hit.dataset.h, x: e.clientX, y: e.clientY, at: sh.pts.map(q => this.xy(g, q)), moved: false};
    });
    s.addEventListener("pointermove", e => {
      if (this.draft && !act && two(this.draft.k)){ this.draft.pts[1] = this.pt(e); return; }
      if (!act) return;
      if (act.k === "new"){ const p = this.pt(e, this.draft.k !== "brush"); if (this.draft.k === "brush") this.draft.pts.push(p); else this.draft.pts[1] = p; this.draft.m = (this.draft.m || 0) + 1; return; }
      const dx = e.clientX - act.x, dy = e.clientY - act.y; if (!act.moved){ if (Math.hypot(dx, dy) < 3) return; act.moved = true; Draw.mark(this.cfg.coin); }
      if (act.h != null) act.sh.pts[+act.h] = this.pt(e); else { const g = this.geo(); act.sh.pts = act.at.map(([x, y]) => ({t: this.timeAt((x + dx - g.a) / g.w), p: this.ser.coordinateToPrice(y + dy)})); }
      Draw.v++;
    });
    s.addEventListener("pointerup", e => {
      if (!act) return; const a = act; act = null;
      if (a.k === "new"){ if (this.draft.k === "brush"){ if (this.draft.pts.length > 2) finish(); else this.draft = null; } else if (Math.hypot(e.clientX - a.x, e.clientY - a.y) > 5) finish(); }   // a short click waits for a second one
      else if (a.moved) Draw.save();
    });
    this.q(".lw").addEventListener("pointerdown", () => { if (Draw.sel){ Draw.sel = null; Draw.v++; paintTools(); } });
  }
  shape(g, d, W, H){
    const P = d.pts.map(q => this.xy(g, q)); if (P.some(q => q[1] == null || !isFinite(q[0]))) return ""; const [a, b = a] = P, sel = d.id === Draw.sel, k = d.ink, dp = priceDp(d.pts[0].p); let path = "", extra = "";
    const label = (x, y, t, end) => `<text x="${x}" y="${y}" fill="${k}" ${end ? 'text-anchor="end"' : ""}>${esc(t)}</text>`;
    if (d.k === "line") path = `M${a}L${b}`;
    else if (d.k === "ray"){ const dx = b[0] - a[0], dy = b[1] - a[1], f = Math.abs(dx) < .01 && Math.abs(dy) < .01 ? 0 : 6000 / Math.hypot(dx, dy); path = `M${a}L${a[0] + dx * f},${a[1] + dy * f}`; }
    else if (d.k === "hline"){ path = `M0,${a[1]}H${W}`; extra = label(6, a[1] - 5, price$(d.pts[0].p, dp)); }
    else if (d.k === "vline"){ path = `M${a[0]},0V${H}`; extra = label(a[0] + 5, H - 8, this.fmt(d.pts[0].t + TZ)); }
    else if (d.k === "brush") path = "M" + P.join("L");
    else {
      const x = Math.min(a[0], b[0]), y = Math.min(a[1], b[1]), w = Math.abs(a[0] - b[0]), h = Math.abs(a[1] - b[1]);
      if (d.k === "fib"){ const lo = d.pts[1].p, up = d.pts[0].p - lo; path = `M${a}L${b}`; extra = FIBS.map((f, i) => { const v = lo + up * f, Y = this.ser.priceToCoordinate(v); return `<path d="M${x},${Y}H${x + Math.max(w, 60)}" stroke="${k}" opacity="${f === .5 || f === .618 ? 1 : .55}"/>` + label(x + Math.max(w, 60) + 6, Y + 4, `${+(f * 100).toFixed(1)}%  ${price$(v, dp)}`); }).join(""); }
      else { path = `M${x},${y}h${w}v${h}h${-w}z`; const up = d.pts[1].p >= d.pts[0].p, c = d.k === "measure" ? (up ? CC.up : CC.down) : k; extra = `<path d="${path}" fill="${c}" opacity=".12" stroke="none"/>`;
        if (d.k === "measure"){ const v = d.pts[1].p - d.pts[0].p, s = Math.abs(d.pts[1].t - d.pts[0].t), t = `${v >= 0 ? "+" : "−"}${price$(Math.abs(v), dp)}, ${sgn(v / d.pts[0].p * 100)}%, ${dur(s)}`, tw = t.length * 6.4 + 16, tx = Math.max(2, Math.min(W - tw - 2, x + w / 2 - tw / 2)), ty = up ? y - 28 : y + h + 6; extra += `<rect x="${tx}" y="${ty}" width="${tw}" height="22" rx="4" fill="#2A2147"/><text x="${tx + tw / 2}" y="${ty + 15}" text-anchor="middle" fill="${c}">${esc(t)}</text>`; } }
    }
    return `<g class="${sel ? "sel" : ""}">${extra}<path d="${path}" stroke="${k}" stroke-width="${sel ? 2.5 : 1.75}" fill="none" stroke-linejoin="round" stroke-linecap="round"/><path data-id="${d.id}" class="hit" d="${path}"/>`
      + (sel && d.k !== "brush" ? P.slice(0, 2).map((q, i) => `<circle data-id="${d.id}" data-h="${i}" class="grip" cx="${d.k === "hline" ? W / 2 : q[0]}" cy="${d.k === "vline" ? H / 2 : q[1]}" r="6" stroke="${k}"/>`).join("") : "") + "</g>";
  }
  draw(){
    const g = this.geo(), l = this.bars[this.bars.length - 1]; if (!g || !l) return;
    const W = this.chart.timeScale().width(), H = this.q(".lw").clientHeight - this.chart.timeScale().height(), y0 = this.ser.priceToCoordinate(l.close), y1 = this.ser.priceToCoordinate(l.close * 1.001);
    const key = [g.a, g.w, y0, y1, W, H, Draw.v, this.bars.length, this.draft && JSON.stringify(this.draft)].join(); if (key === this.key) return; this.key = key;
    this.svg.setAttribute("width", W); this.svg.setAttribute("height", H); let h = ""; const r = this.info && this.info.round;
    if (r && this.cfg.tf <= 60){ const x = Math.max(0, g.a + (this.logic(r.open_ts) - .5) * g.w), x2 = Math.min(W, g.a + (this.logic(r.close_ts) - .5) * g.w); if (x2 > x) h += `<rect class="rnd" x="${x}" y="0" width="${x2 - x}" height="${H}"/>` + (x > 0 ? `<path class="rndl" d="M${x},0V${H}"/><text class="rndt" x="${x + 6}" y="14">Round opened ${esc(clock(r.open_ts))}</text>` : ""); }
    for (const d of Draw.list(this.cfg.coin).concat(this.draft || [])) h += this.shape(g, d, W, H);
    const x = g.a + (this.bars.length - 1) * g.w; if (x > 0 && x < W && y0 != null) h += `<circle class="beat" cx="${x}" cy="${y0}" r="4" style="color:${l.close >= l.open ? CC.up : CC.down}"/>`;
    this.svg.innerHTML = h;
  }
}
setInterval(() => Pane.all.forEach((p, i) => { if (p.seen() && (p.cfg.tf < 60 || Math.floor(Date.now() / 1000) % 2 === 0)) p.load(); else if (p.seen()) p.readout(); }), 1000);

// charts page: 1, 2 or 4 at once
const DESK = store.get("desk", {lay: 1, panes: []});
const DEF = [{coin: "btc", tf: 15}, {coin: "btc", tf: 60}, {coin: "eth", tf: 60}, {coin: "sol", tf: 60}];
let deskPanes = [];
function layDesk(n){
  DESK.lay = n; for (let i = 0; i < 4; i++) DESK.panes[i] = DESK.panes[i] || {...DEF[i]};
  const host = $("panes"); host.className = "panes l" + n; while (deskPanes.length > n) deskPanes.pop().destroy();
  while (deskPanes.length < n) deskPanes.push(new Pane(host, DESK.panes[deskPanes.length], () => store.set("desk", DESK)));
  document.querySelectorAll("[data-lay]").forEach(b => b.setAttribute("aria-pressed", +b.dataset.lay === n)); store.set("desk", DESK); fitDesk(); if (deskPanes[0]) Draw.coin = deskPanes[0].cfg.coin; paintTools();
}
// charts fill what's left of the screen, so the time axis is always in view
function fitDesk(){
  const host = $("panes"); if (!host.offsetParent) return; const wide = innerWidth > 860, n = DESK.lay, room = innerHeight - host.getBoundingClientRect().top - scrollY - 14;
  host.style.setProperty("--ph", wide ? Math.max(n === 4 ? 238 : 380, n === 4 ? (room - 8) / 2 : room) + "px" : "");
}
window.addEventListener("resize", fitDesk); setInterval(fitDesk, 1000);
document.querySelectorAll("[data-lay]").forEach(b => b.onclick = () => layDesk(+b.dataset.lay));
// Live page: a candle size turns the main chart into candles, a round view (15m, 1H, 4H) turns it back
let livePane = null;
function liveCandles(t){
  chartMode("candles");
  if (!livePane){ livePane = new Pane($("livePane"), {coin: (S && S.coin) || "btc", tf: t}); livePane.el.classList.add("solo"); } else if (livePane.cfg.tf !== t) livePane.set({tf: t});
  document.querySelectorAll("[data-ctf]").forEach(b => b.setAttribute("aria-pressed", +b.dataset.ctf === t));
  Draw.coin = livePane.cfg.coin; paintTools(); store.set("live_tf", t);
}
document.querySelectorAll("[data-ctf]").forEach(b => b.onclick = () => liveCandles(+b.dataset.ctf));
document.querySelectorAll("[data-tf]").forEach(b => b.addEventListener("click", () => { store.set("live_tf", 0); chartMode("bot"); }));

// ================================================================= MARKETS
const mkEls = {};
let MK = null;
async function loadMarkets(){ try { MK = await get("/api/markets"); MK.at = Date.now() / 1000; } catch (e) { return; } renderMarkets(); }
function dots(st){ return (st.last || []).map((w, i) => `<i class="${w ? "w" : "l"}" style="--i:${i}">${w ? "✓" : "✗"}</i>`).join(""); }
const runText = st => !st || !st.n ? "No results yet" : `${st.n} ${st.won ? (st.n > 1 ? "wins" : "win") : (st.n > 1 ? "losses" : "loss")}${st.n > 1 ? " in a row" : ""}`;
function openCoin(c){ DESK.panes[0] = {coin: c, tf: (DESK.panes[0] || DEF[0]).tf}; if (deskPanes[0]) deskPanes[0].cfg = DESK.panes[0]; location.hash = "charts"; if (deskPanes[0]) deskPanes[0].set({}); }
// the coin button at the top right: opens any coin's chart (the bot itself stays on the coin it watches)
const pick = $("coin"), menu = $("coinMenu"), showMenu = on => { menu.hidden = !on; pick.setAttribute("aria-expanded", String(on)); };
pick.onclick = () => {
  if (!menu.hidden) return showMenu(false);
  const own = S && S.coin; menu.innerHTML = `<p>Open a chart</p>` + Object.keys(COIN).map(c => `<button type="button" data-coin="${c}">${coinDot(c)}<span>${esc(NAMES[c])}</span>${c === own ? '<em>bot watches this</em>' : ""}</button>`).join("") + '<a href="#markets">Compare all prices</a>';
  showMenu(true); menu.querySelector("button").focus({preventScroll: true});
};
menu.addEventListener("click", e => { const b = e.target.closest("[data-coin]"); if (b) openCoin(b.dataset.coin); if (b || e.target.closest("a")) showMenu(false); });
document.addEventListener("pointerdown", e => { if (!menu.hidden && !e.target.closest(".coinpick")) showMenu(false); });
document.addEventListener("keydown", e => { if (menu.hidden) return; if (e.key === "Escape"){ showMenu(false); pick.focus(); }
  if (e.key === "ArrowDown" || e.key === "ArrowUp"){ const all = [...menu.querySelectorAll("button,a")], i = all.indexOf(document.activeElement); all[(i + (e.key === "ArrowDown" ? 1 : -1) + all.length) % all.length].focus(); e.preventDefault(); } });
function renderMarkets(){
  if (!MK) return; const host = $("mkGrid"), rows = MK.rows.slice().sort((a, b) => (b.bot.running - a.bot.running)); if (!Object.keys(mkEls).length) host.innerHTML = "";
  let live = 0;
  for (const r of rows){
    let el = mkEls[r.coin];
    if (!el){
      el = mkEls[r.coin] = document.createElement("article"); el.className = "mc";
      el.innerHTML = `<header>${coinDot(r.coin)}<h2>${esc(r.name)}</h2><span class="tag" data-k="bot"></span><span class="grow"></span><b class="mt" data-k="left"></b></header><div class="mprog"><i data-k="prog"></i></div>
        <div class="mrow"><div><span>Target</span><b data-k="strike">–</b></div><div><span>Price now</span><b data-k="price">–</b><small data-k="gap"></small></div></div>
        <div class="mside"><div class="u"><span>▲ UP</span><b data-k="ya">–</b></div><div class="d"><span>▼ DOWN</span><b data-k="na">–</b></div></div>
        <div class="mrun"><span class="sdots" data-k="dots"></span><span data-k="run"></span></div><footer><span class="mcall" data-k="call"></span><span class="grow"></span><button type="button" class="btn">Open chart</button></footer>`;
      el.querySelector("button").onclick = () => openCoin(r.coin);
      el.onpointermove = e => { const q = el.getBoundingClientRect(); el.style.setProperty("--mx", e.clientX - q.left + "px"); el.style.setProperty("--my", e.clientY - q.top + "px"); };
    }
    host.append(el); const k = n => el.querySelector(`[data-k=${n}]`), put = (n, t, c) => { const e = k(n); if (e.textContent !== t){ e.textContent = t; if (n === "ya" || n === "na"){ e.classList.remove("tick"); void e.offsetWidth; e.classList.add("tick"); } } if (c !== undefined) e.className = c; };
    const gap = r.price != null && r.strike != null ? r.price - r.strike : null, b = r.bot, c = b.call; r.el = el; if (c) live++;
    put("bot", b.running ? "Bot watching" : "Prices only", "tag " + (b.running ? "main" : "")); put("strike", r.strike == null ? "Not set yet" : price$(r.strike)); put("price", price$(r.price)); put("gap", gap == null ? r.error || "" : `${gap >= 0 ? "▲" : "▼"} ${price$(Math.abs(gap), priceDp(r.price))}`, cls(gap));
    put("ya", r.yes_ask == null ? "–" : cents(r.yes_ask)); put("na", r.no_ask == null ? "–" : cents(r.no_ask));
    if (k("dots").dataset.s !== JSON.stringify(b.streak.last)){ k("dots").dataset.s = JSON.stringify(b.streak.last); k("dots").innerHTML = dots(b.streak); }
    put("run", b.n ? `${runText(b.streak)}. ${b.right} of ${b.n} right, ${sc(b.each)} each` : b.running ? "No finished calls yet" : "The bot isn't on this coin", "dim3");
    put("call", c ? `Bot: ${c.side === "YES" ? "UP" : "DOWN"} at ${cents(c.price)}` : "No call this round", "mcall " + (c ? (c.side === "YES" ? "up on" : "down on") : "")); el.classList.toggle("hot", !!c);
  }
  setText("mkLive", live ? `${live} live ${live === 1 ? "call" : "calls"}` : "No live calls right now"); tickMarkets();
}
function tickMarkets(){
  if (!MK || location.hash !== "#markets") return; const now = MK.now + Date.now() / 1000 - MK.at;
  for (const r of MK.rows){ const el = mkEls[r.coin]; if (!el || !r.close_ts) continue; const l = Math.max(0, r.close_ts - now), t = el.querySelector("[data-k=left]"); t.textContent = l > 0 ? mmss(l) : "Settling"; t.classList.toggle("warn", l < 120); el.querySelector("[data-k=prog]").style.transform = `scaleX(${1 - l / (r.close_ts - r.open_ts)})`; el.querySelector("[data-k=prog]").classList.toggle("late", l < 120); }
}
setInterval(tickMarkets, 250);
setInterval(() => { if (location.hash === "#markets" && !document.hidden) loadMarkets(); }, 4000);

// ================================================================= PRACTICE
const PT = {side: "YES", amt: store.get("practice_amt", 10), st: null, q: null};
document.querySelectorAll("[data-ticket]").forEach((el, i) => {
  el.className = "ticket";
  el.innerHTML = `<div class="tseg" role="group" aria-label="Side"><button type="button" data-side="YES">▲ UP <b data-k="pu"></b></button><button type="button" data-side="NO">▼ DOWN <b data-k="pd"></b></button></div>
    <div class="amts">${[5, 10, 25, 50].map(a => `<button type="button" data-amt="${a}">$${a}</button>`).join("")}<label><span class="sr">Other amount</span>$<input id="ptAmt${i}" type="number" min="1" step="1" inputmode="decimal" placeholder="Other"></label></div>
    <div class="tline"><span>You pay</span><b data-k="pay">–</b></div><div class="tline"><span data-k="winl">If UP wins you get</span><b data-k="win" class="up">–</b></div><div class="perf" aria-hidden="true"></div>
    <button type="button" class="buy" data-k="buy">Buy</button><p class="note" data-k="note"></p><div class="topen" data-k="open"></div>`;
  el.addEventListener("click", async e => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.side){ PT.side = b.dataset.side; quoteTicket(); }
    else if (b.dataset.amt){ PT.amt = +b.dataset.amt; document.querySelectorAll(".ticket input").forEach(x => x.value = ""); store.set("practice_amt", PT.amt); quoteTicket(); }
    else if (b.dataset.sell) act("sell", {id: +b.dataset.sell}, d => toast(`Sold for ${dollars(d.receipt.paid)}. ${money(d.receipt.pnl)}.`, d.receipt.pnl >= 0 ? "up" : "down"));
    else if (b.dataset.k === "buy"){ b.classList.remove("tear"); void b.offsetWidth; b.classList.add("tear"); const w = PT.side === "YES" ? "UP" : "DOWN"; act("buy", {side: PT.side, dollars: PT.amt}, d => toast(`Practice ticket: ${d.receipt.contracts} ${w} at ${cents(d.receipt.price)}.`)); }
  });
  el.querySelector("input").addEventListener("input", e => { const v = +e.target.value; if (v > 0){ PT.amt = v; document.querySelectorAll(".ticket input").forEach(x => { if (x !== e.target) x.value = e.target.value; }); quoteTicket(); } });
});
async function act(what, body, then){
  try { const r = await fetch("/api/practice/" + what, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)}), d = await r.json(); if (!r.ok) throw new Error(d.detail || "That didn't work. Try again."); setPractice(d); then(d); }
  catch (e) { toast(e.message, "down"); }
}
$("ptReset").onclick = () => { const b = $("ptReset"); if (!b.dataset.sure){ b.dataset.sure = 1; b.textContent = "Yes, reset to $100"; setTimeout(() => { delete b.dataset.sure; b.textContent = "Start over"; }, 4000); return; } delete b.dataset.sure; b.textContent = "Start over"; act("reset", {}, () => toast("Fresh start with $100 of practice money.")); };
async function quoteTicket(){ const side = PT.side, amt = PT.amt; try { const q = await get(`/api/practice/quote?side=${side}&dollars=${amt}`); if (side === PT.side && amt === PT.amt) PT.q = q; } catch (e) { PT.q = null; } renderTickets(); }
function setPractice(d){
  const old = PT.st; PT.st = d;
  if (old) for (const o of old.open){ const f = d.done.find(x => x.id === o.id); if (f && f.status !== "sold") toast(`Practice: ${f.side === "YES" ? "UP" : "DOWN"} ${f.status}. ${money(f.pnl)}.`, f.pnl > 0 ? "up" : "down"); }
  setText("ptOpen", d.open.length ? `${d.open.length} open` : `${dollars(d.balance)} to play with`);
  renderTickets(); if (location.hash === "#practice") renderPractice();
}
async function loadPractice(){ try { setPractice(await get("/api/practice")); } catch (e) {} }
function renderTickets(){
  const t = (S && S.tick) || {}, q = PT.q, w = PT.side === "YES" ? "UP" : "DOWN", d = PT.st, ok = q && q.contracts > 0 && S && S.market, poor = d && PT.amt > d.balance;
  document.querySelectorAll(".ticket").forEach(el => {
    const k = n => el.querySelector(`[data-k=${n}]`), put = (n, v) => { if (k(n).textContent !== v) k(n).textContent = v; };
    put("pu", cents(t.yes_ask)); put("pd", cents(t.no_ask));
    el.querySelectorAll("[data-side]").forEach(b => b.setAttribute("aria-pressed", b.dataset.side === PT.side)); el.querySelectorAll("[data-amt]").forEach(b => b.setAttribute("aria-pressed", +b.dataset.amt === PT.amt && !el.querySelector("input").value));
    el.classList.toggle("dn", PT.side === "NO"); put("winl", `If ${w} wins you get`); put("pay", ok ? dollars(q.cost) : "–"); put("win", ok ? `${dollars(q.win)} (${money(q.win - q.cost)})` : "–");
    k("buy").disabled = !ok || poor; put("buy", `Buy ${w} with practice money`);
    put("note", poor ? `You have ${dollars(d.balance)} of practice money left.` : ok ? `${q.contracts} contracts, ${dollars(q.fee)} fee. ${w} has to win ${q.cost / q.contracts > .99 ? "more than 99" : Math.ceil(q.cost / q.contracts * 100)}% of the time just to break even.` : S && S.market ? "Nobody is selling this side at a price your amount can buy." : "Waiting for a round.");
    const h = d ? d.open.map(o => `<div class="tk ${o.side === "YES" ? "u" : "d"}"><div><b>${o.contracts} ${o.side === "YES" ? "UP" : "DOWN"}</b> at ${cents(o.price)}<small>Paid ${dollars(o.cost)}${o.worth != null ? `, worth ${dollars(o.worth)} now` : ", waiting for the result"}</small></div>${o.worth != null ? `<button type="button" class="btn" data-sell="${o.id}">Sell now</button>` : ""}</div>`).join("") : "";
    // rebuild only when a trade opens or closes; a price change just updates its words, so "Sell now" never vanishes mid-press
    const ids = d ? d.open.map(o => o.id + (o.worth != null ? "s" : "w")).join() : "";
    if (k("open").dataset.h !== ids){ k("open").dataset.h = ids; k("open").innerHTML = h; }
    else if (d) k("open").querySelectorAll(".tk small").forEach((x, i) => { const o = d.open[i], w = `Paid ${dollars(o.cost)}${o.worth != null ? `, worth ${dollars(o.worth)} now` : ", waiting for the result"}`; if (x.textContent !== w) x.textContent = w; });
  });
}
function renderPractice(){
  const d = PT.st; if (!d) return; rollText("ptBal", dollars(d.balance), d.balance); setText("ptPnl", d.n ? `${money(d.pnl)} from finished trades` : "You start with $100", d.n ? cls(d.pnl) : "");
  const need = d.n ? d.done.reduce((a, r) => a + r.cost / r.contracts, 0) / d.done.length : null;
  setText("ptWon", d.n ? `${d.wins} of ${d.n}` : "–"); setText("ptNeed", need == null ? "" : `need about ${Math.ceil(need * 100)}% to break even`); setText("ptAvg", d.n ? money(d.pnl / d.n) : "–", d.n ? cls(d.pnl) : ""); setText("ptFees", dollars(d.fees));
  setText("ptStreak", d.n ? runText(d.streak) : "–"); const dh = dots(d.streak); if ($("ptDots").dataset.h !== dh){ $("ptDots").dataset.h = dh; $("ptDots").innerHTML = `<span class="sdots">${dh}</span>`; }
  const c = d.curve, lo = Math.min(...c, d.start), hi = Math.max(...c, d.start), pad = Math.max(2, (hi - lo) * .12);
  plot("ptPlot", {x: Math.max(2, c.length), y: [lo - pad, hi + pad], line: c.length > 1 ? c : [], fmt: dollars, refs: [{v: d.start, text: dollars(d.start), color: "#4A3F70"}], tip: i => i ? `After ${i} ${i > 1 ? "trades" : "trade"}: ${dollars(c[i])}` : "Start", empty: "Your line starts after the first finished trade."});
  $("ptRows").innerHTML = d.done.map(r => `<tr><td>${esc(new Date(r.closed_ts * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}))}</td><td class="${r.side === "YES" ? "up" : "down"}">${r.side === "YES" ? "▲ UP" : "▼ DOWN"}</td><td class="num">${r.contracts}</td><td class="num">${cents(r.price)}</td><td class="num">${dollars(r.cost)}</td><td class="num">${dollars(r.paid)}</td><td class="num ${cls(r.pnl)}">${money(r.pnl)}</td></tr>`).join("") || '<tr><td colspan="7" class="dim">Finished practice trades show up here.</td></tr>';
}
setInterval(() => { const h = location.hash || "#live"; if ((h === "#live" || h === "#practice") && !document.hidden){ quoteTicket(); loadPractice(); } }, 2000);
window.addEventListener("resize", () => { if (location.hash === "#practice") renderPractice(); });

// ================================================================= LIVE EXTRAS (runs after every state update)
function deskState(){
  const p = S.pressure, sh = p && p.share, bar = $("pBar");
  if (sh == null){ setText("pTitle", "Quiet right now", "pt dim"); setText("pUp", "–"); setText("pDn", "–"); setText("pNote", "No trades on Kalshi in the last minute."); bar.style.setProperty("--s", "50%"); bar.className = "pbar off"; }
  else { const u = sh > .6, d = sh < .4; setText("pTitle", u ? "UP buyers pushing" : d ? "DOWN buyers pushing" : "Evenly split", "pt " + (u ? "up" : d ? "down" : "")); rollText("pUp", pct(sh), sh); rollText("pDn", pct(1 - sh), 1 - sh); bar.style.setProperty("--s", Math.max(3, Math.min(97, sh * 100)) + "%"); bar.className = "pbar " + (u ? "u" : d ? "d" : "");
    setText("pNote", `${Math.round(p.up + p.down).toLocaleString()} contracts in ${p.trades} ${p.trades === 1 ? "trade" : "trades"}. Shown for context, not used in calls.`); }
  // Polymarket beside Kalshi. Not in any call: the bot is only recording it
  const P = S.poly, K = S.market || {}, fresh = P && P.up_ask != null;
  $("vsCard").hidden = !P;
  if (P){
    setText("vsKu", cents(K.yes_ask)); setText("vsKd", cents(K.no_ask)); setText("vsPu", cents(P.up_ask)); setText("vsPd", cents(P.down_ask));
    const b = P.best, gap = b && b.cost < 1;
    setText("vsNote", !fresh ? (P.status === "recording" ? "Nobody is selling UP on Polymarket right now." : "Waiting for Polymarket's price for this round.")
      : P.same_start === false ? "The two markets show different start prices this round, so don't compare them."
      : !b ? "Waiting for both start prices before comparing."
      : gap ? `Buying both sides would cost ${(b.cost * 100).toFixed(1)}¢ with fees, to win 100¢. It can vanish before both orders fill. Being recorded, not a call.`
      : `No gap: buying both sides costs ${(b.cost * 100).toFixed(1)}¢ with fees, to win 100¢.`);
  }
  const R = S.recording || {}, bad = R.stopped || [], miss = R.missed;
  setText("rcNow", bad.length ? "Stopped: " + bad.join(", ") : "All good", bad.length ? "down" : "up");
  setText("rcMiss", !miss ? "–" : miss.times ? `${miss.hours < 1 ? Math.round(miss.hours * 60) + " min" : miss.hours.toFixed(1) + " h"} in ${miss.times} ${miss.times === 1 ? "gap" : "gaps"}` : "None", miss && miss.hours >= 1 ? "mono warn" : "mono");
  if (R.on) setText("rcAlert", R.ok === false ? "Can't reach it" : "On", R.ok === false ? "warn" : "up");
  const on = ((calls && calls.strategies) || []).filter(x => x.active), h = on.map(x => `<div class="srow"><span>${esc(x.name)}</span><span class="sdots">${dots(x.streak || {})}</span><b class="${x.streak && x.streak.n ? (x.streak.won ? "up" : "down") : "dim3"}">${runText(x.streak)}</b></div>`).join("");
  if ($("streaks").dataset.h !== h){ $("streaks").dataset.h = h; $("streaks").innerHTML = h; }
  if (!location.hash || location.hash === "#live" || location.hash === "#practice") renderTickets();
}
function deskRoute(p){ if (p === "markets") loadMarkets(); if (p === "charts" && !deskPanes.length) layDesk(DESK.lay || 1); if (p === "practice"){ loadPractice(); quoteTicket(); setTimeout(renderPractice, 0); } if (p === "live" && livePane && !$("candlePane").hidden) livePane.load(true); }
buildTools(); loadPractice(); quoteTicket();
if (store.get("live_tf", 0)) pollState().then(() => liveCandles(store.get("live_tf", 0)));
if (pageNow) deskRoute(pageNow);
