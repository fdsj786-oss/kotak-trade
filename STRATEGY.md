# Strategy v2 1Jan2027 book learnings
Long CE/PE only, delta0.45-0.60, qty25, SL22 target44, cap600/day, max2 A+, entry09:30-14:30 hard exit15:10, no naked/spreads/condor/calendar/straddle (max-loss/margin>cap).
Filters before arming monitor.json: trend VWAP/EMA (+afternoon EMA stack), ADX trend not sideways, pullback hold +5min confirm, IV not expensive/VIX spike, breakeven inside R1/S1, bid-ask<=3, max_premium, ATR noise check, conflicting indicators veto, rangebound stand aside.
monitor.json must include filters_pass:true + pretrade card fields; monitor.py refuses signal if filters_pass is not true.
Theta rent: 45min time-stop, no expiry afternoon, trail +8->+2 +15->+8 +25->+15, reversal invalidation exit.
ML papers rejected live; journal confluence only.
Automation v3: monitor poll2s, trigger must hold30s before signal (anti-wick), filters_pass+date+max_premium required. Gemini webhook/2min guard rejected: no broker webhook, cron budget.
