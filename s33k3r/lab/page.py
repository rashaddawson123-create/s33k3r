"""One self-contained results page. Only numbers from the registry, the ledger and the exam prices go in."""
from __future__ import annotations

import html
import json

from . import engine, gate, race, store

TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>S33K3R</title>
<meta name="claude:search" content="Results page of a self-correcting Bitcoin paper trading bot. Shows its pretend balance, the strategies it runs, every idea it tested and why it changed anything. Deep blue page with a line chart of the balance.">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Hanken+Grotesk:wght@300;400;600&display=swap">
<style>
:root{--bg:#0a2540;--deep:#071b30;--ink:#fff;--sky:#8fd3ff;--pink:#ff5c8a;--soft:#c4d6e6;--line:#29486a}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:400 16px/1.55 "Hanken Grotesk",system-ui,sans-serif;color-scheme:dark}
main>section{padding:36px max(16px,calc((100% - 1100px)/2))}
section:nth-child(even){background:var(--deep)}
h1{font-weight:300;font-size:clamp(32px,6vw,52px);line-height:1.05;margin:0 0 12px}
h2{font-weight:300;font-size:30px;line-height:1.1;margin:0 0 16px}
p{margin:0 0 12px;max-width:68ch;color:var(--soft)}b{font-weight:600;color:var(--ink)}
.keys{display:flex;flex-wrap:wrap;gap:12px 44px;margin:20px 0}.keys strong{display:block;font-weight:300;font-size:36px;line-height:1.1;font-variant-numeric:tabular-nums}
.keys span{color:var(--soft);font-size:15px}
svg{display:block;width:100%;height:320px}svg text{font:14px "Hanken Grotesk",system-ui,sans-serif}
.alert{background:var(--pink);color:#2b0010;padding:14px 18px;font-weight:600;max-width:none}
.row{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:6px 28px;padding:16px 0;border-top:1px solid var(--line)}
.row p{margin:0}.row h3{margin:0;font-size:19px;font-weight:600}.row div:last-child{color:var(--sky)}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}th,td{text-align:left;vertical-align:top;padding:10px 14px 10px 0;border-top:1px solid var(--line)}
th{font-weight:400;color:var(--soft);border:0}ul{list-style:none;margin:0;padding:0}li{display:grid;grid-template-columns:7.5em minmax(0,1fr);padding:10px 0;border-top:1px solid var(--line)}li span{color:var(--soft)}
a{color:var(--sky)}
@media(max-width:600px){.row{grid-template-columns:minmax(0,1fr)}thead{display:none}tr{display:block;border-top:1px solid var(--line);padding:10px 0}td{display:block;border:0;padding:2px 0}td::before{content:attr(data-l);color:var(--soft);margin-right:8px}li{grid-template-columns:minmax(0,1fr)}}
</style></head><body><main>
<section>__TOP__<svg id="c" role="img" aria-label="__ALT__"></svg><p>__NOTE__</p></section>
<section><h2>Strategies inside the bot</h2>__STRATS__</section>
__RACE__<section><h2>What it did and why</h2><ul>__EVENTS__</ul></section>
<section><h2>Every idea it has tested</h2><p>__RULES__</p><table><thead><tr><th>Idea</th><th>Result</th><th>Yearly, 2022 on</th><th>Worst drop</th><th>Chance it's luck</th></tr></thead><tbody>__IDEAS__</tbody></table></section>
</main><script>{
const D=__DATA__,s=document.getElementById('c'),draw=()=>{
const W=s.clientWidth,H=320,R=W<600?8:150,B=28,T=22,all=D.lines.flatMap(l=>l.y),lo=Math.min(...all),hi=Math.max(...all),pad=(hi-lo||10)*.06,
n=D.days.length,x=i=>i/Math.max(n-1,1)*(W-R),y=v=>T+(hi+pad-v)/(hi-lo+2*pad)*(H-T-B);
let o='';for(let k=0;k<4;k++){const v=lo+(hi-lo)*k/3;o+=`<line x1="0" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="#29486a"/><text x="2" y="${y(v)-5}" fill="#c4d6e6">$${Math.round(v).toLocaleString('en-US')}</text>`}
const m=Math.max(1,Math.ceil(n/(W<600?3:5)));for(let i=0;i<n-m/2;i+=m)o+=`<text x="${x(i)}" y="${H-6}" fill="#c4d6e6">${D.days[i]}</text>`;
D.lines.forEach(l=>{const last=l.y.length-1;o+=`<polyline fill="none" stroke="${l.c}" stroke-width="${l.w}" points="${l.y.map((v,i)=>x(i)+','+y(v)).join(' ')}"/>`+
(W<600?`<text x="${W-10}" y="${14+16*D.lines.indexOf(l)}" text-anchor="end" fill="${l.c}">${l.n}</text>`:`<text x="${x(last)+8}" y="${y(l.y[last])+5}" fill="${l.c}">${l.n}</text>`)});
s.setAttribute('viewBox',`0 0 ${W} ${H}`);s.innerHTML=o};const ro=new ResizeObserver(draw);ro.observe(s)}</script></body></html>
"""

e = html.escape
STATUS = {"running": "In the bot, on trial", "benched": "Benched", "failed": "Not used"}


def _pct(x: float) -> str:
    return f"{x:+.0%}"


def _exam_lines(idea: dict, d: dict) -> tuple[list, list, list]:
    close = store._close(d).loc[gate.EXAM_FROM:idea["exam"]["through"]]
    w = engine.weights(store.frozen(idea), d).loc[close.index]
    mine = store.START * store._run(d, w)
    hold = store.START * store._run(d, w * 0 + [float(a == "BTC") for a in w])
    return [f"{x:%b %Y}" for x in close.index[::5]], mine[::5].round(1).tolist(), hold[::5].round(1).tolist()


def build(d: dict) -> str:
    reg, rows = store.read(), store.ledger()
    bot = [r for r in rows if r["account"] == "bot"]
    inside = store.running(reg)
    bal = float(bot[-1]["balance"]) if bot else store.START
    held = float(store.accounts(reg, d)["bot"][0].iloc[-1].sum()) if bot else 0.0
    if bot:
        title = f"S33K3R has ${bal:,.2f} of pretend money, from $1,000"
    else:
        title = "S33K3R starts its first pretend $1,000 at the next close"
    top = f"<h1>{e(title)}</h1>"
    if reg.get("fault"):
        top += f'<p class="alert">Holding off: {e(reg["fault"]["text"])}. It will catch up on its next good run.</p>'
    top += ('<div class="keys">'
            f'<div><strong>{len(bot)}</strong><span>trading days so far</span></div>'
            f'<div><strong>{held:.0%}</strong><span>invested, the rest in cash</span></div>'
            f'<div><strong>{len(inside)}</strong><span>strategy running</span></div>'.replace(
                "strategy running", "strategy running" if len(inside) == 1 else "strategies running") +
            '<div><strong>Locked</strong><span>real money</span></div></div>')
    if len(bot) >= 10 or not inside:
        since = [r["bar"][5:] for r in bot]
        px = [float(r["price_btc"]) for r in bot]
        lines = [{"n": "Holding Bitcoin", "c": "#8fd3ff", "w": 1.5, "y": [round(1000 * p / px[0], 2) for p in px]},
                 {"n": "S33K3R", "c": "#ff5c8a", "w": 3, "y": [float(r["balance"]) for r in bot]}]
        note = f"Paper results since {bot[0]['bar']}, after costs." if bot else "No results yet."
    else:
        since, mine, hold = _exam_lines(inside[0], d)
        lines = [{"n": "Holding Bitcoin", "c": "#8fd3ff", "w": 1.5, "y": hold},
                 {"n": inside[0]["name"], "c": "#ff5c8a", "w": 3, "y": mine}]
        note = ("This chart is a test on past prices from 2022, not money the bot has made. "
                "The live paper chart replaces it after 10 trading days.")
    strats = ""
    for i in (x for x in reg["ideas"] if x["after"]):
        own = [r for r in rows if r["account"] == i["id"]]
        state = "In the bot, proven on paper" if i["proven"] else STATUS[i["status"]]
        extra = i["reason"] or (f"Its own account: ${float(own[-1]['balance']):,.2f}" if own else "Starts at the next close")
        strats += (f'<div class="row"><div><h3>{e(i["name"])}</h3><p>{e(i["plain"])}</p></div>'
                   f'<div>{e(state)}<p>{e(extra)}</p></div></div>')
    for x in reg.get("planned", []):
        strats += (f'<div class="row"><div><h3>{e(x["name"])}</h3><p>{e(x["plain"])}</p></div>'
                   f'<div>Not joined yet<p>{e(x["waiting"])}</p></div></div>')
    events = "".join(f"<li><span>{e(x['bar'])}</span>{e(x['text'])}</li>" for x in reversed(reg["events"][-30:]))
    ideas = ""
    examined = {i["hash"] for i in reg["ideas"]}
    for i in reversed(reg["ideas"]):
        x = i["exam"]
        res = "Passed" if x["passed"] else "Failed" + (", runs because Rashad chose it" if i["after"] else "")
        cells = [i["name"], res, _pct(x["yearly"]), _pct(x["worst_drop"]), f"{x['luck']:.0%}"]
        ideas += _row(cells)
    for x in reversed(list({s["hash"]: s for s in reg["screened"]}.values())):
        if x["hash"] not in examined:
            ideas += _row([x["id"].replace("_", " ").capitalize(), "Failed the first look, 2018 to 2021", "Not tested",
                           "Not tested", f"{x['luck']:.0%} in the first look"])
    rules = (f"An idea joins only if it passes on prices from 2022 on, with at most a {gate.EXAM_P:.0%} chance that it's "
             f"luck. Each gets one try, and there are {gate.EXAMS_PER_YEAR} tries a year ({store.exams_left(reg)} left). "
             "Ideas published after 2022 had already seen some of these prices, and Slow trend was picked after research on "
             "them, so their results here look better than they should. Only the paper account is a fresh test.")
    data = json.dumps({"days": since, "lines": lines}).replace("<", "\\u003c")
    out = TEMPLATE
    for k, v in {"TOP": top, "ALT": e(note), "NOTE": e(note), "STRATS": strats, "RACE": _race(), "EVENTS": events, "RULES": e(rules),
                 "IDEAS": ideas, "DATA": data}.items():
        out = out.replace(f"__{k}__", v)
    return out


def _race() -> str:
    table, r = race.standings(), race.read()
    if not table:
        return ""
    live = any(x["id"] == race.HOLD and race.rows() for x in table)
    words = {"running": "Running", "passed": "Passed", "out": "Out", "comparison": "For comparison"}
    heads = ["", "Live balance", "Live worst drop", "Status", "On past prices"]
    body = ""
    for x in table:
        p = x["past"]
        past = ("Not tested yet" if x["status"] != "comparison" else "") if not p else (
            f"{'Passed' if p['passed'] else 'Failed'} the {p['test']}: {_pct(p['yearly'])} a year, {p['luck']:.0%} luck")
        body += _row([x["name"], f"${x['balance']:,.2f}" if live else "Not started", _pct(x["worst_drop"]) if live else "",
                      words[x["status"]] if live or x["status"] == "comparison" else "Entered", past], heads)
    when = f"Since {r['start']}." if live else f"Starts at the close on {r['start']}."
    return (f'<section><h2>Side-by-side test</h2><p>{when} Each strategy gets its own pretend $1,000, separate from the bot. '
            "They're checked about every six months. Until then, who's ahead is mostly luck.</p><table><thead><tr>"
            f"{''.join(f'<th>{h}</th>' for h in heads)}</tr></thead><tbody>{body}</tbody></table></section>\n")


def _row(cells: list[str], heads=("", "Result", "Yearly", "Worst drop", "Luck")) -> str:
    return "<tr>" + "".join(f'<td data-l="{h}">{e(c)}</td>' for h, c in zip(heads, cells)) + "</tr>"
