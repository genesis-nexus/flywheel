"""Choose a firm's decision at each leadership meeting.

The view v contains:
- week: the one-based simulation week.
- firm: this firm's ID.
- genes: pricing (time, fixed, or outcome billing), autonomy (AI use level),
  review (quality review level), junior (target junior staff share), and
  bench (staffing buffer used by the baseline's idle threshold).
- cash: cash on hand, in thousands.
- senior, junior: current headcounts by role.
- price: the current price multiplier.
- reputation: the firm's current standing with clients.
- backlog: units of client work waiting to be delivered.
- rework: units of work waiting to be fixed.
- capacity: units of work the firm can handle per week before shocks.
- history: up to six past decisions, including their memos.
- events: up to four recent weekly shocks (None when there was no shock).
- rivals: live rivals' firm IDs, prices, and reputations.

Return a dict with hire_senior and hire_junior (headcount changes, each
clamped to -3 through +3 per meeting), price (the requested multiplier,
clamped to within 10% of the current price, then to 0.5 through 1.5),
and memo (a note truncated to 400 characters).

How the market works:
- A meeting happens every four weeks for 104 weeks. The same policy runs all
  eight firms, and the score uses their total cash.
- A senior costs 1.9 a week and delivers 1 unit; a junior costs 0.8 and
  delivers 0.55. Hiring costs 6 a head and layoffs cost 4.
- A delivered unit earns about 2.5 times the price. Each firm also pays 4 a week.
- Clients expect lower prices as AI improves, and walk away if prices are high.
- A backlog above four weeks of capacity hurts reputation, which cuts demand.
- A firm that stays below zero cash for four weeks fails. Each quarter, failed
  firms are replaced and the weakest copy a leader's genes.

The combined score is the mean cash gain over world.rules, on the same 48
fixed search seeds. A winner is confirmed only if it beats world.rules on at
least 60 of 96 unseen seeds. The starting block is world.rules written out.

Only math may be imported. Files, print, and names starting with an underscore
are rejected.
"""


def decide(v):
    # EVOLVE-BLOCK-START
    people, late = v["senior"] + v["junior"], v["backlog"] / max(1, v["capacity"])
    d = {"hire_senior": 0, "hire_junior": 0, "price": 1.2, "memo": ""}
    short = v["junior"] < v["genes"]["junior"] * people
    if late > 3 and v["cash"] > 60:
        d["hire_junior" if short else "hire_senior"] = 2
    elif late < 1 + 5 * v["genes"]["bench"] and people > 6:
        d["hire_senior" if short or v["junior"] < 2 else "hire_junior"] = -2
    return d
    # EVOLVE-BLOCK-END
