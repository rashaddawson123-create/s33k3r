// S33K3R v2 · calibration chart: predicted chance (x) vs how often that side actually won (y).
// Dots on the diagonal = well calibrated. Below it = the engine is overconfident.
(function () {
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  const pct = x => x == null ? "—" : Math.round(x * 100) + "%";
  const SERIES = [  // fixed order: engine first, Kalshi price second, your tickets third
    {key: "engine", name: "Engine (watched windows)", color: "#9B87FF", shape: "circle"},
    {key: "market", name: "Kalshi price (same moments)", color: "#F6C560", shape: "square"},
    {key: "tickets", name: "Your paper tickets", color: "#42E29B", shape: "diamond"},
  ];
  const W = 520, H = 320, L = 46, R = 14, T = 14, B = 40;
  const x = p => L + (p - 0.5) / 0.5 * (W - L - R);
  const y = p => T + (1 - p) * (H - T - B);

  function mark(s, b) {
    const cx = x(b.predicted), cy = y(b.actual), r = Math.max(5, Math.min(11, 4 + Math.sqrt(b.n)));
    const tip = `<title>${esc(s.name)}: said ${pct(b.predicted)}, won ${pct(b.actual)} (${b.n} checks, ${pct(b.lo)}–${pct(b.hi)} bin)</title>`;
    const ring = 'stroke="#14112A" stroke-width="2"';
    if (s.shape === "square") return `<rect x="${cx - r}" y="${cy - r}" width="${2 * r}" height="${2 * r}" rx="2" fill="${s.color}" ${ring}>${tip}</rect>`;
    if (s.shape === "diamond") return `<path d="M${cx} ${cy - r * 1.3}L${cx + r * 1.3} ${cy}L${cx} ${cy + r * 1.3}L${cx - r * 1.3} ${cy}Z" fill="${s.color}" ${ring}>${tip}</path>`;
    return `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${s.color}" ${ring}>${tip}</circle>`;
  }

  function svg(sets) {
    let g = "";
    for (let v = 0; v <= 1.0001; v += 0.1) {
      g += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="rgba(165,150,255,.08)"/>` +
           `<text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${Math.round(v * 100)}%</text>`;
    }
    for (let v = 0.5; v <= 1.0001; v += 0.1) g += `<text x="${x(v)}" y="${H - B + 18}" text-anchor="middle">${Math.round(v * 100)}%</text>`;
    g += `<line x1="${x(0.5)}" y1="${y(0.5)}" x2="${x(1)}" y2="${y(1)}" stroke="rgba(236,233,255,.35)" stroke-dasharray="4 4"/>`;
    g += `<text x="${x(0.97)}" y="${y(0.97) - 8}" text-anchor="end">perfect</text>`;
    g += `<text x="${(L + W - R) / 2}" y="${H - 4}" text-anchor="middle">chance the engine gave the favoured side</text>`;
    g += `<text transform="translate(12 ${(T + H - B) / 2}) rotate(-90)" text-anchor="middle">how often it won</text>`;
    SERIES.forEach(s => (sets[s.key]?.bins || []).forEach(b => { g += mark(s, b); }));
    return `<svg class="calib" viewBox="0 0 ${W} ${H}" role="img" aria-label="Calibration chart">${g}</svg>`;
  }

  function table(sets) {
    const rows = SERIES.filter(s => sets[s.key]?.n).map(s => {
      const d = sets[s.key];
      return d.bins.map(b => `<tr><td>${esc(s.name)}</td><td class="num">${pct(b.lo)}–${pct(b.hi)}</td><td class="num">${b.n}</td><td class="num">${pct(b.predicted)}</td><td class="num">${pct(b.actual)}</td></tr>`).join("");
    }).join("");
    return rows ? `<div class="tbl"><table><thead><tr><th>Source</th><th class="num">Bin</th><th class="num">Checks</th><th class="num">Said</th><th class="num">Won</th></tr></thead><tbody>${rows}</tbody></table></div>` : "";
  }

  window.Calib = {
    draw(el, d) {
      const sets = {engine: d.watched.engine, market: d.watched.market, tickets: d.tickets};
      const b = v => v == null ? "—" : v.toFixed(3);
      const legend = SERIES.map(s => `<span><i style="background:${s.color};width:10px;height:10px;border-radius:${s.shape === "circle" ? "50%" : "2px"};display:inline-block;margin-right:6px"></i>${esc(s.name)} · ${sets[s.key]?.n || 0} · Brier ${b(sets[s.key]?.brier)}</span>`).join("");
      const verdict = !d.watched.engine.n ? "No settled live checks yet. Leave the dashboard running on Live and this fills in as windows settle."
        : d.watched.windows < 200 ? `Only ${d.watched.windows} settled window(s) so far: too few to judge. Aim for 200+.`
        : d.watched.engine.brier < d.watched.market.brier ? "The engine's Brier score beats Kalshi's price on the same moments (lower is better)."
        : "Kalshi's price is as good as or better calibrated than the engine: treat the engine's 'edge' with suspicion.";
      el.innerHTML = `<div class="legend" style="flex-wrap:wrap">${legend}</div>${svg(sets)}
        <p class="note" style="margin:6px 0 10px">${esc(verdict)} ${d.watched.pending ? `${d.watched.pending} window(s) waiting for Kalshi's result.` : ""}</p>
        <details><summary class="note">Show the numbers</summary>${table(sets) || '<div class="empty">Nothing yet.</div>'}</details>`;
    },
  };
})();
