"""Choose a firm's decision at each leadership meeting, in the Sri Lanka 2026 market.

The view v contains:
- week (one-based), date, firm (ID), type (services, product or centre) and regions (client or parent markets).
- genes: pricing (time, fixed or outcome billing), autonomy (AI use 0-3), review (quality checks 0-3),
  junior (wanted share of juniors) and bench (wanted spare capacity).
- cash, weekly_cost and bonus_due (staff bonus earned but not yet paid), in thousands of US dollars.
- senior, junior: people now. joining, leaving: people on their way in or out. left_since_last_meeting: resignations.
- limit: the most people that can be added or cut in one band at one meeting.
- pay: pay against the market (1.0 is the market rate). job_market: jobs elsewhere (1.0 is normal; low means people stay). exit_cost: average package per person, by band.
- price: the current price multiplier. fair_price: what clients think is reasonable now.
- reputation, defects, backlog and rework. capacity: units a week right now. usual_capacity: in an average week.
- orders, done: units arriving and finished a week, averaged over the last four weeks.
- history: up to six past decisions. events: up to four weeks of public news. own_news: this firm's own news.
- culture_change: set for a quarter after this firm's genes change, otherwise None.
- rivals: live rivals' firm IDs, types, prices and reputations.
- services only: owed_by_clients, largest_client (share of work), renewing_soon (share of work within 13 weeks).
- product only: recurring_revenue, a year. centre only: parent (its health) and approved_work (units a week).

Return a dict with hire_senior and hire_junior (headcount changes, clamped to the limit), price (clamped to within
10% of the current price, then to 0.5 through 1.5) and memo (cut at 400 characters). Three numbers are optional:
pay (wanted pay against market; nominal pay never falls), offer (0.8 to 1.5 times the legal exit package; a better
offer moves more people) and approval (1 uses the Labour Commissioner: certain, but 8 to 26 weeks on full pay).

How the market works:
- A meeting happens every four weeks for 104 weeks. The same policy runs all eight firms: two centres, two product
  firms and four services firms of 40 to 400 people.
- A senior delivers 1 unit a week and a junior about 0.63, before AI, review and holidays.
- Hires arrive after about 10 weeks (senior) or 5 (junior) and work at half speed for 12 weeks.
- People past six months leave only by agreement, with approval, or by resigning. About 18% resign in a normal year;
  late work, layoffs, a thin bonus and low pay raise that, and October and November are the peak. Fewer resign when
  job_market is low.
- The yearly bonus is paid at the end of September: a tenth of pay times 0.65 to 1.15, depending on the firm's year.
- Services firms sell through contracts, so a price change reaches new and renewed work only. Product firms turn
  spare capacity into features and sales. Centres are paid cost plus 10% and ignore price.
- Clients expect lower prices as AI improves. A backlog above two weeks of capacity hurts reputation.
- A services or product firm that stays below zero cash for four weeks fails.

The score is world.score: 1,000 means no value was created, and each 10 points is 1% of a firm's opening yearly
income, averaged over the eight firms. The combined score is the mean gain over world.rules on 48 fixed search seeds.
A winner is confirmed only if it beats world.rules on at least 60 of 96 unseen seeds. The starting block is
world.rules written out, and it already skips raises (pay 0.5), so that alone gains nothing.

Only math may be imported. Files, print, and names starting with an underscore are rejected.
"""
import math


def decide(v):
    # EVOLVE-BLOCK-START
    people, usual = v["senior"] + v["junior"] + v["joining"] - v["leaving"], v["usual_capacity"]
    d = {"hire_senior": 0, "hire_junior": 0, "price": 1.15 * v["fair_price"], "pay": .5, "memo": ""}
    per_head = usual / max(1, v["senior"] + v["junior"])
    need = (v["orders"] + v["rework"] / 8 + max(0, v["backlog"] - v["capacity"]) / 13) / max(.01, per_head)
    want = need * (1 + v["genes"]["bench"]) + (.03 * people if v["type"] == "product" else 0)
    gap, short = want - people, v["junior"] < v["genes"]["junior"] * (v["senior"] + v["junior"])
    if gap > .02 * people and v["cash"] > 3 * v["weekly_cost"]:
        d["hire_junior" if short else "hire_senior"] = min(v["limit"], math.ceil(gap))
    elif gap < -.15 * people and v["week"] <= 91:
        d["hire_senior" if short or v["junior"] < 2 else "hire_junior"] = -min(v["limit"], math.ceil(-gap / 3))
    return d
    # EVOLVE-BLOCK-END
