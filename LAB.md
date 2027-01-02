# S33K3R's strategy lab

One bot that can hold several strategies, test new ideas every day and correct its own mistakes. **Pretend money only.**
Nothing in `s33k3r/lab` can place an order, and it doesn't touch the Kalshi recorder, bot or database.

```bash
pip install -r requirements-lab.txt
export S33K3R_LAB_DIR=data/lab              # where its records live
python -m s33k3r.lab status
python -m s33k3r.lab update                 # trade and log every finished day
python -m s33k3r.lab screen idea.py         # first look, 2018 to 2021
python -m s33k3r.lab exam idea.py --name "..." --plain "..." --source "..." --source-data-to 2022-01   # its one try, 2022 onward
python -m s33k3r.lab page page/index.html
```

## How an idea gets in

An idea is one file with `weights(d)`: given weekday BTC and ETH bars, it returns the share of the account to hold in
each coin after each bar. No shorting, no borrowing, no looking ahead (the lab checks). An optional `SETTINGS` list gives
other settings that recalibration may try; the first one is what gets examined.

The file must also say, in `LOSING_SIDE`, who is on the other side of its trades and why they'd keep losing. It's written
before any test and frozen with the code. (Required since 2026-12-29, at Rashad's request. The first four ideas came before.)

An idea that needs more than prices lists the feed in `NEEDS`, such as `["premium"]` (what Bitcoin futures traders pay over
spot) or `["bonds_year_return"]` (US Treasury bonds, never traded). The feed must be in `data.FEEDS` and merged before the idea's exam, and a feed with any gap can't be used.

An idea can also trade commodity funds by listing them in `MARKETS`: GLD (gold), DBE (energy), DBB (industrial metals) and DBA
(farm goods). Each has its own cost, payouts are counted, and nothing trades on a US market holiday.

1. **Screen** on June 2018 to December 2021: it must make money, with at most a 20% chance of luck.
2. **Exam** on January 2022 onward, once per idea, at most 20 a year. It must make money (also one day late, and at
   triple cost), with at most a 1% chance of luck, a worst drop within 35%, and results less than 0.8 correlated with
   every strategy that ever got in.
3. **Paper**: it joins the bot from the next close, on prices that didn't exist when its code was frozen.

"Chance of luck" slides the strategy's own buy and sell pattern to every other starting point in the period, and counts how
often that does at least as well.

The slow trend strategy is the starter. It **failed** the 1% luck check (about 5%) and runs because Rashad chose it.

## How it corrects itself

| What | When | Rule |
|---|---|---|
| Bench | Daily | Its drop passes 1.5 times the worst drop in its exam (never more than 50%) |
| Bench | Every 63 trading days | Its total is below what the exam says should happen 1 time in 100 |
| Bring back | Every 63 trading days | Its total and its drop are back in the normal range |
| Recalibrate | Every 126 trading days | The setting with the best history runs beside the current one for the next 126 days, and takes over only if clearly better |
| Proven | Every 252 trading days | It grew, and beat always holding its own average amount, by more than luck explains. Stricter with more strategies and more checks |
| Hold off | Each run | Prices are late, missing, or differ from Coinbase by more than 1.5% |

Decisions take effect from the next close. A missed run changes nothing: the next one replays the missing days with the
same frozen rules. Ledger rows are never rewritten, and a run stops if a replay disagrees with them.

These numbers were fixed before any new idea was tried. Don't loosen them because of a result.

## Side-by-side test

Up to five strategies on the same live prices from the close on Monday 2027-01-11, each with its own pretend $1,000, with
holding Bitcoin, and a monthly gold and Bitcoin balance, beside them for comparison. Comparison lines are never judged. It's separate from the bot: being in it isn't passing the exam, and passing it
doesn't put a strategy in the bot. Records are in `race/` in the lab's folder.

- Entrants are named before the start, whatever their past-price results, and can't be added, removed or edited after it.
  They run on fixed settings at the lab's normal costs.
- A signal from another source, such as bond returns, is used as it stood on its day, even if the source corrects it later.
- Checks come every 126 trading days (about July 2027, then every six months).
- **Pass:** it grew and beat always holding its own average amount, both by more than luck explains, and never fell more than
  35% from its high. The 2.5% error allowance is shared between all entrants and all checks.
- **Out:** it fell more than 35% from its high. It keeps running, so the record is complete.

A clear answer is slow. In made-up results, a strategy about as good as slow trend's past passed within 2.5 years about 1 time
in 25, and one twice as good about 1 time in 3. A strategy with no skill passed about 1 time in 100.

## What it assumes

- The exam isn't fully unseen. Ideas published after 2022 had seen part of it (`source_data_to` records how much), and the
  trend strategy was picked after research on it. Only the paper account is a fresh test.
- Yearly figures count 252 bars a year, but there are about 261, so they're slightly understated.

- Trades at the weekday 21:00 UTC price, 0.03% cost per dollar traded and 0.25% a year, like a low-cost Bitcoin fund.
  Coinbase or Kraken fees would eat most of the trend strategy's gain.
- Bitcoin and Ethereum trade on US market holidays. When the bot rebalances on one, commodity funds use their last close.
- Commodity prices come from Yahoo's unofficial feed. Monthly returns for June 2017 to December 2026 matched Alpha Vantage
  within 0.1%, except that Yahoo hadn't listed the December 2026 payouts, so `markets.PAYOUTS` has them.
  DBE, DBB and DBA need that checked every December; if a strategy needs them, the lab holds
  off from December 15 until the payout is known, then fills the missed days in.
- Only slow, daily strategies in crypto and those four funds plug in today. Kalshi's 15-minute strategy needs its own feed of settled
  results, and shouldn't join unless it passes its own check.

## The daily run

Weekdays after the close, in the cloud. Rashad's laptop isn't involved.

1. `update`. If it says "Stopped", don't work around it: the bot is meant to hold off. Diagnose it, and don't edit the
   ledger, the registry or a frozen idea to make it pass.
2. Look for one genuinely different idea from published research, with the evidence behind it. Read `status` and the
   records first so nothing is tried twice, and skip small tweaks of an idea that already failed. A day with no good
   idea is a normal day.
3. Write it to a scratch file and `screen` it. Settle its settings on the 2018 to 2021 period only. Never compute 2022
   onward results outside `exam`.
4. Use `exam` only on an idea that passed the screen and has a reason to work. It gets one try.
5. `race`, to log the side-by-side test. If it stops, the bot's own run still counts.
6. `page`, then republish the results page.
7. Tell Rashad only if something changed: an idea joined, was benched, brought back, recalibrated or proven, or the bot
   has held off two runs in a row. On Fridays, give a three-line week in review.
