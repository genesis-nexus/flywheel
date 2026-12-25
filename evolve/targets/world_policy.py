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

The combined score is the number of the 48 fixed search seeds on which the
candidate's cash beats world.rules. A winner is confirmed only if it beats
world.rules on at least 60 of 96 unseen seeds.
"""

import world


def decide(v):
    # EVOLVE-BLOCK-START
    return world.rules(v)
    # EVOLVE-BLOCK-END
