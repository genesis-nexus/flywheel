"""Choose a firm's decision at each leadership meeting, in the Sri Lanka 2026 market.

The view v contains:
- week (one-based), date, firm (ID), type (services, product or centre) and regions (client or parent markets).
- genes: pricing (time, fixed or outcome billing), autonomy (AI use 0-3), review (quality checks 0-3),
  junior (wanted share of juniors), bench (wanted spare capacity) and four habits, 0-3: care (time for people), vision
  (clear direction), control (how closely work is checked and reported) and pressure (pushing people when work is late).
- cash, weekly_cost and bonus_due (staff bonus earned but not yet paid), in thousands of US dollars.
- senior, junior: people now. joining, leaving: people on their way in or out. left_since_last_meeting: resignations.
- limit: the most people that can be added or cut in one band at one meeting.
- pay: pay against the market (1.0 is the market rate). job_market: jobs elsewhere (1.0 is normal; low means people stay). exit_cost: average package per person, by band.
- price: the current price multiplier. fair_price: what clients think is reasonable now.
- people: the staff survey. team_morale and manager_satisfaction (0-100, 60 is an ordinary month), past_surveys as
  [week, morale, managers], morale_reasons and manager_reasons in points, and people_time, control, overtime and
  clear_direction (0-3) as they stand now.
- reputation, defects, backlog and rework. capacity: units a week right now. usual_capacity: in an average week.
- orders, done: units arriving and finished a week, averaged over the last four weeks.
- history: up to six past decisions. events: up to four weeks of public news. own_news: this firm's own news.
- culture_change: set for a quarter after this firm's genes change, otherwise None.
- rivals: live rivals' firm IDs, types, prices and reputations.
- services only: owed_by_clients, largest_client (share of work), renewing_soon (share of work within 13 weeks).
- product only: recurring_revenue, a year. centre only: parent (its health) and approved_work (units a week).

Return a dict with hire_senior and hire_junior (headcount changes, clamped to the limit), price (clamped to within
10% of the current price, then to 0.5 through 1.5) and memo (cut at 400 characters). These numbers are optional:
pay (wanted pay against market; nominal pay never falls), offer (0.8 to 1.5 times the legal exit package; a better
offer moves more people), approval (1 uses the Labour Commissioner: certain, but 8 to 26 weeks on full pay),
people_time (0 to .10 of the week for one-to-ones and coaching), control (0 to 3), overtime (0 to .25 extra hours) and
share_plan (1 to explain this month where the firm is going). Left out, the firm keeps its habit or last choice.

How the market works:
- A meeting happens every four weeks for 104 weeks. The same policy runs all eight firms: two centres, two product
  firms and four services firms of 40 to 400 people.
- A senior delivers 1 unit a week and a junior about 0.63, before AI, review and holidays.
- Hires arrive after about 10 weeks (senior) or 5 (junior) and work at half speed for 12 weeks.
- People past six months leave only by agreement, with approval, or by resigning. About 18% resign in a normal year;
  low morale and low pay raise that, and October and November are the peak. Fewer resign when job_market is low.
- Morale falls with late work, long hours, micromanaging, no direction and layoffs, and falls faster than it recovers.
  Low morale means more resignations, less output and more defects. Long hours add work for a few weeks, then cost it.
- The yearly bonus is paid at the end of September: a tenth of pay times 0.65 to 1.15, depending on the firm's year.
- Services firms sell through contracts, so a price change reaches new and renewed work only. Product firms turn
  spare capacity into features and sales. Centres are paid cost plus 10% and ignore price.
- Clients expect lower prices as AI improves. A backlog above two weeks of capacity hurts reputation.
- A services or product firm that stays below zero cash for four weeks fails.

The score is world.score: 1,000 means no value was created, and each 10 points is 1% of a firm's opening yearly
income, averaged over the eight firms. The combined score is the mean gain over world.rules on 48 fixed search seeds.
A winner is confirmed only if it beats world.rules on at least 60 of 96 unseen seeds. The starting block is
world.rules written out. It already skips raises (pay 0.5), checks work lightly, shares the plan and keeps hours
normal, so those alone gain nothing.

Only math may be imported. Files, print, and names starting with an underscore are rejected.
"""
import math


def decide(v):
    # EVOLVE-BLOCK-START
    people, usual = v["senior"] + v["junior"] + v["joining"] - v["leaving"], v["usual_capacity"]
    d = {"hire_senior": 0, "hire_junior": 0, "price": 1.15 * v["fair_price"], "pay": .5,
         "people_time": .03, "control": 1, "share_plan": 1, "overtime": 0, "memo": ""}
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
