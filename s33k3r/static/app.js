// s33k3r glass terminal. Plain JS, reads the bot's own API. Every number on screen comes from the bot.
"use strict";
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const get = async url => { const r = await fetch(url); if (!r.ok) throw new Error(r.status); return r.json(); };
const TZ = -new Date().getTimezoneOffset() * 60;                     // chart shows local time
const NAMES = {btc: "Bitcoin", eth: "Ethereum", sol: "Solana", xrp: "XRP", doge: "Dogecoin", bnb: "BNB", hype: "Hyperliquid"};

// ---------------------------------------------------------------- grade-A alerts
let alertsOn = localStorage.getItem("s33k3r_alerts") === "1";
let lastTakeTicker = null;
function beep(){
  try { const a = new (window.AudioContext || window.webkitAudioContext)(), o = a.createOscillator(), g = a.createGain();
    o.connect(g); g.connect(a.destination); o.type = "sine"; o.frequency.value = 880;
    g.gain.setValueAtTime(0.0001, a.currentTime); g.gain.exponentialRampToValueAtTime(0.3, a.currentTime + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, a.currentTime + 0.5); o.start(); o.stop(a.currentTime + 0.55);
  } catch (e) { /* audio unavailable */ }
}
function notify(title, body){
  if (window.Notification && Notification.permission === "granted"){ try { new Notification(title, {body}); } catch (e) {} }
}
function paintAlertBtn(){ const b = $("alertBtn"); if (!b) return;
  b.textContent = alertsOn ? "Alerts on" : "Alerts off"; b.setAttribute("aria-pressed", String(alertsOn)); b.classList.toggle("on", alertsOn); }
document.addEventListener("click", e => {
  if (e.target && e.target.id === "alertBtn"){
    alertsOn = !alertsOn; localStorage.setItem("s33k3r_alerts", alertsOn ? "1" : "0");
    if (alertsOn){ if (window.Notification && Notification.permission === "default") Notification.requestPermission(); beep(); }
    paintAlertBtn();
  }
});

// ---------------------------------------------------------------- formatting
let PDP = 2;                                                         // decimals for this coin's price
const priceDp = p => p >= 1000 ? 2 : p >= 10 ? 3 : 5;
const usd = v => v == null ? "–" : "$" + v.toLocaleString("en-US", {minimumFractionDigits: PDP, maximumFractionDigits: PDP});
const dollars = v => v == null ? "–" : "$" + v.toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const cents = v => v == null ? "–" : Math.round(v * 100) + "¢";
// Number rules (one format everywhere):
//   per-contract results & edges  sc()    → +4.9¢ / −2.8¢   (always signed, 1 decimal)
//   totals                         money() → +$1.03 / −48¢   (signed; dollars once it's $1 or more)
//   prices                         cents() → 52¢             (never signed)
//   odds                           pct()   → 54%
//   plain signed numbers           sgn()   → +8.16 / −0.12   (sign, no arrow — arrows mean direction only)
//   times                          clock() for rounds, ago() for logs and data age
const sc = (v, d = 1) => v == null ? "–" : (v >= 0 ? "+" : "−") + Math.abs(v * 100).toFixed(d) + "¢";
const money = v => v == null ? "–" : Math.abs(v) >= 1 ? (v >= 0 ? "+" : "−") + "$" + Math.abs(v).toFixed(2) : (v >= 0 ? "+" : "−") + Math.abs(v * 100).toFixed(0) + "¢";
const sgn = (v, d = 2) => v == null ? "–" : (v >= 0 ? "+" : "−") + Math.abs(v).toFixed(d);
const ago = ts => { if (ts == null) return "–"; const s = Math.max(0, Date.now() / 1000 - ts);
  return s < 60 ? Math.round(s) + "s ago" : s < 3600 ? Math.round(s / 60) + "m ago" : s < 86400 ? Math.round(s / 3600) + "h ago" : Math.round(s / 86400) + "d ago"; };
const age = s => s == null ? "–" : s < 60 ? Math.round(s) + "s" : s < 3600 ? Math.round(s / 60) + "m" : Math.round(s / 3600) + "h";
const pct = v => v == null ? "–" : Math.round(v * 100) + "%";
const cls = v => v == null ? "" : v >= 0 ? "up" : "down";
const clock = ts => new Date(ts * 1000).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
const clockS = ts => new Date(ts * 1000).toLocaleTimeString([], {hour: "numeric", minute: "2-digit", second: "2-digit"});
// numbers that move: only the digits that changed roll, tinted by direction for a moment
const rolled = {};
function rollText(id, text, val){
  const e = $(id), was = rolled[id]; if (!e) return;
  if (was && was.text === text) return;
  rolled[id] = {text, val};
  if (!was || val == null || was.val == null || was.text.length !== text.length){ e.textContent = text; return; }
  e.innerHTML = `<span class="sr">${esc(text)}</span><span class="roll ${val >= was.val ? "rise" : "fall"}" aria-hidden="true">${[...text].map((ch, i) => `<span${ch !== was.text[i] ? ' class="chg"' : ""}>${esc(ch)}</span>`).join("")}</span>`;
}
const setText = (id, t, c) => { const e = $(id); if (!e) return; e.textContent = t; if (c !== undefined) e.className = c; };

// ---------------------------------------------------------------- pages
const PAGES = ["live", "markets", "charts", "practice", "portfolio", "strategies", "proof", "backtests"];
let pageNow = null;
function moveNav(){                         // slide the highlight under the current page's name
  const a = document.querySelector("nav a.on"), i = document.querySelector(".navind"); if (!a || !i) return;
  i.style.transform = `translate(${a.offsetLeft}px,${a.offsetTop}px)`; i.style.width = a.offsetWidth + "px"; i.style.height = a.offsetHeight + "px";
}
window.addEventListener("resize", moveNav);
if (document.fonts && document.fonts.ready) document.fonts.ready.then(moveNav);
// Owl sweep: a violet line uncovers the new page while the owl's eyes light up. Visual only: the page is
// usable at once. Skipped on first load, for people who ask for less motion, and while a grade-A call is
// live, when nothing should sit between you and the entry price.
function sweep(){
  const el = $("sweep"), m = document.querySelector("main");
  if (!el || (S && S.headline && S.headline.take) || matchMedia("(prefers-reduced-motion:reduce)").matches) return;
  const pg = document.querySelector(".page.on"), r = pg.getBoundingClientRect(), t = el.firstElementChild;
  t.style.left = r.left + "px"; t.style.width = r.width + "px"; t.style.top = document.querySelector("header").offsetHeight + "px";
  el.classList.remove("go"); m.classList.remove("wipe"); void el.offsetWidth;
  el.classList.add("go"); m.classList.add("wipe");
  clearTimeout(sweep.t); sweep.t = setTimeout(() => { el.classList.remove("go"); m.classList.remove("wipe"); }, 1050);
}
function route(){
  const p = PAGES.includes(location.hash.slice(1)) ? location.hash.slice(1) : "live";
  document.querySelectorAll(".page").forEach(s => s.classList.toggle("on", s.dataset.page === p));
  document.querySelectorAll("nav a").forEach(a => { const on = a.dataset.nav === p; a.classList.toggle("on", on); on ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"); });
  moveNav();
  if (pageNow && pageNow !== p) { window.scrollTo(0, 0); sweep(); }
  pageNow = p;
  document.body.classList.add("enter"); clearTimeout(route.t); route.t = setTimeout(() => document.body.classList.remove("enter"), 1600);   // bars grow once when a page opens
  if (window.deskRoute) deskRoute(p);
  if (p === "portfolio") loadMonth();
  if (p === "strategies") loadStrategies();
  if (p === "backtests") loadBacktests();
  if (p === "proof") loadProof();
  if (p === "live" && chart) setTimeout(fitChart, 0);
}
window.addEventListener("hashchange", route);

// ---------------------------------------------------------------- plain English
// Engine notes are written for debugging. This turns them into short sentences for the dashboard,
// and pulls setup problems out into one banner instead of repeating them in every panel.
const SIDE = {YES: "UP", NO: "DOWN"};
function human(n){
  if (!n) return "";
  let s = String(n);
  if (/no trained blend yet/.test(s)) return "Model not trained yet — see the setup note at the top.";
  if (/^not proven yet/.test(s)) return "Watch only until it's proven live.";
  s = s.replace(/^(YES|NO) ([+−-]?[\d.]+¢) skipped: /, (_, side, e) => `${SIDE[side]} has ${e} edge but `);
  s = s.replace(/price (\d+)¢ outside (\d+)–(\d+)¢/, "the price ($1¢) is outside its $2–$3¢ range")
       .replace(/spread (\d+)¢ too wide/, "the spread ($1¢) is too wide")
       .replace(/start price is our estimate, needs ([+\d]+)¢/, "the start price is only an estimate (needs $1¢ edge)")
       .replace(/^outside its time window.*$/, "Not in its time window this round.")
       .replace(/^no side has enough edge$/, "Neither side has enough edge after fees.")
       .replace(/^missing or old data$/, "Prices are missing or stale.")
       .replace(/^moved ([+−-][\d.]+%), needs ≥ ([\d.]+%)$/, "Price moved $1; needs at least $2.");
  return s.charAt(0).toUpperCase() + s.slice(1);
}
function setupIssues(){
  const out = [];
  if (S.old_code !== false)       // an older bot doesn't send this at all
    out.push({id: "restart", title: "Restart the bot", text: "An update is installed, but the old version is still running, so some buttons won't work. Close the recorder's Terminal window, then double-click the S33K3R icon on your Desktop."});
  if ((S.strategies || []).some(x => (x.notes || []).some(n => /no trained blend yet/.test(n))))
    out.push({id: "blend", title: "Optional: train the model", text: "Only the Early blend signal needs it. Recording and the 300-market test don't.", cmd: "python -m s33k3r.blend"});
  const ix = (S.index || {}).status || "";
  if (/needs your Kalshi key/.test(ix))
    out.push({id: "key", title: "Connect your Kalshi key", text: "Prices then come from the BRTI index Kalshi settles on.", link: "#portfolio"});
  return out;
}
function renderSetup(){
  const el = $("setupBar"); if (!el) return;
  let hid = {}; try { hid = JSON.parse(sessionStorage.getItem("s33k3r_setup_hide") || "{}"); } catch (e) {}
  const items = setupIssues().filter(x => !hid[x.id]);
  el.hidden = !items.length;
  if (!items.length) return;
  const sig = items.map(x => x.id).join(",");
  if (el.dataset.sig === sig) return;
  el.dataset.sig = sig;
  el.innerHTML = `<span class="setup-tag">Setup</span>` + items.map(x => `<span class="setup-item"><b>${esc(x.title)}</b> <span class="dim">${esc(x.text)}</span>
      ${x.cmd ? `<code>${esc(x.cmd)}</code>` : ""}${x.link ? `<a href="${x.link}">How →</a>` : ""}</span>`).join("")
    + `<span class="grow"></span><button type="button" class="setup-x" aria-label="Hide for now">✕</button>`;
  el.querySelector(".setup-x").onclick = () => { items.forEach(x => hid[x.id] = 1);
    try { sessionStorage.setItem("s33k3r_setup_hide", JSON.stringify(hid)); } catch (e) {} el.hidden = true; };
}

// ================================================================= LIVE
let S = null, clockBase = null, calls = null, lastOk = 0;
async function pollState(){
  try { S = await get("/api/state"); } catch (e) { setDot("stBot", "bad"); checkStale(); return; }
  lastOk = Date.now() / 1000;
  if (S.tick && S.tick.btc) PDP = priceDp(S.tick.btc);
  clockBase = S.market ? {close: S.market.close_ts, open: S.market.open_ts, at: Date.now() / 1000, now: S.now} : null;
  renderHeader(); renderLive(); renderSetup(); renderMoments(); liveCandle(); if (window.deskState) deskState();
  if (document.body.classList.contains("loading")){ document.body.classList.remove("loading"); hideSplash(); }
}
function setDot(id, kind){ $(id).className = "dot " + (kind || ""); }
function renderHeader(){
  setText("coinName", NAMES[S.coin] || S.coin);
  setDot("stKalshi", S.kalshi_age == null ? "bad" : S.kalshi_age < 15 ? "ok" : "warn");
  setDot("stBot", S.price_age == null ? "bad" : S.price_age < 10 ? "ok" : "warn");
  const ix = S.index || {};
  setDot("stIndex", ix.status === "live" ? "ok" : ix.status === "off" ? "" : "warn");
  setText("stIndexTxt", (ix.id || "Index") + (ix.status === "live" ? "" : ix.status === "off" ? " off" : " · no key"));
  setText("stKalshiAge", age(S.kalshi_age), "age " + (S.kalshi_age == null || S.kalshi_age >= 30 ? "bad" : S.kalshi_age >= 15 ? "warn" : ""));
  setText("stPriceAge", age(S.price_age), "age " + (S.price_age == null || S.price_age >= 15 ? "bad" : S.price_age >= 10 ? "warn" : ""));
  checkStale();
}
// A trading screen must never quietly show old numbers: dim everything and say why.
function checkStale(){
  const now = Date.now() / 1000, gone = lastOk && now - lastOk > 10;
  let msg = "";
  if (!lastOk && S === null) msg = "";
  else if (gone) msg = `Can't reach the bot — last update ${age(now - lastOk)} ago. Is its Terminal window still open? If not, double-click the S33K3R icon on your Desktop.`;
  else if (S && S.price_age != null && S.price_age > 15) msg = `Prices are stale — last exchange price ${age(S.price_age)} ago. Numbers below may be out of date.`;
  else if (S && S.kalshi_age != null && S.kalshi_age > 30) msg = `Kalshi quotes are stale — last quote ${age(S.kalshi_age)} ago. Odds and edges may be out of date.`;
  document.body.classList.toggle("stale", !!msg);
  const el = $("staleBar"); if (!el) return;
  el.hidden = !msg; if (msg && el.textContent !== msg) el.textContent = msg;
}

function bestCall(){
  // the call to show: a strategy saying UP/DOWN beats one waiting; proven strategies before watch-only ones
  const on = (S.strategies || []).filter(s => s.active);
  const isWatch = s => (s.notes || []).some(n => n.startsWith("not proven"));
  const firing = on.filter(s => s.signal === "YES" || s.signal === "NO");
  const pick = firing.find(s => !isWatch(s)) || firing[0];
  if (pick) return {s: pick, watch: isWatch(pick)};
  return {s: on.find(s => s.id === S.primary) || on[0], watch: false, none: true};
}

// Has the grade-A edge gone quiet? Read from the backtest's month-by-month table, so the page never oversells it.
function fade(){
  const ms = (((BLEND || {}).strategy_check || {}).by_month || []), n = a => a.reduce((t, m) => t + ((m.grade_a || {}).n || 0), 0);
  if (ms.length < 6) return null;
  const total = n(ms), recent = n(ms.slice(-3));
  return {total, recent, quiet: total >= 50 && recent < total * .08};
}
function renderLive(){
  const t = S.tick || {}, m = S.market;
  const coin = NAMES[S.coin] || S.coin;
  setText("chartTitle", coin + " price");
  if (!m || t.strike == null){
    setText("tgRound", m ? "Waiting for this round's start price…" : "Waiting for Kalshi's current round…");
    setText("callTitle", "Waiting"); setText("callWhy", "The bot is starting up or Kalshi has no open round right now.");
    return;
  }
  setText("tgRound", `${coin}, ${clock(m.open_ts).replace(/ [AP]M/, "")} to ${clock(m.close_ts)}`);
  setText("tgEst", S.strike_source === "kalshi" ? "" : S.strike_source === "cf index avg" ? "(from the BRTI index)" : "(our estimate until Kalshi posts it)");
  setText("tgTarget", usd(t.strike));
  if ($("chartEmpty") && t.btc != null) $("chartEmpty").hidden = true;
  rollText("tgNow", usd(t.btc), t.btc);
  const dist = t.btc != null ? t.btc - t.strike : null;
  const gapPill = (id, d) => setText(id, d == null ? "–" : (d >= 0 ? "▲ " : "▼ ") + usd(Math.abs(d)) + (d >= 0 ? " above" : " below"),
    "pill mono " + (d == null ? "flat" : d >= 0 ? "up" : "down"));
  gapPill("tgDist", dist);
  // Kalshi's site shows the 60-second average, not the live price: show both, so the two screens can be compared
  const kal = (S.index || {}).avg60;
  $("kalNow").hidden = kal == null;
  $("tgNow").classList.toggle("second", kal != null);
  setText("tgNowLbl", kal == null ? "Now" : "Live price");
  $("tgNowNote").hidden = kal == null;
  if (kal != null){ rollText("tgKal", usd(kal), kal); gapPill("tgKalDist", kal - t.strike); }
  const tm = (t.ind || {}).typical_move;
  if (tm && dist != null){
    setText("railLo", "−" + usd(tm)); setText("railHi", "+" + usd(tm));
    $("railMe").style.left = Math.max(3, Math.min(97, 50 + dist / (2 * tm) * 100)) + "%";
    const r = Math.abs(dist) / tm;
    setText("railText", `The lead is ${r.toFixed(2)}× a normal move for the time left. ` +
      (r < 0.3 ? "Basically a coin flip." : r < 1 ? "Leaning, but it can still flip." : "A strong lead."));
    setText("tgText", dist >= 0
      ? `UP wins if the last-minute average ends above the target. It's above by ${usd(Math.abs(dist))} right now.`
      : `DOWN wins if the last-minute average ends below the target. It's below by ${usd(Math.abs(dist))} right now.`);
  }
  // the call: the Early blend "headline" drives it. A call stays on the card until the round ends.
  const H = S.headline, sig0 = H && H.signal, firing = sig0 === "YES" || sig0 === "NO", take = !!(H && H.take), word = sig0 === "YES" ? "UP" : "DOWN";
  const f = fade(), C = S.call && S.call.side ? S.call : null;
  let title, dot = "", why = "", grade = H ? H.grade : null;
  setText("callEyebrow", H ? "Early blend · main signal" : "The bot's call");
  if (take){
    title = `Grade A: ${word}`; dot = sig0 === "YES" ? "ok" : "bad";
    why = f && f.quiet ? `Watch only. These made +5¢ a contract over the full-year test, but only ${f.recent} of ${f.total} came in the last 3 months.`
      : "Watch only until it's proven live. These made about +5¢ a contract in the full-year test.";
  } else if (C){
    title = `${C.grade === "A" ? "Grade A" : "Called"}: ${C.side === "YES" ? "UP" : "DOWN"}`; grade = C.grade; dot = C.side === "YES" ? "ok" : "bad";
    why = C.grade === "A" ? "This round's call. Watch only until it's proven live." : "This round's call. It isn't grade A, so the bot is only watching it.";
  } else if (H && firing){ title = `${word} leaning`; dot = "warn"; why = `Not a grade-A setup${grade ? " (grade " + grade + ")" : ""}, so the bot is only watching this one.`; }
  else if (H && sig0 === "STALE"){ title = "Prices are stale"; dot = "bad"; why = "No fresh prices right now, so no call."; }
  else if (H){
    const n = clockBase ? clockBase.close - (clockBase.now + (Date.now() / 1000 - clockBase.at)) : 0, w = DL && DL.window, missed = w && n < w[0], first = (H.notes || [])[0] || "";
    title = missed ? "No call this round" : "Waiting for a grade-A setup";
    why = /no trained blend/.test(first) ? human(first) : missed ? "The bot only enters early in a round, and nothing was good enough. Next chance is the next round."
      : w && n > w[1] ? `The bot starts looking at ${clock(clockBase.close - w[1])}, once the round settles in.` : human(first) || "Early blend only acts in the first few minutes of each 15-minute round.";
  } else {
    const {s, watch, none} = bestCall(), sg = s && s.signal; grade = s && s.grade;
    if (!s){ title = "No strategy is switched on"; why = "Switch one on in Strategies."; }
    else if (sg === "STALE"){ title = "Prices are stale"; dot = "bad"; why = "The bot can't see fresh prices right now, so it won't make a call."; }
    else if (none){ title = sg === "WAIT" ? "Waiting for its moment" : "Stay out this round"; why = human((s.notes || [])[0]) || reasonFor(s, t); }
    else { title = (sg === "YES" ? "UP" : "DOWN") + " looks good"; dot = watch ? "warn" : sg === "YES" ? "ok" : "bad";
      why = `${s.name}: edge ${sc(sg === "YES" ? s.edge_yes : s.edge_no)} after fees.` + (watch ? " Not proven yet, so watch only." : ""); }
  }
  // a plain reason beats "waiting": only while the bot could still have called this round
  const K = S.skip;
  if (K && !take && !C && !/^No call|^No strategy|looks good$/.test(title)){ title = `Skip: ${K.short}`; why = K.why; dot = K.short === "price is old" ? "bad" : ""; }
  setText("callTitle", title); setDot("callDot", dot); $("callDot").style.width = $("callDot").style.height = "11px";
  setText("callWhy", why);
  $("takePill").hidden = !take; $("callBar").classList.toggle("take", take); $("callBar").classList.toggle("called", !!C || take);
  const cg = $("callGrade");
  cg.hidden = !grade; if (grade){ cg.textContent = grade; cg.className = "grade " + grade.toLowerCase(); }
  $("callBox").hidden = !C || take; $("callVerdict").hidden = !C;
  if (C){
    const w = C.side === "YES" ? "UP" : "DOWN", now = cents(C.now_ask);
    setText("cbAt", clock(C.opened_ts)); setText("cbPrice", cents(C.price)); setText("cbPays", C.pays.toFixed(2) + "x"); setText("cbChance", pct(C.chance));
    rollText("cbNow", cents(C.now_ask), C.now_ask);
    setText("callVerdict", ({none: `Nobody is selling ${w} right now.`, late: `Too late to buy. ${w} costs ${now} now, and it only made sense at ${cents(C.max_price)} or less.`,
      open: `${w} costs ${now} now. The call still holds at ${cents(C.max_price)} or less.`,
      passed: `The moment to buy has passed. ${w} costs ${now} now` + (C.chance == null ? "." : `, and the bot gives it a ${pct(C.chance)} chance.`)})[C.status], "cv" + (C.status === "open" ? "" : " late"));
  }
  $("takeBox").hidden = !take;
  if (take){
    $("tbSide").innerHTML = `<span class="eyebrow">How to enter · ${word} side</span>`;
    setText("tbMax", cents(H.max_price)); setText("tbLimit", cents(H.maker_price)); setText("tbAsk", cents(H.taker_price));
    setText("tbLimitEdge", H.maker_edge == null ? "maker" : sc(H.maker_edge) + " edge", "small " + cls(H.maker_edge)); setText("tbAskEdge", H.edge == null ? "taker" : sc(H.edge) + " edge", "small " + cls(H.edge));
  }
  const mt = $("makerTip"); mt.hidden = !(!take && !C && firing && H.maker_price != null);
  if (!mt.hidden) mt.innerHTML = `<b>Better entry:</b> a limit order at <b>${cents(H.maker_price)}</b> has ${sc(H.maker_edge)} edge. Buying now at ${cents(H.taker_price)} has ${sc(H.edge)}. A limit order may not fill.`;
  if (take && m.ticker !== lastTakeTicker){ lastTakeTicker = m.ticker;      // alert once per round
    if (alertsOn){ beep(); notify(`s33k3r: grade-A call, ${word}`, `Limit about ${cents(H.maker_price != null ? H.maker_price : H.taker_price)}. Watch only until proven.`); } }
  const k = S.mid, o = t.p_fair;
  setText("kTxt", k == null ? "–" : pct(k) + " UP"); $("kBar").style.width = k == null ? "0" : (k * 100) + "%";
  setText("oTxt", o == null ? "–" : pct(o) + " UP"); $("oBar").style.width = o == null ? "0" : (o * 100) + "%";
  $("upLbl").innerHTML = `<span class="up">▲ UP</span> <span class="dim3">at ${cents(t.yes_ask)}</span>`;
  $("dnLbl").innerHTML = `<span class="down">▼ DOWN</span> <span class="dim3">at ${cents(t.no_ask)}</span>`;
  setText("upEdge", sc(t.edge_yes), "mono " + (t.edge_yes == null ? "" : t.edge_yes >= 0 ? "up" : "down"));
  setText("dnEdge", sc(t.edge_no), "mono " + (t.edge_no == null ? "" : t.edge_no >= 0 ? "up" : "down"));
  const be = S.breakeven || {};
  setText("upNeed", be.yes == null ? "" : `Must win ${needPct(be.yes)} to break even`);
  setText("dnNeed", be.no == null ? "" : `Must win ${needPct(be.no)} to break even`);
  // what the bot sees
  const ahead = o == null ? null : Math.max(o, 1 - o);
  const flip = ahead == null ? null : 1 - ahead;
  setText("dFlip", flip == null ? "–" : pct(flip) + (flip > 0.4 ? ", high" : flip > 0.2 ? ", medium" : ", low"));
  const cf = $("callFlip");
  if (flip == null) { cf.hidden = true; }
  else { cf.hidden = false; setText("callFlipN", pct(flip) + (flip > 0.4 ? " · high" : flip > 0.2 ? " · medium" : " · low"), "mono " + (flip > 0.4 ? "warn" : "")); }
  const tr = S.trends || {};
  $("dTrend").innerHTML = ["1m", "3m", "5m", "15m"].map(k2 => {
    const v = tr[k2]; return `<span class="${v === "up" ? "up" : v === "down" ? "down" : ""}">${k2} ${v === "up" ? "▲" : v === "down" ? "▼" : v === "flat" ? "flat" : "–"}</span>`;
  }).join("");
  const ind = t.ind || {};
  setText("dRsi", ind.rsi == null ? "–" : ind.rsi.toFixed(1) + (ind.rsi >= 70 ? ", high" : ind.rsi <= 30 ? ", low" : ", neutral"));
  const mh = S.macd_hist;
  setText("dMacd", sgn(mh), "mono " + cls(mh));
  const vv = ind.vs_vwap != null && t.btc ? ind.vs_vwap / t.btc : null;
  setText("dVwap", vv == null ? "–" : sgn(vv * 100, 3) + "%", "mono " + cls(vv));
  const b = S.book;
  if (b && b.yes && b.no){
    const dy = b.yes.reduce((a, r) => a + r[1], 0), dn = b.no.reduce((a, r) => a + r[1], 0), share = dy / Math.max(dy + dn, 1);
    setText("dBook", share > 0.6 ? `▲ UP-heavy · ${Math.round(share * 100)}%` : share < 0.4 ? `▼ DOWN-heavy · ${Math.round((1 - share) * 100)}%` : "Balanced",
      share > 0.6 ? "mono up" : share < 0.4 ? "mono down" : "mono");
  } else setText("dBook", "–");
  const fl = S.flow;
  if (fl && fl.yes_share != null){
    const lean = fl.yes_share > 0.58 ? "UP" : fl.yes_share < 0.42 ? "DOWN" : "even";
    const cl = fl.yes_share > 0.58 ? "up" : fl.yes_share < 0.42 ? "down" : "";
    setText("dFlow", `${(fl.yes_share * 100).toFixed(0)}% UP · ${fl.trades} trades → ${lean}`, cl);
  } else setText("dFlow", fl ? `${fl.trades || 0} trades` : "–");
  setText("dSrc", t.price_source === "cf index" ? (S.index.id || "Index") + " · settles" : Object.keys(t.btc_sources || {}).length + "-exchange median");
  setText("dRec", `${(S.flow_rows || 0).toLocaleString()} flow · ${(S.book_rows || 0).toLocaleString()} book saved`);
  // strategies right now
  const all = S.strategies || [];
  setText("sCount", `${all.filter(x => x.active).length} on, ${all.filter(x => !x.active).length} off`);
  const offNames = all.filter(x => !x.active).map(x => x.name);
  const rec = Object.fromEntries(((calls && calls.strategies) || []).map(x => [x.id, x]));
  $("sGrid").innerHTML = all.filter(x => x.active).map(x => {
    const w = (x.notes || []).some(n => n.startsWith("not proven")) && x.id !== "early_blend";
    const firing = x.signal === "YES" || x.signal === "NO";
    const state = firing ? (x.signal === "YES" ? ["up", "▲ UP"] : ["down", "▼ DOWN"])
                : x.signal === "WAIT" ? ["idle", "Waiting"] : x.signal === "STALE" ? ["warn", "Stale"] : ["idle", "No trade"];
    const note = human((x.notes || []).filter(n => !n.startsWith("not proven"))[0])
      || (firing ? `Edge ${sc(x.signal === "YES" ? x.edge_yes : x.edge_no)} after fees` : human(reasonFor(x, {}).replace(x.name + ": ", "")));
    const gr = firing && x.grade ? `<span class="grade xs ${x.grade.toLowerCase()}">${x.grade}</span>` : "";
    const r = rec[x.id] || {};
    const head = x.id === "early_blend" ? '<span class="tag acc" title="drives the main signal">main signal</span>' : w ? '<span class="tag watch">watch only</span>' : "";
    return `<tr><th scope="row"><span class="sdot ${state[0]}"></span>${esc(x.name)} ${head}</th>
      <td><span class="state ${state[0]}">${state[1]}</span> ${gr}</td>
      <td class="dim why">${esc(note)}</td>
      <td class="num">${r.calls ? `${r.right}/${r.calls} · <span class="${cls(r.per_contract)}">${sc(r.per_contract)}</span>` : '<span class="dim3">no calls yet</span>'}</td></tr>`;
  }).join("") || '<tr><td colspan="4" class="dim">Nothing is switched on, so the bot makes no calls.</td></tr>';
  setText("sOff", offNames.length ? "Switched off: " + offNames.join(", ") : "");
}

// rounded up, so "break even" is never understated
const needPct = x => x > .99 ? "over 99%" : Math.ceil(x * 100 - 1e-9) + "%";

function reasonFor(s, t){
  // fill in when a strategy says "no trade" without a note: compare the best edge with what it needs
  if (s.signal === "WAIT") return `${s.name}: not in its time window this round.`;
  const best = Math.max(s.edge_yes ?? -9, s.edge_no ?? -9), need = s.id === S.primary ? (S.settings || {}).min_edge : null;
  if (best > -9 && need != null) return `${s.name}: best edge ${sc(best)} after fees, needs ${Math.round(need * 100)}¢.`;
  if (best > -9) return `${s.name}: best edge ${sc(best)} after fees, not enough for its rules.`;
  return `${s.name}: no side has enough edge after fees.`;
}

const mmss = s => Math.floor(s / 60) + ":" + String(Math.floor(s % 60)).padStart(2, "0");
function tickClock(){
  if (!clockBase) return;
  const now = clockBase.now + (Date.now() / 1000 - clockBase.at);
  const left = Math.max(0, clockBase.close - now), span = Math.max(60, clockBase.close - clockBase.open);
  setText("ringTime", Math.floor(left / 60) + ":" + String(Math.floor(left % 60)).padStart(2, "0"));
  const H = S && S.headline;
  if (H && H.take && H.window_end_ts){
    const wl = Math.max(0, H.window_end_ts - now);
    setText("tbWin", wl > 0 ? Math.floor(wl / 60) + ":" + String(Math.floor(wl % 60)).padStart(2, "0") : "closed", "mono " + (wl < 30 ? "warn" : ""));
    const wb = $("tbWinBar"); if (wb) { wb.style.width = Math.min(100, 100 * wl / 120) + "%"; wb.classList.toggle("late", wl < 30); }
  }
  const tb = $("timeBar");
  if (tb){ tb.style.width = (100 * left / span).toFixed(2) + "%"; tb.classList.toggle("late", left < 120); $("ringTime").classList.toggle("warn", left < 120); }
  $("ringSvg").setAttribute("aria-label", `${Math.floor(left / 60)} minutes ${Math.floor(left % 60)} seconds left in this round`);
}

async function pollCalls(){
  try { calls = await get("/api/calls"); } catch (e) { return; }
  const d = calls.today || {};
  setText("cdResult", d.calls ? money(d.total_per_contract) : "None yet", d.calls ? "mono " + cls(d.total_per_contract) : "empty-val");

  setText("cdRight", d.calls ? `${d.right} of ${d.calls}` : "–");
  setText("cdPrice", d.avg_price == null ? "–" : cents(d.avg_price));
  setText("cdAll", calls.calls ? `${calls.right}/${calls.calls} · ${sc(calls.per_contract)}` : "None yet", calls.calls ? "mono sm" : "empty-val");
  const bg = calls.by_grade || {};
  $("cdGrades").innerHTML = ["A", "B", "C"].map(g => {
    const b = bg[g] || {}; if (!b.calls) return "";
    return `<span><span class="grade xs ${g.toLowerCase()}">${g}</span>&nbsp; ${b.right}/${b.calls} · <span class="${cls(b.total_per_contract)}">${sc(b.per_contract)}</span></span>`;
  }).join("") || '<span class="dim3 small">Grades show here once today\'s calls settle.</span>';
  // grade-A watch: live vs the backtest's +5¢
  const wa = (calls.watch || {}), w = wa.all || {}, wt = wa.today || {}, tgt = wa.target_per_contract || 0.05;
  const wb = $("watchBox");
  if (wb){
    wb.hidden = false;
    setText("wCalls", w.calls || 0);
    setText("wWin", w.right_rate == null ? "–" : pct(w.right_rate));
    setText("wPc", w.per_contract == null ? "–" : sc(w.per_contract), "mono " + (w.per_contract == null ? "" : cls(w.per_contract)));
    let note;
    if (!w.calls) note = "No grade-A early calls settled yet — the bot logs them around the clock as they happen.";
    else { const cmp = w.per_contract >= tgt ? "matching or beating the backtest" : w.per_contract > 0 ? "positive but under the backtest" : "below zero";
      note = `${w.calls} settled, live ${sc(w.per_contract)}/contract vs ${sc(tgt)} in the backtest — ${cmp}.${wt.calls ? " " + wt.calls + " today." : ""} Watch only until it clears zero live.`; }
    setText("wNote", note);
  }
}

// ---------------------------------------------------------------- chart
// Two stacked panes on ONE time grid: price against the target, and the chance of UP underneath.
// Colours: green/red = above/below the target, white = the target, violet = the bot, lavender-grey = levels.
const CC = {up: "#42E29B", down: "#FB7185", bot: "#9B87FF", target: "#F4F2FF", level: "#B4B0DC", text: "#9E9BC4", dim: "#8482AB", ground: "#0E0B1C"};
const MONO = "'JetBrains Mono', ui-monospace, monospace";
let chart = null, oddsC = null, tf = "15m", lastRound = null, CD = null;      // CD = what is drawn right now
let gridS, ogridS, anchorS, targetS, candleS, kalshiS, botS, roundS = [];
const layers = {levels: true, range: true, odds: true};
try { Object.assign(layers, JSON.parse(localStorage.getItem("s33k3r_layers") || "{}")); } catch (e) {}
const usdAxis = v => v == null ? "–" : PDP === 2 ? "$" + Math.round(v).toLocaleString("en-US") : usd(v);
const distUsd = v => v == null ? "–" : (v >= 0 ? "+" : "−") + usdAxis(Math.abs(v));

// custom drawing: level zones, likely range, round columns, entry window
const overlay = {
  attached(p){ this.ask = p.requestUpdate; }, detached(){ this.ask = null; }, updateAllViews(){},
  paneViews(){ return [
    {zOrder: () => "bottom", renderer: () => ({draw: t => t.useMediaCoordinateSpace(({context: c, mediaSize: z}) => CD && drawUnder(c, z))})},
    {zOrder: () => "top", renderer: () => ({draw: t => t.useMediaCoordinateSpace(({context: c, mediaSize: z}) => CD && drawOver(c, z))})}]; },
};
const xAt = t => { const g = Math.round((t - CD.from) / CD.step), x = chart.timeScale().logicalToCoordinate(g); return x; };
const yAt = v => anchorS.priceToCoordinate(v);
function drawUnder(c, z){
  c.save();
  for (const r of CD.rounds){                                       // round columns
    const a = xAt(r.open), b = xAt(r.close); if (a == null || b == null) continue;
    if (r.result) { c.fillStyle = r.result === "yes" ? "rgba(66,226,155,.028)" : "rgba(251,113,133,.028)"; c.fillRect(a, 0, b - a, z.height); }
    if (CD.view !== "15m"){ c.strokeStyle = "rgba(165,150,255,.12)"; c.lineWidth = 1; c.beginPath(); c.moveTo(Math.round(a) + .5, 0); c.lineTo(Math.round(a) + .5, z.height); c.stroke(); }
    const y = r.result ? yAt(r.strike) : null;                      // each settled round keeps its own target
    if (y != null){ c.strokeStyle = "rgba(244,242,255,.4)"; c.lineWidth = 1; c.beginPath(); c.moveTo(a, y); c.lineTo(b, y); c.stroke(); }
  }
  if (layers.range && CD.cone.length > 1){                          // where price is likely to be until the close
    const pts = CD.cone.map(p => [xAt(p.t), yAt(p.u), yAt(p.l)]).filter(p => p.every(v => v != null));
    if (pts.length > 1){
      c.beginPath(); pts.forEach((p, i) => i ? c.lineTo(p[0], p[1]) : c.moveTo(p[0], p[1]));
      pts.slice().reverse().forEach(p => c.lineTo(p[0], p[2])); c.closePath();
      c.fillStyle = "rgba(155,135,255,.085)"; c.fill();
      c.strokeStyle = "rgba(155,135,255,.38)"; c.lineWidth = 1; c.setLineDash([2, 4]);
      for (const k of [1, 2]){ c.beginPath(); pts.forEach((p, i) => i ? c.lineTo(p[0], p[k]) : c.moveTo(p[0], p[k])); c.stroke(); }
      c.setLineDash([]);
    }
  }
  if (layers.levels) for (const l of CD.levels){                    // level zones: as thick as the turns were spread
    const y1 = yAt(l.high), y2 = yAt(l.low), y = yAt(l.price); if (y == null || y < 0 || y > z.height) continue;
    const real = l.kind === "level", h = Math.max(3, y2 - y1), strong = Math.min(1, l.touches / 5);
    if (real){ c.fillStyle = `rgba(180,176,220,${(.05 + .07 * strong).toFixed(3)})`; c.fillRect(0, y - h / 2, z.width, h); }
    c.strokeStyle = `rgba(180,176,220,${real ? .45 + .35 * strong : .3})`; c.lineWidth = 1; c.setLineDash(real ? [6, 4] : [1, 4]);
    c.beginPath(); c.moveTo(0, Math.round(y) + .5); c.lineTo(z.width, Math.round(y) + .5); c.stroke(); c.setLineDash([]);
  }
  c.restore();
}
function drawOver(c, z){
  c.save(); c.textBaseline = "middle";
  const cur = CD.rounds[CD.rounds.length - 1], tags = layers.levels ? CD.levels.map(l => ({y: yAt(l.price), t: `${l.name}  ${usdAxis(l.price)}`})) : [];
  if (cur && !cur.result && cur.strike != null) tags.push({y: yAt(cur.strike), t: "Target", main: true});
  c.font = "600 11px " + MONO; c.textAlign = "right"; let floor = -99;      // name tags on the right, nudged apart if they'd overlap
  for (const g of tags.filter(g => g.y != null && g.y > 0 && g.y < z.height).sort((p, q) => p.y - q.y)){
    const w = c.measureText(g.t).width + 12, y = Math.round(Math.max(floor + 19, g.y)); floor = y;
    c.fillStyle = g.main ? CC.target : "#1C1832"; c.strokeStyle = g.main ? CC.target : "rgba(180,176,220,.35)"; c.lineWidth = 1;
    c.beginPath(); c.roundRect(z.width - w - 6.5, y - 8.5, w, 17, 4); c.fill(); c.stroke();
    c.fillStyle = g.main ? CC.ground : CC.level; c.fillText(g.t, z.width - 12.5, y + .5);
  }
  if (CD.view !== "15m"){                                           // how each round ended, and whether the bot was right
    c.font = "600 11px " + MONO; c.textAlign = "center";
    for (const r of CD.rounds){
      if (!r.result) continue;
      const a = xAt(r.open), b = xAt(r.close); if (a == null || b == null || b - a < 14) continue;
      const up = r.result === "yes", wide = b - a > 90, mark = r.right == null ? "" : r.right ? " ✓" : " ✗";
      c.fillStyle = up ? CC.up : CC.down; c.fillText((up ? "▲" : "▼") + (wide ? (up ? " UP" : " DOWN") : "") + mark, (a + b) / 2, 11);
    }
  }
  if (CD.view === "15m" && CD.entry){                               // when the headline strategy is allowed to enter
    const a = xAt(CD.entry[0]), b = xAt(CD.entry[1]);
    if (a != null && b != null){
      c.fillStyle = "rgba(155,135,255,.75)"; c.fillRect(a, z.height - 3, b - a, 3);
      c.font = "500 11px " + MONO; c.textAlign = "left"; c.fillStyle = CC.bot; c.fillText("bot's entry window", a, z.height - 12);
    }
  }
  c.restore();
}

function makeChart(){
  const hm = t => new Date(t * 1000).toLocaleTimeString([], {hour: "numeric", minute: "2-digit", timeZone: "UTC"});   // times are already shifted to local
  const base = {
    localization: {timeFormatter: hm},
    autoSize: true,
    layout: {background: {color: "transparent"}, textColor: CC.text, fontSize: 11, fontFamily: MONO, attributionLogo: false},
    grid: {vertLines: {visible: false}, horzLines: {color: "rgba(165,150,255,.05)"}},
    rightPriceScale: {borderVisible: false, minimumWidth: 78},
    timeScale: {borderColor: "rgba(165,150,255,.12)", timeVisible: true, secondsVisible: false, tickMarkFormatter: t => (t / 60) % ({"15m": 5, "1H": 10, "4H": 30})[tf] ? "" : hm(t), fixLeftEdge: true, fixRightEdge: true, minBarSpacing: .1},
    crosshair: {mode: 0, vertLine: {color: "rgba(165,150,255,.4)", style: 3, labelBackgroundColor: "#2A2448"}, horzLine: {color: "rgba(165,150,255,.4)", style: 3, labelBackgroundColor: "#2A2448"}},
  };
  chart = LightweightCharts.createChart($("chart"), {...base, rightPriceScale: {...base.rightPriceScale, scaleMargins: {top: .1, bottom: .1}}});
  oddsC = LightweightCharts.createChart($("oddsChart"), {...base, rightPriceScale: {...base.rightPriceScale, scaleMargins: {top: .1, bottom: .1}}});
  const quiet = {priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false};
  gridS = chart.addLineSeries({...quiet, color: "transparent"}); ogridS = oddsC.addLineSeries({...quiet, color: "transparent"});
  candleS = chart.addCandlestickSeries({...quiet, upColor: CC.up, downColor: CC.down, borderVisible: false, wickUpColor: CC.up, wickDownColor: CC.down});
  for (let i = 0; i < 6; i++) roundS.push(chart.addBaselineSeries({...quiet, lineWidth: 2, crosshairMarkerRadius: 4,
    topLineColor: CC.up, topFillColor1: "rgba(66,226,155,.20)", topFillColor2: "rgba(66,226,155,.02)",
    bottomLineColor: CC.down, bottomFillColor1: "rgba(251,113,133,.02)", bottomFillColor2: "rgba(251,113,133,.20)"}));
  targetS = chart.addLineSeries({...quiet, color: CC.target, lineWidth: 1, lastValueVisible: true});
  // invisible copy of the price: carries the overlay + markers, and decides how much to zoom out
  anchorS = chart.addLineSeries({...quiet, color: "transparent", autoscaleInfoProvider: () => CD && CD.fit ? {priceRange: {minValue: CD.fit[0], maxValue: CD.fit[1]}} : null});
  anchorS.attachPrimitive(overlay);
  const pctF = {type: "custom", minMove: .01, formatter: v => Math.round(v * 100) + "%"};
  const full = () => ({priceRange: {minValue: 0, maxValue: 1}});
  kalshiS = oddsC.addLineSeries({...quiet, color: "#C9C6E3", lineWidth: 2, lineType: 1, lastValueVisible: true, priceFormat: pctF, autoscaleInfoProvider: full});
  botS = oddsC.addLineSeries({...quiet, color: CC.bot, lineWidth: 2, lastValueVisible: true, priceFormat: pctF, autoscaleInfoProvider: full});
  ogridS.applyOptions({priceFormat: pctF});
  kalshiS.createPriceLine({price: .5, color: "rgba(165,150,255,.35)", lineWidth: 1, lineStyle: 2, axisLabelVisible: false});
  // keep both panes on the same time and share the crosshair
  let busy = false;
  const link = (a, b) => a.timeScale().subscribeVisibleLogicalRangeChange(r => { if (busy || !r) return; busy = true; b.timeScale().setVisibleLogicalRange(r); busy = false; });
  link(chart, oddsC); link(oddsC, chart);
  const hover = (from, to, ser, val) => from.subscribeCrosshairMove(p => {
    if (!p.sourceEvent) return;
    const t = p.time; readout(t);
    const v = t == null || !CD ? null : val(t);
    if (v == null) to.clearCrosshairPosition(); else to.setCrosshairPosition(v, t, ser);
  });
  hover(chart, oddsC, kalshiS, t => (known(CD.odds, t) || {}).mid);
  hover(oddsC, chart, anchorS, t => known(CD.px, t));
  $("chart").addEventListener("mouseleave", () => { oddsC.clearCrosshairPosition(); readout(null); });
  $("oddsChart").addEventListener("mouseleave", () => { chart.clearCrosshairPosition(); readout(null); });
  applyLayers();
}
function fitChart(){ if (chart && CD) chart.timeScale().setVisibleLogicalRange({from: 0, to: CD.n - 1}); }
function applyLayers(){
  document.querySelectorAll("[data-layer]").forEach(b => b.setAttribute("aria-pressed", String(!!layers[b.dataset.layer])));
  $("oddsPane").hidden = !layers.odds; $("ladder").hidden = $("levelNote").hidden = $("levelNote2").hidden = !layers.levels;
  if (!chart) return;
  chart.timeScale().applyOptions({visible: !layers.odds});          // the lower pane carries the time axis when it's open
  if (CD){ fitScale(); anchorS.applyOptions({}); if (overlay.ask) overlay.ask(); chart.priceScale("right").applyOptions({autoScale: true}); }
}
document.querySelectorAll("[data-layer]").forEach(b => b.addEventListener("click", () => {
  layers[b.dataset.layer] = !layers[b.dataset.layer];
  try { localStorage.setItem("s33k3r_layers", JSON.stringify(layers)); } catch (e) {}
  applyLayers(); setTimeout(fitChart, 0);
}));
document.querySelectorAll("[data-tf]").forEach(b => b.addEventListener("click", () => {
  tf = b.dataset.tf; lastRound = null;
  document.querySelectorAll("[data-tf]").forEach(x => x.setAttribute("aria-pressed", String(x === b)));
  pollChart();
}));
// zoom: always the price and targets; then the likely range and any level close enough not to squash the line
function fitScale(){
  let lo = CD.lo, hi = CD.hi;
  if (layers.range) for (const p of CD.cone){ lo = Math.min(lo, p.l); hi = Math.max(hi, p.u); }
  const room = (hi - lo) * .35;
  if (layers.levels) for (const l of CD.levels) if (l.price > lo - room && l.price < hi + room){ CD.fitL.add(l.name); }
  if (layers.levels) for (const l of CD.levels) if (CD.fitL.has(l.name)){ lo = Math.min(lo, l.low); hi = Math.max(hi, l.high); }
  CD.fit = [lo, hi];
}
// last value at or before a time, looking back a minute at most (4H: one candle)
function known(map, t){ for (let k = t; k >= t - Math.max(60, CD.step); k -= CD.step) if (map.has(k)) return map.get(k); return undefined; }
// the numbers under the cursor, or the latest ones
function readout(t){
  const el = $("readout"); if (!el || !CD) return;
  const live = t == null || t > CD.lastT, at = live ? CD.lastT : t;
  const v = known(CD.px, at), o = known(CD.odds, at) || {}, r = CD.rounds.find(x => at - TZ >= x.open && at - TZ < x.close) || CD.rounds[CD.rounds.length - 1];
  const d = r && r.strike != null && v != null ? v - r.strike : null;
  const key = (n, k, v) => `<span class="ro-odds${k === "b" ? " acc" : ""}"><i class="${k}"></i>${n}${live ? "" : " " + pct(v)}</span>`;
  el.innerHTML = (live ? "" : `<span class="dim3">${clockS(at - TZ)}</span><b>${usd(v)}</b>` + (d == null ? "" : `<span class="${cls(d)}">${distUsd(d)} vs target</span>`))
    + key("Kalshi", "k", o.mid) + key("s33k3r", "b", o.p);
}
function renderLadder(d){
  const el = $("ladder"), spot = d.spot;
  if (!d.levels.length || spot == null){ el.innerHTML = '<span class="dim3 small">Support and resistance show here once there are enough candles.</span>'; return; }
  const items = d.levels.map(l => ({p: l.price, h: `<div class="lv${l.testing ? " hot" : ""}" title="${l.kind === "level" ? `Price turned around here ${l.touches} times, last ${ago(l.last_ts)}` : "Edge of the range: price hasn't come back to test it"}">
      <span>${l.name} · ${l.side === "resistance" ? "Resistance" : "Support"}</span><b>${usdAxis(l.price)}</b>
      <em>${l.testing ? "being tested now" : distUsd(l.price - spot) + " away"} · ${l.kind === "level" ? l.touches + " touches" : (l.side === "resistance" ? "range high" : "range low")}</em></div>`}));
  el.innerHTML = items.sort((a, b) => a.p - b.p).map(x => x.h).join("");
}
// the main chart as candles (what the user asked for) or as a line coloured against the target; 4H is always candles
let ctype = "candles"; try { ctype = localStorage.getItem("s33k3r_ctype") || ctype; } catch (e) {}
function paintType(){
  document.querySelectorAll("[data-ctype]").forEach(b => { b.setAttribute("aria-pressed", String((tf === "4H" ? "candles" : ctype) === b.dataset.ctype)); b.disabled = tf === "4H" && b.dataset.ctype === "line"; });
  setText("lgdColor", tf === "4H" || ctype === "candles" ? `Each candle is ${({"15m": "15 seconds", "1H": "1 minute", "4H": "5 minutes"})[tf]}` : "Green above target, red below");
}
document.querySelectorAll("[data-ctype]").forEach(b => b.addEventListener("click", () => { ctype = b.dataset.ctype; try { localStorage.setItem("s33k3r_ctype", ctype); } catch (e) {} lastRound = null; pollChart(); }));
// between the 5-second refreshes the newest candle follows the price every second
function liveCandle(){
  const b = CD && CD.bar, p = S && S.tick && S.tick.btc; if (!b || p == null || !clockBase || $("botPane").hidden) return;
  const t = CD.from + Math.floor((S.now - CD.from) / CD.step) * CD.step + TZ; if (t < b.time || t - TZ > CD.from + (CD.n - 1) * CD.step) return;
  CD.bar = t > b.time ? {time: t, open: b.close, high: Math.max(b.close, p), low: Math.min(b.close, p), close: p} : {...b, close: p, high: Math.max(b.high, p), low: Math.min(b.low, p)};
  candleS.update(CD.bar); anchorS.update({time: t, value: p}); CD.px.set(t, p); CD.lastT = t;
}
async function pollChart(){
  if (!chart) makeChart();
  const want = tf, type = ctype, candles = want === "4H" || type === "candles"; paintType();
  let d, fine; try { [d, fine] = await Promise.all([get("/api/chart?view=" + want), candles && want === "15m" ? get(`/api/candles?tf=15&coin=${(S && S.coin) || ""}`).catch(() => null) : null]); } catch (e) { return; }
  if (want !== tf || type !== ctype || !d.bars) return;
  if (fine && (fine.bars || []).filter(b => b.time >= d.from).length > 1){ d.bars = fine.bars; d.period = 15; }      // 15-second candles; 1-minute ones if the exchange has none
  if (candles){                                                      // one candle per grid step, so the odds pane underneath keeps the same grid
    d.step = d.period; const by = new Map(); for (const o of d.odds || []){ const t = d.from + Math.floor((o.time - d.from) / d.step) * d.step; by.set(t, {...o, time: t}); } d.odds = [...by.values()];
    d.bars = d.bars.filter(b => b.time >= d.from && b.time <= d.close_ts); const l = d.bars[d.bars.length - 1];
    if (l && d.spot != null && d.now < l.time + d.step + 5){ const v = d.spot - d.basis; d.bars[d.bars.length - 1] = {...l, close: v, high: Math.max(l.high, v), low: Math.min(l.low, v)}; }
  }
  const {from, step, period: per, close_ts: close} = d, n = Math.round((close - from) / step) + 1, snap = t => from + Math.floor((t - from) / step) * step;
  const pf = {type: "custom", minMove: PDP === 2 ? 1 : Math.pow(10, -PDP), formatter: usdAxis};
  for (const s of [anchorS, targetS, candleS, gridS, ...roundS]) s.applyOptions({priceFormat: pf});
  const grid = Array.from({length: n}, (_, i) => ({time: from + i * step + TZ}));
  // price per grid step: the live line where we have it, candle closes to fill what came before the bot started
  const px = new Map();
  if (!candles) for (const p of d.price) if (p.time >= from) px.set(snap(p.time), p.value);
  for (const b of d.bars){
    if (b.time < from) continue;
    if (candles) { px.set(b.time, b.close + d.basis); continue; }
    let has = false; for (let t = b.time; t < b.time + per; t += step) if (px.has(t)) { has = true; break; }
    if (!has && b.time + per <= d.now) px.set(b.time + per - step, b.close + d.basis);
  }
  const line = [...px].sort((a, b) => a[0] - b[0]).map(([t, v]) => ({time: t + TZ, value: v}));
  if (!line.length) return;
  // rounds, each with its own target
  const mine = (d.calls || []).filter(c => c.strategy === d.headline);
  const rounds = (d.results || []).filter(r => r.strike && r.close_ts > from && r.close_ts <= (d.open_ts || close)).map(r => {
    const c = mine.find(x => x.close_ts === r.close_ts);
    return {open: r.open_ts || r.close_ts - 900, close: r.close_ts, strike: r.strike, result: r.result, right: c ? (c.side === "YES") === (r.result === "yes") : null}; });
  if (d.open_ts) rounds.push({open: d.open_ts, close, strike: d.strike, result: null, right: null});
  const win = typeof DL !== "undefined" && DL && DL.window, cn = d.cone || {t: []};
  const cone = d.open_ts ? [{t: Math.min(d.now, close), u: d.spot, l: d.spot}, ...cn.t.map((t, i) => ({t, u: cn.u68[i], l: cn.l68[i]})).filter(p => p.t > d.now)].filter(p => p.u != null) : [];
  const vals = line.map(p => p.value).concat(rounds.map(r => r.strike).filter(v => v != null));
  if (candles) d.bars.forEach(b => { if (b.time >= from) vals.push(b.low + d.basis, b.high + d.basis); });
  CD = {view: want, from, step, n, rounds, cone, levels: d.levels, fitL: new Set(), px: new Map(line.map(p => [p.time, p.value])),
        odds: new Map((d.odds || []).map(o => [o.time + TZ, o])), lastT: line[line.length - 1].time, lo: Math.min(...vals), hi: Math.max(...vals),
        entry: win && d.open_ts ? [Math.max(d.open_ts, close - win[1]), close - win[0]] : null};
  const lb = candles && d.bars[d.bars.length - 1]; if (lb) CD.bar = {time: lb.time + TZ, open: lb.open + d.basis, high: lb.high + d.basis, low: lb.low + d.basis, close: lb.close + d.basis};
  candleS.applyOptions({lastValueVisible: candles});
  fitScale();
  gridS.setData(grid); ogridS.setData(grid.map(g => ({...g, value: .5}))); anchorS.setData(line);
  candleS.setData(candles ? d.bars.filter(b => b.time >= from).map(b => ({time: b.time + TZ, open: b.open + d.basis, high: b.high + d.basis, low: b.low + d.basis, close: b.close + d.basis})) : []);
  const cur = rounds[rounds.length - 1], drawn = candles ? [] : rounds.filter(r => r.strike != null).slice(-roundS.length);
  roundS.forEach((s, i) => {
    const r = drawn[i];
    s.applyOptions({baseValue: {type: "price", price: r ? r.strike : 0}, lastValueVisible: !!r && r === cur, lastPriceAnimation: r && r === cur && !matchMedia("(prefers-reduced-motion:reduce)").matches ? 1 : 0, crosshairMarkerVisible: !!r});
    const at = r ? line.filter(p => p.time - TZ <= r.open).slice(-1).map(p => p.time) : [];
    s.setData(r ? line.filter(p => (p.time - TZ >= r.open || (p.time === at[0] && r.open - (p.time - TZ) <= 120)) && p.time - TZ <= r.close) : []);
  });
  // no target known for a stretch (e.g. bot just installed): still show the price, in neutral grey
  const covered = drawn.length ? Math.min(...drawn.map(r => r.open)) : Infinity;
  gridS.applyOptions({color: "#8482AB", lineWidth: 1});
  if (!candles) gridS.setData(grid.map(g => { const v = g.time - TZ <= covered ? CD.px.get(g.time) : null; return v == null ? g : {...g, value: v}; }));
  const known = cur && cur.strike != null && !cur.result;
  targetS.applyOptions({color: known ? CC.target : "transparent", lastValueVisible: !!known});
  targetS.setData(grid.filter(g => known ? g.time - TZ >= cur.open : true).map(g => ({...g, value: known ? cur.strike : d.spot || line[line.length - 1].value})));
  // odds: break the line between rounds instead of drawing a fake jump
  const oddsLine = f => { const pts = (d.odds || []).filter(o => o[f] != null && o.time >= from && o.time <= close);
    return pts.map((o, i) => ({time: o.time + TZ, value: o[f], ...(pts[i + 1] && pts[i + 1].ticker !== o.ticker ? {color: "transparent"} : {})})); };
  const k = oddsLine("mid"), b2 = oddsLine("p");
  kalshiS.setData(k); botS.setData(b2);
  $("oddsEmpty").hidden = k.length > 1;
  // the bot's own calls: the headline strategy labelled, the others as small dots
  const marks = [];
  for (const c of d.calls || []){
    if (c.opened_ts < from || c.opened_ts > close) continue;
    let t = snap(c.opened_ts) + TZ; if (!CD.px.has(t)) t = line.reduce((a, p) => Math.abs(p.time - t) < Math.abs(a - t) ? p.time : a, line[0].time);
    const up = c.side === "YES", h = c.strategy === d.headline;
    marks.push(h ? {time: t, position: up ? "belowBar" : "aboveBar", color: CC.bot, shape: up ? "arrowUp" : "arrowDown", size: want === "4H" ? .7 : 1, text: want === "4H" ? "" : `${up ? "UP" : "DOWN"} ${cents(c.price)}`}
                 : {time: t, position: "inBar", color: CC.dim, shape: "circle", size: .5});
  }
  anchorS.setMarkers(marks.sort((a, b) => a.time - b.time));
  readout(null); renderLadder(d);
  setText("levelNote", `Levels: prices where Bitcoin turned around 2+ times in the last ${Math.round(d.lookback_hours)}h`.replace("Bitcoin", (S && NAMES[S.coin]) || "the price"));
  const key = want + ":" + close;
  if (key !== lastRound){ fitChart(); lastRound = key; setTimeout(fitChart, 60); }
}

// ================================================================= PORTFOLIO
let monthOff = 0, monthRows = [], selDay = null;
$("mPrev").onclick = () => { monthOff -= 1; selDay = null; loadMonth(); };
$("mNext").onclick = () => { if (monthOff < 0){ monthOff += 1; selDay = null; loadMonth(); } };
function monthBounds(){
  const n = new Date(), a = new Date(n.getFullYear(), n.getMonth() + monthOff, 1), b = new Date(n.getFullYear(), n.getMonth() + monthOff + 1, 1);
  return {a, b};
}
async function loadMonth(){
  const {a, b} = monthBounds();
  setText("mName", a.toLocaleDateString([], {month: "long", year: "numeric"}));
  $("mNext").disabled = monthOff >= 0;
  const pf = (S && S.portfolio) || {};
  const connected = pf.connected;
  $("pfConnect").style.display = connected ? "none" : "";
  setText("pfErr", pf.error ? "The key in .env didn't load: " + pf.error : "");
  setText("pfTotal", pf.total == null ? "–" : dollars(pf.total));
  setText("pfCash", pf.cash == null ? "" : `${dollars(pf.cash)} cash, ${dollars(pf.value || 0)} in positions`);
  renderPositions(pf);
  if (!connected){ monthRows = []; renderMonth(a, b); return; }
  try { const r = await get(`/api/portfolio/settlements?start=${a.getTime() / 1000}&end=${b.getTime() / 1000}`); monthRows = r.rows || []; }
  catch (e) { monthRows = []; }
  renderMonth(a, b);
}
function renderPositions(pf){
  const ps = pf.positions || [];
  $("posList").innerHTML = ps.length ? ps.map(p => `<div class="kv"><span>${esc(p.ticker)}</span><span class="mono ${p.side === "YES" ? "up" : "down"}">${p.contracts} ${p.side === "YES" ? "UP" : "DOWN"}</span></div>`).join("")
    : `<div class="empty">${pf.connected ? "No open positions." : "Connect your Kalshi account to see positions."}</div>`;
}
function dayKey(d){ return d.getFullYear() + "-" + (d.getMonth() + 1) + "-" + d.getDate(); }
function renderMonth(a, b){
  const byDay = {};
  for (const r of monthRows){ const k = dayKey(new Date(r.ts * 1000)); (byDay[k] = byDay[k] || []).push(r); }
  const days = Math.round((b - a) / 86400000), today = new Date(), todayK = dayKey(today);
  const tot = Object.values(byDay).map(rs => rs.reduce((s, r) => s + r.pnl, 0));
  const maxAbs = Math.max(1, ...tot.map(Math.abs));
  const first = (a.getDay() + 6) % 7, cells = [];
  for (let i = 0; i < first; i++) cells.push(null);
  for (let d = 1; d <= days; d++) cells.push(new Date(a.getFullYear(), a.getMonth(), d));
  while (cells.length % 7) cells.push(null);
  let html = `<div class="calrow small dim" style="padding:0 4px"><span>Mon</span><span>Tue</span><span>Wed</span><span>Thu</span><span>Fri</span><span>Sat</span><span>Sun</span><span style="text-align:right">Week</span></div>`;
  for (let r = 0; r < cells.length / 7; r++){
    let ws = 0, wn = 0;
    html += `<div class="calrow">`;
    for (const d of cells.slice(r * 7, r * 7 + 7)){
      if (!d){ html += `<button type="button" class="day blank" disabled aria-hidden="true" tabindex="-1"></button>`; continue; }
      const k = dayKey(d), rs = byDay[k] || [], future = d > today && k !== todayK;
      const pnl = rs.reduce((s, x) => s + x.pnl, 0), has = rs.length > 0;
      if (has){ ws += pnl; wn += rs.length; }
      const alpha = has ? (0.07 + 0.30 * Math.abs(pnl) / maxAbs).toFixed(3) : 0;
      const bg = has ? `background:${pnl >= 0 ? `rgba(123,216,168,${alpha})` : `rgba(242,155,133,${alpha})`}` : "";
      const label = d.toLocaleDateString([], {month: "long", day: "numeric"}) + (has ? `, ${money(pnl)}` : ", no trades");
      html += `<button type="button" class="day${future ? " future" : ""}${k === todayK ? " today" : ""}${k === selDay ? " sel" : ""}" style="${bg}"
        data-day="${k}" ${future ? "disabled" : ""} aria-label="${esc(label)}"><span class="n">${d.getDate()}</span>
        ${future ? "" : `<span class="p ${has ? (pnl >= 0 ? "up" : "down") : "dim3"}" style="${has ? "" : "font:12px var(--sans)"}">${has ? money(pnl) : "No trades"}</span>
        <span class="small dim3">${has ? rs.length + (rs.length === 1 ? " round" : " rounds") : ""}</span>`}</button>`;
    }
    html += `<div class="week"><span class="mono ${wn ? cls(ws) : "dim3"}" style="font-weight:600">${wn ? money(ws) : "–"}</span><span class="small dim3">${wn ? wn + " rounds" : ""}</span></div></div>`;
  }
  $("cal").innerHTML = html;
  $("cal").querySelectorAll("[data-day]").forEach(el => el.addEventListener("click", () => { selDay = el.dataset.day; renderMonth(a, b); }));
  // month summary
  const entries = Object.entries(byDay).map(([k, rs]) => [k, rs.reduce((s, r) => s + r.pnl, 0), rs]);
  const total = entries.reduce((s, e) => s + e[1], 0);
  setText("pfMonth", entries.length ? money(total) : "–", "mono " + (entries.length ? cls(total) : ""));
  $("pfMonth").style.cssText = "display:block;font:600 24px var(--mono);margin:6px 0 2px";
  setText("pfWinDays", entries.length ? `${entries.filter(e => e[1] > 0).length} of ${entries.length}` : "–");
  const sorted = [...entries].sort((x, y) => y[1] - x[1]);
  const nice = k => { const [y, mo, dd] = k.split("-").map(Number); return new Date(y, mo - 1, dd).toLocaleDateString([], {month: "short", day: "numeric"}); };
  setText("pfBest", sorted.length ? money(sorted[0][1]) : "–"); setText("pfBestD", sorted.length ? nice(sorted[0][0]) : "");
  setText("pfWorst", sorted.length ? money(sorted[sorted.length - 1][1]) : "–"); setText("pfWorstD", sorted.length ? nice(sorted[sorted.length - 1][0]) : "");
  setText("pfTrades", monthRows.length || (S && S.portfolio && S.portfolio.connected ? "0" : "–"));
  setText("pfFees", monthRows.length ? "$" + monthRows.reduce((s, r) => s + r.fees, 0).toFixed(2) + " in fees" : "");
  // day details
  const sel = selDay && byDay[selDay];
  setText("dayTitle", selDay ? nice(selDay) + (selDay === todayK ? ", today" : "") : "Pick a day");
  const sp = sel ? sel.reduce((s, r) => s + r.pnl, 0) : null;
  setText("dayPnl", sel ? money(sp) : selDay ? "No trades" : "–", "mono " + (sel ? cls(sp) : "dim"));
  $("dayPnl").style.cssText = "font-size:30px;font-weight:600";
  setText("daySub", sel ? `${sel.length} rounds, $${sel.reduce((s, r) => s + r.fees, 0).toFixed(2)} in fees` : "");
  $("dayList").innerHTML = sel ? [...sel].sort((x, y) => x.ts - y.ts).map(r => `<div class="trade">
      <span class="mono small dim" style="width:64px">${clock(r.ts)}</span>
      <span style="flex:1;min-width:0"><b style="font-size:13px;font-weight:600">${r.side ? (r.side === "YES" ? "UP" : "DOWN") : "–"}${r.contracts ? ", " + r.contracts + " contracts" : ""}</b>
      <span class="small dim3" style="display:block">cost ${dollars(r.cost)}, paid ${dollars(r.revenue)}, ended ${r.result === "yes" ? "UP" : r.result === "no" ? "DOWN" : esc(r.result || "")}</span></span>
      <span class="mono ${cls(r.pnl)}" style="font-weight:600">${money(r.pnl)}</span></div>`).join("")
    : `<p class="empty">${S && S.portfolio && S.portfolio.connected ? "Pick a day with a number to see its rounds." : "Connect your Kalshi account to fill the calendar."}</p>`;
  // running total
  let run = 0; const pts = [];
  for (let d = 1; d <= days; d++){
    const dt = new Date(a.getFullYear(), a.getMonth(), d); if (dt > today) break;
    run += (byDay[dayKey(dt)] || []).reduce((s, r) => s + r.pnl, 0); pts.push(run);
  }
  if (pts.length > 1){
    const lo = Math.min(0, ...pts), hi = Math.max(0.01, ...pts), X = i => i / (days - 1) * 1000, Y = v => 130 - (v - lo) / (hi - lo || 1) * 120;
    const line = pts.map((v, i) => (i ? "L" : "M") + X(i).toFixed(1) + " " + Y(v).toFixed(1)).join(" ");
    $("runSvg").innerHTML = `<line x1="0" x2="1000" y1="${Y(0)}" y2="${Y(0)}" stroke="rgba(180,205,240,.18)" stroke-dasharray="3 5"/>
      <path d="${line} L${X(pts.length - 1)} ${Y(lo)} L0 ${Y(lo)} Z" fill="rgba(155,135,255,.12)"/>
      <path d="${line}" fill="none" stroke="#9B87FF" stroke-width="2.2" style="filter:drop-shadow(0 0 6px rgba(155,135,255,.6))"/>`;
    $("runSvg").setAttribute("aria-label", "Running profit this month, now " + money(run));
  } else $("runSvg").innerHTML = "";
}

// ================================================================= STRATEGIES
let REPORT = null, BLEND = null;
async function loadReports(){
  if (!REPORT) try { REPORT = await get("/api/report"); } catch (e) { REPORT = {missing: true}; }
  if (!BLEND) try { BLEND = await get("/api/blend"); } catch (e) { BLEND = {missing: true}; }
}
function ruleChips(r){
  const out = [];
  if (r.model === "blend") out.push("trained blend" + (r.watch_unproven ? ", watch only" : ""));
  if (r.entry && r.entry !== "edge") out.push({leader: "buys the leader", fade: "fades the leader", streak: `last ${r.streak_n} rounds agree`, joovier: "Joovier setup", icc: "ICC setup"}[r.entry] || r.entry);
  const t2 = v => v < 60 ? `${Math.round(v)} sec` : `${Math.round(v / 60)} min`;
  out.push(`${t2(r.min_secs_left)} to ${t2(r.max_secs_left)} left`);
  if (!r.entry || r.entry === "edge") out.push(`edge ${Math.round(r.min_edge * 100)}¢+`);
  out.push(`${Math.round(r.min_price * 100)}¢ to ${Math.round(r.max_price * 100)}¢`);
  if (r.min_move) out.push(`moved ${(r.min_move * 100).toFixed(2)}%+`);
  if (r.confirm_minutes) out.push(`last ${r.confirm_minutes} min agree`);
  if (r.trend_filter) out.push("trend agrees");
  return out;
}
function btFor(id){
  if (BLEND && BLEND.strategy_check && BLEND.strategy_check.id === id) return {...BLEND.strategy_check, src: "blend test"};
  const s = REPORT && (REPORT.strategies || []).find(x => x.id === id);
  return s && !s.blend ? {...s, src: "report card"} : null;
}
function btVerdict(b){
  if (!b || !b.n) return ["Not tested yet", "dim"];
  if (b.ci_low != null && b.ci_low > 0) return ["Above zero", "up"];
  if (b.ci_high != null && b.ci_high < 0) return ["Losing", "down"];
  return ["Not proven", "acc"];
}
async function loadStrategies(){
  let st;
  try { st = await get("/api/strategies"); } catch (e) { return; }
  await loadReports();
  try { calls = await get("/api/calls"); } catch (e) {}
  const rec = Object.fromEntries(((calls && calls.strategies) || []).map(x => [x.id, x]));
  const live = Object.fromEntries(((S && S.strategies) || []).map(x => [x.id, x]));
  const on = st.strategies.filter(s => s.active), off = st.strategies.filter(s => !s.active);
  const stateOf = L => L.signal === "YES" ? ["up", "▲ UP now"] : L.signal === "NO" ? ["down", "▼ DOWN now"]
    : L.signal === "WAIT" ? ["idle", "Waiting"] : L.signal === "STALE" ? ["warn", "Stale"] : L.signal ? ["idle", "No trade"] : ["idle", "–"];
  const VB = {up: "pass", down: "fail", acc: "maybe", dim: "none"};
  const sw = (id, on) => `<button type="button" class="switch${on ? " on" : ""}" data-flip="${esc(id)}" aria-pressed="${on}" aria-label="${on ? "Switch off" : "Switch on"}"><i></i></button>`;
  const opened = new Set([...document.querySelectorAll(".srules[open]")].map(d => d.dataset.id));      // the table refreshes itself: keep open what you opened
  $("stOn").innerHTML = on.map(s => {
    const r = rec[s.id] || {}, b = btFor(s.id), v = btVerdict(b), L = live[s.id] || {}, stt = stateOf(L);
    const firing = L.signal === "YES" || L.signal === "NO";
    const gr = firing && L.grade ? `<span class="grade xs ${L.grade.toLowerCase()}">${L.grade}</span>` : "";
    const head = s.id === "early_blend" ? '<span class="tag acc">headline</span>' : "";
    const chips = ruleChips(s.rules);
    return `<div class="card scard">
      <div class="shead"><span class="sdot ${stt[0]}"></span><span class="sname">${esc(s.name)}</span>${head}<span class="grow"></span>
        <span class="state ${stt[0]}">${stt[1]}</span>${gr}${sw(s.id, true)}</div>
      <div class="sdesc">${esc(s.desc || "")}</div>
      <div class="smet">
        <div><span>Live record</span><b>${r.calls ? `${r.right}<span class="dim3">/${r.calls}</span>` : '<span class="dim3">–</span>'}</b></div>
        <div><span>Live / call</span><b class="${cls(r.per_contract)}">${r.calls ? sc(r.per_contract) : '<span class="dim3">–</span>'}</b></div>
        <div><span>Backtest</span><b class="${b && b.n ? cls(b.avg_pnl) : ""}">${b && b.n ? sc(b.avg_pnl) : '<span class="dim3">–</span>'}</b>
          <em>${b && b.n ? `${sc(b.ci_low)} to ${sc(b.ci_high)} · ${b.n.toLocaleString()} calls` : "not run yet"}</em></div>
        <div><span>Verdict</span><b><span class="verdict ${VB[v[1]] || "none"}">${v[0]}</span></b></div>
      </div>
      <details class="srules" data-id="${esc(s.id)}"${opened.has(s.id) ? " open" : ""}><summary>Rules · ${chips.length}</summary><div class="rules">${chips.map(x => `<span>${esc(x)}</span>`).join("")}</div></details>
    </div>`;
  }).join("") || '<div class="card empty">Nothing is switched on, so the bot makes no calls.</div>';
  $("stOff").innerHTML = off.map(s => {
    const b = btFor(s.id), v = btVerdict(b);
    return `<div class="offrow"><span class="sdot idle"></span><div style="flex:1 1 300px;min-width:0"><b>${esc(s.name)}</b><div class="dim3 small">${esc(s.desc || "")}</div></div>
      <span class="verdict ${VB[v[1]] || "none"}">${v[0]}</span><span class="mono small ${b && b.n ? cls(b.avg_pnl) : "dim3"}" style="min-width:64px;text-align:right">${b && b.n ? sc(b.avg_pnl) : "–"}</span>${sw(s.id, false)}</div>`;
  }).join("") || '<div class="empty">Everything is switched on.</div>';
  document.querySelectorAll("[data-flip]").forEach(btn => btn.addEventListener("click", async () => {
    const id = btn.dataset.flip, active = btn.getAttribute("aria-pressed") !== "true";
    btn.disabled = true;
    await fetch("/api/strategies/" + encodeURIComponent(id), {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({active})});
    loadStrategies(); pollState();
  }));
  try {
    const sc2 = await get("/api/scans?limit=200");
    const onIds = new Set(on.map(s => s.id));
    sc2.scans = (sc2.scans || []).filter(x => onIds.has(x.strategy)).slice(0, 15);
    sc2.blocks_today = (sc2.blocks_today || []).filter(x => onIds.has(x.strategy));
    const names = Object.fromEntries(st.strategies.map(s => [s.id, s.name]));
    $("scanRows").innerHTML = (sc2.scans || []).map(x => `<tr><td class="mono dim" title="${clockS(x.ts)}">${ago(x.ts)}</td><th scope="row" style="font-weight:600">${esc(names[x.strategy] || x.strategy)}</th>
      <td class="${x.signal === "YES" ? "up" : x.signal === "NO" ? "down" : "dim"}" style="font-weight:600">${x.signal === "YES" ? "▲ UP" : x.signal === "NO" ? "▼ DOWN" : x.signal === "WAIT" ? "Waiting" : x.signal === "STALE" ? "Stale" : "No trade"}</td>
      <td>${esc(human(x.reason || ""))}</td></tr>`).join("") || `<tr><td colspan="4" class="dim">Nothing logged yet.</td></tr>`;
    const top = (sc2.blocks_today || [])[0];
    setText("blockTop", top ? `Most common today: ${top.reason} (${names[top.strategy] || top.strategy}, ${Math.round(top.share * 100)}%)` : "");
  } catch (e) {}
}

// ================================================================= BACKTESTS
async function loadBacktests(){
  REPORT = BLEND = null; await loadReports();
  const R = REPORT;
  if (!R || R.missing){ setText("btHead", "No report card yet. Run python -m s33k3r.report on your laptop, then reload."); return; }
  const day = ts => new Date(ts * 1000).toLocaleDateString([], {month: "short", day: "numeric", year: "numeric"});
  setText("btHead", `${(NAMES[(S && S.coin)] || "Bitcoin")}: ${R.windows.toLocaleString()} real rounds, ${day(R.first)} to ${day(R.last)}. Made ${new Date(R.generated * 1000).toLocaleString()}.`);
  $("btVerdict").innerHTML = (R.verdict || []).map(v => `<div>${esc(v)}</div>`).join("");
  const bg = (R.trades || {}).by_grade || {};
  $("btGrades").innerHTML = ["A", "B", "C"].map(g => {
    const b = bg[g] || {};
    const v = b.n ? btVerdict(b) : ["No calls", "dim3"];
    return `<div class="card" style="padding:16px 18px">
      <div style="display:flex;align-items:center;gap:10px"><span class="grade ${g.toLowerCase()}">${g}</span>
      <div><div class="mono ${cls(b.avg_pnl)}" style="font-size:22px;font-weight:600">${b.n ? sc(b.avg_pnl) : "–"}</div><div class="small dim">per contract</div></div></div>
      <div class="kv"><span class="dim small">Calls</span><span class="mono">${(b.n || 0).toLocaleString()}</span></div>
      <div class="kv"><span class="dim small">Right</span><span class="mono">${b.n ? pct(b.win_rate) : "–"}</span></div>
      <div class="kv"><span class="dim small">95% range</span><span class="mono small">${b.ci_low == null ? "–" : sc(b.ci_low) + " to " + sc(b.ci_high)}</span></div>
      <div class="${v[1]}" style="font-weight:600;margin-top:8px">${v[0]}</div></div>`;
  }).join("");
  const rows = (R.strategies || []).filter(s => !s.blend);
  const sb = BLEND && BLEND.strategy_check;
  if (sb && !rows.some(r => r.id === sb.id)) rows.push({...sb, fromBlend: true});
  rows.sort((a, b) => (b.avg_pnl ?? -9) - (a.avg_pnl ?? -9));
  $("btStrats").innerHTML = rows.map(s => { const v = btVerdict(s); return `<tr><th scope="row" style="font-weight:600">${esc(s.name)}${s.fromBlend ? ' <span class="dim small">(blend test)</span>' : ""}</th>
      <td class="num">${(s.n || 0).toLocaleString()}</td><td class="num">${pct(s.win_rate)}</td><td class="num ${cls(s.avg_pnl)}">${sc(s.avg_pnl)}</td>
      <td class="num dim">${s.ci_low == null ? "–" : sc(s.ci_low) + " to " + sc(s.ci_high)}</td><td class="${v[1]}" style="font-weight:600">${v[0]}</td></tr>`; }).join("");
  $("btAcc").innerHTML = (R.checkpoints || []).map(c => { const ours = c.ours_h2h ?? c.ours, win = ours < c.kalshi;
    return `<tr><td>${c.left >= 120 ? c.left / 60 + " min" : c.left + " sec"}</td><td class="num ${win ? "up" : ""}">${ours.toFixed(4)}</td><td class="num ${win ? "" : "up"}">${c.kalshi.toFixed(4)}</td></tr>`; }).join("");
  const B = BLEND;
  if (!B || B.missing){ setText("blHead", ""); $("blBody").textContent = "Not trained yet. Run python -m s33k3r.blend --strategy early_blend."; return; }
  const g = B.gate || {}, t = (B.trades || {}).all || {};
  setText("blHead", `${(B.windows || 0).toLocaleString()} unseen rounds, ${g.passed ? "passed its test" : "did not pass its test"}`);
  let h = `<div>More accurate than Kalshi at ${g.beats_kalshi_at} of ${g.checkpoints} moments. All its calls: ${(t.n || 0).toLocaleString()} calls, <span class="${cls(t.avg_pnl)}">${sc(t.avg_pnl)}</span> each (range ${sc(t.ci_low)} to ${sc(t.ci_high)}).</div>`;
  if (sb){
    h += `<div style="margin-top:8px"><b style="color:var(--text)">${esc(sb.name)}:</b> ${(sb.n || 0).toLocaleString()} calls, <span class="${cls(sb.avg_pnl)}">${sc(sb.avg_pnl)}</span> each (range ${sc(sb.ci_low)} to ${sc(sb.ci_high)}).</div>`;
    const per = sb.by_period || [];
    if (per.length) h += `<div style="margin-top:6px">By quarter: ` + per.map(q => `${new Date(q.from * 1000).toLocaleDateString([], {month: "short", year: "2-digit"})} <span class="mono ${cls(q.avg_pnl)}">${sc(q.avg_pnl)}</span>`).join(", ") +
      `. Positive in ${per.filter(q => q.avg_pnl > 0).length} of ${per.length}.</div>`;
  }
  $("blBody").innerHTML = h;
}

// a small line chart with labels on the right and a pop-up under the pointer
function plot(id, o){
  const el = $(id); if (!el) return;
  const W = Math.max(200, el.clientWidth), H = el.clientHeight || 150, [lo, hi] = o.y;
  const X = i => o.x > 1 ? i / (o.x - 1) * W : 0, Y = v => H - 4 - (Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo || 1) * (H - 8), P = a => a.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join("");
  const n = o.line.length, last = n ? o.line[n - 1] : null, band = (o.band || []).map((b, i) => b && [X(i), Y(b[1]), Y(b[0])]).filter(Boolean);
  let svg = band.length > 1 ? `<path d="${P(band.map(b => [b[0], b[1]]))}${P(band.slice().reverse().map(b => [b[0], b[2]])).replace("M", "L")}Z" fill="rgba(167,142,255,.17)"/>` : "";
  svg += o.refs.map(r => `<line x1="0" x2="${W}" y1="${Y(r.v)}" y2="${Y(r.v)}" stroke="${r.color}" ${r.dash ? 'stroke-dasharray="5 5"' : ""}/>`).join("");
  if (n > 1) svg += `<path d="${P(o.line.map((v, i) => [X(i), Y(v)]))}" fill="none" stroke="#9B87FF" stroke-width="2" stroke-linejoin="round"/><circle cx="${X(n - 1)}" cy="${Y(last)}" r="4.5" fill="#9B87FF" stroke="#0E0B1C" stroke-width="2"/>`;
  const labs = o.refs.map(r => ({y: Y(r.v), t: r.text})).concat(n > 1 ? [{y: Y(last), t: o.fmt(last), now: 1}] : []).sort((a, b) => a.y - b.y);
  const mid = labs.findIndex(q => q.now), at = Math.max(0, mid);      // labels sit at the right edge; the live one keeps its place and pushes the others apart
  for (let i = at + 1; i < labs.length; i++) labs[i].y = Math.max(labs[i].y, labs[i - 1].y + 16);
  for (let i = at - 1; i >= 0; i--) labs[i].y = Math.min(labs[i].y, labs[i + 1].y - 16);
  const lab = labs.map(q => `<span class="y${q.now ? " now" : ""}" style="top:${q.y}px">${q.t}</span>`).join("");
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" aria-hidden="true">${svg}</svg>${lab}` + (n < 2 && o.empty ? `<div class="msg">${o.empty}</div>` : "");
  el.onpointermove = n > 1 ? e => {
    const i = Math.max(0, Math.min(n - 1, Math.round((e.clientX - el.getBoundingClientRect().left) / W * (o.x - 1))));
    el.querySelectorAll(".cur,.tip").forEach(q => q.remove());
    el.insertAdjacentHTML("beforeend", `<i class="cur" style="left:${X(i)}px"></i><span class="tip" style="${X(i) > W / 2 ? `right:${W - X(i) + 8}px` : `left:${X(i) + 8}px`}">${esc(o.tip(i))}</span>`);
  } : null;
  el.onpointerleave = () => el.querySelectorAll(".cur,.tip").forEach(q => q.remove());
}

// ================================================================= TradingView (live market, exchange price)
let tvWidget = null;
function initTradingView(){
  if (tvWidget || !document.getElementById("tvchart")) return;
  if (!window.TradingView){ $("tvchart").innerHTML = '<p class="tvoff"><b>TradingView\'s chart didn\'t load.</b>An ad blocker or no internet can cause this. Allow tradingview.com and reload, or use the Bitcoin price tab, which has the same candles.</p>'; return; }
  try {
    tvWidget = new TradingView.widget({
      container_id: "tvchart", autosize: true, symbol: "COINBASE:BTCUSD", interval: "1",
      timezone: "America/Chicago", theme: "dark", style: "1", locale: "en",
      hide_side_toolbar: false, allow_symbol_change: true, backgroundColor: "rgba(0,0,0,0)"
    });
  } catch (e) { /* offline or blocked — leave the pane empty, the bot chart still works */ }
}

// chart source tabs: the bot's BRTI chart or the exchange (TradingView), one panel
function chartMode(mode){
  const tv = mode === "tv", cd = mode === "candles", other = tv || cd;
  document.querySelectorAll("[data-src]").forEach(x => x.setAttribute("aria-pressed", x.dataset.src === (tv ? "tv" : "bot")));
  $("botPane").hidden = $("botLegend").hidden = $("layerSeg").hidden = $("typeSeg").hidden = other; document.querySelector(".chartbar").hidden = other;
  $("candlePane").hidden = $("cdLegend").hidden = !cd; $("tvchart").hidden = $("tvLegend").hidden = !tv; $("sizeBar").hidden = tv;
  if (tv) initTradingView(); else if (!cd) setTimeout(fitChart, 0);
  document.querySelectorAll("[data-tf]").forEach(x => x.setAttribute("aria-pressed", !cd && x.dataset.tf === tf));
  if (!cd) document.querySelectorAll("[data-ctf]").forEach(x => x.setAttribute("aria-pressed", "false"));
}
document.querySelectorAll("[data-src]").forEach(b => b.addEventListener("click", () => { if (b.dataset.src === "bot" && window.store) store.set("live_tf", 0); chartMode(b.dataset.src); }));

function hideSplash(){
  const sp = $("splash"); if (!sp || sp.classList.contains("out")) return;
  sp.classList.add("out"); setTimeout(() => sp.remove(), 450);
}
(function splashOnce(){                    // the full logo, once per browser session, never blocking for long
  const sp = $("splash"); if (!sp) return;
  let seen = false; try { seen = sessionStorage.getItem("s33k3r_splash") === "1"; sessionStorage.setItem("s33k3r_splash", "1"); } catch (e) {}
  if (seen) { sp.remove(); return; }
  sp.classList.add("on"); setTimeout(hideSplash, 2200);
})();

// ================================================================= start
route();
paintAlertBtn();
pollState().then(() => { pollChart(); if (location.hash === "#portfolio") loadMonth(); });
pollCalls();
// ================================================================= MOMENTS
let mmTop = null, mmAll = false, mmSig = "";
const MM_ICON = {up: "▲", down: "▼", bot: "◆"};
function renderMoments(){
  const el = $("moments"), all = (S && S.moments) || []; if (!el || !all.length) return;
  const rows = mmAll ? all : all.slice(0, 6), sig = rows.map(r => r.id).join() + mmAll;
  if (sig !== mmSig){
    mmSig = sig;
    el.innerHTML = rows.map(r => `<li class="${mmTop != null && r.id > mmTop ? "new" : ""}${r.kind === "take" ? " take" : ""}">
      <i class="${r.dir === "up" || r.dir === "down" ? r.dir : r.dir === "bot" ? "acc" : "dim3"}" aria-hidden="true">${MM_ICON[r.dir] || "•"}</i>
      <span>${esc(r.text)}</span><time data-ts="${r.ts}" title="${clockS(r.ts)}"></time></li>`).join("");
    mmTop = all[0].id;
    $("mmMore").hidden = all.length <= 6; setText("mmMore", mmAll ? "Show less" : "Show more");
  }
  el.querySelectorAll("time").forEach(t => { const v = ago(+t.dataset.ts); if (t.textContent !== v) t.textContent = v; });
}
$("mmMore").onclick = () => { mmAll = !mmAll; renderMoments(); };

// ================================================================= DECISION LOG
let DL = null, dlFilter = "all";
async function loadDecisions(){
  try { DL = await get("/api/decisions?n=40"); } catch (e) { return; }
  renderDecisions();
}
let lastSettled = null, freshRound = null;
function stamp(r){                                                  // a round just ended: stamp the winner, then it drops into the strip
  const up = r.result === "yes", took = r.pnl != null;
  $("stamp").innerHTML = `<div class="stamp ${up ? "up" : "down"}">${up ? "▲ UP" : "▼ DOWN"} won<small>${took ? `Bot said ${r.side === "YES" ? "UP" : "DOWN"}: ${sc(r.pnl)}` : "The bot stayed out"}</small></div>`;
  clearTimeout(stamp.t); stamp.t = setTimeout(() => { $("stamp").innerHTML = ""; freshRound = null; }, 3600);
}
function renderRounds(){
  const el = $("roundStrip"); if (!el || !DL) return;
  const done = (DL.rows || []).filter(r => r.result).slice(0, 8).reverse(), top = done[done.length - 1];
  if (top && lastSettled && top.ticker !== lastSettled && !(S && S.headline && S.headline.take)){ freshRound = top.ticker; stamp(top); }
  if (top) lastSettled = top.ticker;
  el.innerHTML = '<span class="rlbl">Last 8</span>' + (done.map(r => {
    const up = r.result === "yes", took = r.decision === "take" || r.decision === "watch";
    const won = took && r.pnl != null ? r.pnl > 0 : null;
    const tip = `${clock(r.open_ts)} · ${up ? "UP" : "DOWN"} won` + (took ? ` · bot ${r.side === "YES" ? "UP" : "DOWN"} ${sc(r.pnl)}` : " · stayed out");
    return `<span class="rchip ${up ? "up" : "down"}${took ? " took" : ""}${r.ticker === freshRound ? " new" : ""}" title="${esc(tip)}">${up ? "▲" : "▼"}${took ? `<i class="${won ? "w" : "l"}">${won ? "✓" : "✗"}</i>` : ""}</span>`;
  }).join("") || '<span class="dim3 small">Rounds show here as they settle.</span>')
    + '<span class="rlegend"><span class="rchip took mini"></span> bot called it</span>';
}
function renderDecisions(){
  if (!DL) return;
  renderRounds();
  const c = DL.counts || {}, rows = (DL.rows || []).filter(r => dlFilter === "all" ? true : dlFilter === "calls" ? (r.decision === "take" || r.decision === "watch") : r.decision === "skip");
  const taken = (DL.rows || []).filter(r => r.decision === "take" && r.pnl != null), tp = taken.reduce((a, r) => a + r.pnl, 0);
  $("dlSum").innerHTML = `<span><b>${c.rounds || 0}</b> rounds</span><span><b class="acc">${c.take || 0}</b> taken</span><span><b>${c.watch || 0}</b> watched</span><span><b>${c.skip || 0}</b> skipped</span>`
    + `<span class="grow"></span><span class="dim">taken calls here: ${taken.length ? `<b class="${cls(tp)}">${sc(tp / taken.length)}</b> /contract` : "none settled"}</span>`;
  const DEC = {take: ["take", "Take"], watch: ["watch", "Watched"], skip: ["skip", "Skip"], pending: ["pending", "Live"]};
  $("dlRows").innerHTML = rows.map(r => {
    const d = DEC[r.decision] || ["skip", r.decision];
    const side = r.side ? `<span class="${r.side === "YES" ? "up" : "down"}">${r.side === "YES" ? "▲ UP" : "▼ DOWN"}</span> <span class="dim3">${cents(r.price)}</span>` : '<span class="dim3">—</span>';
    const ge = r.grade ? `<span class="grade xs ${r.grade.toLowerCase()}">${r.grade}</span> <span class="${cls(r.edge)}">${sc(r.edge)}</span>` : '<span class="dim3">—</span>';
    const res = r.result ? `<span class="${r.result === "yes" ? "up" : "down"}">${r.result === "yes" ? "▲ UP won" : "▼ DOWN won"}</span>` : '<span class="dim3">open</span>';
    const pl = r.pnl != null ? `<span class="${cls(r.pnl)}">${sc(r.pnl)}</span>` : r.decision === "skip" && r.result ? '<span class="dim3">stayed out</span>' : '<span class="dim3">—</span>';
    const oth = (r.others || []).length ? `<span class="dim3" title="${esc(r.others.map(o => o.strategy + " " + o.side).join(", "))}"> · +${r.others.length} other</span>` : "";
    return `<tr class="dl-${d[0]}"><td class="mono">${clock(r.open_ts)}<span class="dim3"> · ${usd(r.strike)}</span></td>
      <td><span class="dec ${d[0]}">${d[1]}</span></td><td>${side}</td><td class="num">${ge}</td>
      <td class="why dim">${esc(human(r.reason || ""))}${oth}</td><td>${res}</td><td class="num">${pl}</td></tr>`;
  }).join("") || '<tr><td colspan="7" class="dim">Nothing here yet. Every round gets a row once the bot has watched it.</td></tr>';
}
document.querySelectorAll("[data-dl]").forEach(b => b.addEventListener("click", () => {
  dlFilter = b.dataset.dl;
  document.querySelectorAll("[data-dl]").forEach(x => x.setAttribute("aria-pressed", x === b ? "true" : "false"));
  renderDecisions();
}));

// ================================================================= PROOF
async function loadProof(){
  let d; try { d = await get("/api/proof"); } catch (e) { setText("prText", "Couldn't load the proof record."); return; }
  const v = d.verdict || {};
  setText("prStage", v.label || "–", "stage " + (v.stage || ""));
  setText("prText", v.text || "");
  setText("prN", d.n ? String(d.n) : "0");
  setText("prWin", d.n ? `${d.wins} · ${Math.round(100 * d.wins / d.n)}%` : "–");
  setText("prAvg", sc(d.avg), "mono " + cls(d.avg));
  setText("prRange", d.lo == null ? "need 2+ calls" : `${sc(d.lo)} to ${sc(d.hi)}`, "mono");
  const L = d.lines || {}, goal = L.look_n || 200, mk = d.mark || {};
  setText("prMark", sc(mk.avg), "mono " + cls(mk.avg)); setText("prBank", "$" + (d.bank == null ? 1 : d.bank).toFixed(2), "mono");
  $("prBar").style.width = Math.min(100, 100 * (d.n || 0) / goal) + "%";
  $("prTick").style.left = Math.min(100, 100 * (L.early_stop_n || 30) / goal) + "%";
  setText("prProg", `${Math.min(d.n || 0, goal)} of ${goal} rounds to the one look`);
  setText("prNeed", d.pace == null ? "" : `recent pace: about ${Math.round(d.pace)} in 8 weeks`);
  // running average chart
  const svg = $("prChart"), W = 1000, H = 220, pts = d.series || [];
  const vis = pts.slice(Math.min(10, Math.max(0, pts.length - 2)));      // first few calls are pure noise: don't let them set the scale
  const ext = vis.flatMap(p => [p.avg, p.lo, p.hi]).filter(v => v != null);
  const lo = Math.max(-0.35, Math.min(-0.06, ...ext) - 0.02), hi = Math.min(0.35, Math.max(0.1, ...ext) + 0.02);
  const y = v => H - (Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo) * H;
  const hl = (v, col, dash) => `<line x1="0" x2="${W}" y1="${y(v)}" y2="${y(v)}" stroke="${col}" stroke-width="1.5" ${dash ? 'stroke-dasharray="6 6"' : ""} vector-effect="non-scaling-stroke"/>`;
  let body = hl(0, "#6C6A92") + hl(L.backtest || 0.05, "#42E29B", 1);
  if (pts.length > 1){
    const x = i => i / (pts.length - 1) * W;
    const line = pts.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.avg).toFixed(1)}`).join("");
    const bi = pts.map((p, i) => [i, p]).filter(([, p]) => p.lo != null);
    if (bi.length > 1){
      const up = bi.map(([i, p], k) => `${k ? "L" : "M"}${x(i).toFixed(1)},${y(p.hi).toFixed(1)}`).join("");
      const dn = bi.slice().reverse().map(([i, p]) => `L${x(i).toFixed(1)},${y(p.lo).toFixed(1)}`).join("");
      body += `<path d="${up}${dn}Z" fill="rgba(155,135,255,.13)"/>`;
    }
    body += `<path d="${line}" fill="none" stroke="#9B87FF" stroke-width="2.5" vector-effect="non-scaling-stroke"/>`;
  } else {
    body += `<text x="${W / 2}" y="${H / 2 - 12}" text-anchor="middle" fill="#6C6A92" font-size="15" font-family="JetBrains Mono, monospace">The line starts once grade-A calls settle</text>`;
  }
  svg.innerHTML = body;
  await loadReports(); const fd = fade(); $("fadeBox").hidden = !(fd && fd.quiet);
  if (fd) setText("fadeText", `Only ${fd.recent} of the ${fd.total} grade-A calls in the full-year test came in the last 3 months. At that pace this won't reach ${goal} rounds any time soon.`);
  // latest calls
  $("prRows").innerHTML = (d.recent || []).map(r => `<tr>
    <td class="mono">${esc(new Date(r.opened_ts * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}))}</td>
    <td>${esc((r.coin || "").toUpperCase())}</td><td class="${r.side === "YES" ? "up" : "down"}">${r.side === "YES" ? "▲ UP" : "▼ DOWN"}</td>
    <td class="num">${Math.round(r.price * 100)}¢</td><td class="num">${r.secs_left == null ? "–" : Math.round(r.secs_left / 60) + "m"}</td>
    <td class="num">${r.ask_size == null ? "–" : Math.round(r.ask_size)}</td><td class="num ${cls(r.mark)}">${sc(r.mark)}</td><td class="num ${cls(r.pnl)}">${sc(r.pnl)}</td></tr>`).join("")
    || '<tr><td colspan="8" class="dim">No settled grade-A calls yet. They show up here as rounds close.</td></tr>';
  // coins
  $("prCoins").innerHTML = (d.coins || []).map(c => `<div class="kv"><span><b style="font-weight:600">${esc(c.name)}</b>
      <span class="tag ${c.counts ? "yes" : "off"}" style="margin-left:6px">${c.counts ? "counts" : "shown only"}</span>
      ${c.running ? "" : '<span class="tag watch" style="margin-left:4px">not running</span>'}</span>
      <span class="mono">${c.n} · <span class="${cls(c.avg)}">${sc(c.avg)}</span></span></div>
      ${!c.counts && c.backtest ? `<div class="note" style="margin:-2px 0 4px">${esc(c.backtest.why)}</div>` : ""}
      ${c.older_rules ? `<div class="note" style="margin:-2px 0 4px">${c.older_rules} calls from older rules not counted</div>` : ""}`).join("");
  const f = d.fills || {};
  setText("prFillK", f.known ? `${f.known} of ${d.calls}` : "–");
  setText("prFillA", f.avg_size == null ? "–" : Math.round(f.avg_size) + " contracts");
  setText("prFillT", f.known ? `${f.thin} (${Math.round(100 * f.thin / f.known)}%)` : "–", "mono " + (f.known && f.thin / f.known > 0.25 ? "down" : ""));
}

loadReports();
setInterval(pollState, 1000);
setInterval(() => { if (!location.hash || location.hash === "#live") loadDecisions(); }, 15000);
loadDecisions();
setInterval(tickClock, 250);
setInterval(pollChart, 5000);
setInterval(pollCalls, 5000);
setInterval(() => { if (location.hash === "#strategies") loadStrategies(); }, 15000);
setInterval(() => { if (location.hash === "#portfolio") loadMonth(); }, 60000);
setInterval(() => { if (location.hash === "#proof") loadProof(); }, 30000);
