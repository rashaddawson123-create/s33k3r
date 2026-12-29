// S33K3R v2 · shared paper journal: table with delete / add-notes, and the stats panel.
// Used by the Kalshi page and the spot page. Paper only.
(function () {
  const usd = (x, d = 2) => x == null ? "—" : "$" + Number(x).toLocaleString("en-US", {minimumFractionDigits: d, maximumFractionDigits: d});
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  const pct = x => x == null ? "—" : Math.round(x * 100) + "%";
  const rr = x => x == null ? "—" : `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(2)}R`;
  const COLS = 9;
  let opts = {}, rows = [];

  async function post(url, body) {
    const r = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body || {})});
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || r.statusText);
    return d;
  }

  function srcTag(r) {
    if (r.source === "kalshi-auto") return '<span class="tag off" title="Logged by the app from Kalshi\'s posted result">AUTO</span>';
    if (r.source === "brti-auto") return '<span class="tag off" title="Opened by the auto paper trader at late prices, before the price fix. Not counted.">BOT · OLD PRICES</span>';
    if (r.source === "brti-book") return '<span class="tag watch" title="Opened and settled by the auto paper trader">BOT</span>';
    if (r.source === "kalshi") return '<span class="tag off" title="Kalshi paper ticket, settled by hand">TICKET</span>';
    return "";
  }

  function rowHtml(r) {
    const R = parseFloat(r.r_multiple), pnl = parseFloat(r.pnl_usd);
    const dir = ["yes", "no"].includes(r.direction) ? r.direction.toUpperCase() : r.direction;
    const bot = r.source === "brti-auto" || r.source === "brti-book", pending = !bot && !String(r.emotion).trim();
    const canDelete = r.source === "manual";
    const emo = pending ? `<button class="mini" data-act="notes" data-i="${r.index}">Add notes</button>` : esc(r.emotion) || "—";
    const act = canDelete ? `<button class="mini ghost" data-act="del" data-i="${r.index}" title="Remove a test or typo">Delete</button>` : "";
    return `<tr data-i="${r.index}"><td class="mono">${esc(r.date_time)} ${srcTag(r)}</td><td>${esc(dir)}</td><td class="num">${bot ? "—" : esc(r.score) + "/4"}</td>
      <td>${r.rule_followed === "Y" ? '<span class="tag yes">Y</span>' : '<span class="tag no">N</span>'}</td>
      <td class="num ${R < 0 ? "down" : "up"}">${R > 0 ? "+" : ""}${R.toFixed(2)}R</td>
      <td class="num ${pnl < 0 ? "down" : "up"}">${pnl < 0 ? "−" : "+"}${usd(Math.abs(pnl))}</td>
      <td class="num">${emo}</td><td>${pending ? '<span class="dim3">notes to add</span>' : esc(r.lesson)}</td><td class="num">${act}</td></tr>`;
  }

  function drawRows(list) {
    rows = list || [];
    opts.tbody.innerHTML = rows.length ? rows.map(rowHtml).join("")
      : `<tr><td colspan="${COLS}" class="empty">No trades logged yet.</td></tr>`;
  }

  function inlineForm(tr, html) {
    const old = opts.tbody.querySelector("tr.inline");
    if (old) old.remove();
    const f = document.createElement("tr");
    f.className = "inline";
    f.innerHTML = `<td colspan="${COLS}">${html}</td>`;
    tr.after(f);
    return f;
  }

  function apply(d) {
    if (d.journal) drawRows(d.journal);
    if (d.stats) drawStats(d.stats);
    if (opts.onChange) opts.onChange(d);
  }

  function onClick(ev) {
    const b = ev.target.closest("button[data-act]");
    if (!b) return;
    const i = +b.dataset.i, r = rows.find(x => x.index === i), tr = b.closest("tr");
    if (!r) return;
    if (b.dataset.act === "del") {
      const f = inlineForm(tr, `<form class="log inl"><b>Delete this ${esc(r.date_time)} row?</b>
        <label class="wide">Why (kept in journal_deleted.csv)<input name="reason" maxlength="200" placeholder="e.g. test entry, typo" required></label>
        <div class="wide row-actions"><button class="btn" type="submit">Delete row</button><button class="btn" type="button" data-x>Keep it</button><span class="note msg"></span></div></form>`);
      f.querySelector("[data-x]").onclick = () => f.remove();
      f.querySelector("form").onsubmit = async e => {
        e.preventDefault();
        try { apply(await post("/api/journal/delete", {index: i, date_time: r.date_time, reason: e.target.reason.value})); }
        catch (err) { f.querySelector(".msg").textContent = err.message; }
      };
    } else if (b.dataset.act === "notes") {
      const f = inlineForm(tr, `<form class="log inl"><b>Notes for the ${esc(r.date_time)} ${esc(r.direction.toUpperCase())} ticket (${esc(r.result ? "settled " + r.result.toUpperCase() : "")})</b>
        <label>Rule followed<select name="rule_followed"><option value="y">Yes</option><option value="n">No</option></select></label>
        <label>Emotion (1 calm – 5 tilted)<select name="emotion"><option>1</option><option selected>2</option><option>3</option><option>4</option><option>5</option></select></label>
        <label class="wide">One-sentence lesson<input name="lesson" maxlength="300" required></label>
        <div class="wide row-actions"><button class="btn" type="submit">Save notes</button><button class="btn" type="button" data-x>Later</button><span class="note msg"></span></div></form>`);
      f.querySelector("[data-x]").onclick = () => f.remove();
      f.querySelector("form").onsubmit = async e => {
        e.preventDefault();
        const t = e.target;
        try {
          const d = await post("/api/journal/notes", {index: i, date_time: r.date_time, emotion: +t.emotion.value,
            lesson: t.lesson.value, rule_followed: t.rule_followed.value === "y"});
          apply(d);
          if (opts.onNotes) opts.onNotes(+t.emotion.value, t.rule_followed.value === "y", d);
        } catch (err) { f.querySelector(".msg").textContent = err.message; }
      };
    }
  }

  function line(label, b) {
    if (!b || !b.trades) return `<div class="kv"><span>${label}</span><span class="dim3">no trades yet</span></div>`;
    return `<div class="kv"><span>${label}</span><span class="mono">${b.trades} · ${pct(b.win_rate)} win · avg ${rr(b.avg_r)} · ${b.pnl < 0 ? "−" : "+"}${usd(Math.abs(b.pnl))}</span></div>`;
  }

  function drawStats(s) {
    if (!opts.stats) return;
    const n = s.profitable_rule_followed, g = s.goal;
    opts.stats.innerHTML = `
      <div class="riskgrid">
        <div><div class="eyebrow">Profitable trades, rules followed</div><b>${n} / ${g}</b>
          <div class="meter"><i style="width:${(s.goal_pct * 100).toFixed(1)}%"></i></div>
          <div class="note">${n >= g ? "Goal reached. Still paper until you say otherwise." : `${g - n} to go before real money is even discussed`}</div></div>
        <div><div class="eyebrow">Win rate</div><b>${pct(s.win_rate)}</b><div class="note">${s.wins} won · ${s.losses} lost · ${s.trades} total</div></div>
        <div><div class="eyebrow">Average R</div><b class="${(s.avg_r || 0) < 0 ? "down" : "up"}">${rr(s.avg_r)}</b>
          <div class="note">avg win ${rr(s.avg_win_r)} · avg loss ${rr(s.avg_loss_r)}</div></div>
        <div><div class="eyebrow">Discipline</div><b>${pct(s.rule_followed_pct)}</b>
          <div class="note">rules followed · avg emotion ${s.avg_emotion == null ? "—" : s.avg_emotion.toFixed(1)} · worst streak ${s.worst_streak}</div></div>
      </div>
      <div class="levels" style="margin-top:10px">${line("Kalshi 15m", s.kalshi)}${line("Spot", s.spot)}
        <div class="kv"><span>Total</span><span class="mono">${rr(s.total_r)} · ${s.pnl < 0 ? "−" : "+"}${usd(Math.abs(s.pnl))}</span></div></div>
      ${s.late ? `<p class="note" style="margin-top:10px">Not counted here: ${s.late} older bot tickets that used late prices, from before the price fix. They stay in the journal below.</p>` : ""}
      ${s.notes_to_add ? `<div class="err" style="margin-top:10px">${s.notes_to_add} auto-logged ticket(s) need your emotion and lesson: press <b>Add notes</b> in the journal.</div>` : ""}`;
  }

  window.Journal = {
    init(o) { opts = o; o.tbody.addEventListener("click", onClick); },
    rows: drawRows, stats: drawStats, apply,
    async load() { const d = await (await fetch("/api/account")).json(); apply(d); return d; },
  };
})();
