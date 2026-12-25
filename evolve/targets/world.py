"""Rules of the simulated market of software services firms. Standard library only.

Code owns money, staff, capacity and limits. A `decide(view)` function makes each firm's four-weekly
leadership decision; `rules` below is the baseline that a model-backed `decide` has to beat.
A run is fully determined by (seed, pace, weeks, firms) plus the decisions, so replaying saved
decisions rebuilds the exact state. Every constant is an invented assumption, not market data.
Money is in thousands; one senior delivers one unit of work a week.
"""
import math
import random

PRICING = ("time", "fixed", "outcome")
PACE = {"slow": 0.10, "base": 0.25, "fast": 0.50}  # AI productivity gain added per year
SENIOR_COST, JUNIOR_COST = 1.9, 0.8                # weekly
MEETING_WEEKS, QUARTER_WEEKS, MEMORY = 4, 13, 6


def new_genes(r):
    return {"pricing": r.choice(PRICING), "autonomy": r.randint(0, 3), "review": r.randint(0, 3),
            "junior": round(r.uniform(0, .6), 2), "bench": round(r.uniform(0, .2), 2)}


def mutate(genes, r):
    g, key = dict(genes), r.choice(sorted(genes))
    if key == "pricing":
        g[key] = r.choice(PRICING)
    elif key in ("autonomy", "review"):
        g[key] = min(3, max(0, g[key] + r.choice((-1, 1))))
    else:
        top, step = (.6, .2) if key == "junior" else (.2, .08)
        g[key] = round(min(top, max(0, g[key] + r.uniform(-step, step))), 2)
    return g


def new_firm(ident, genes, parent=None):
    junior = round(20 * genes["junior"])
    return {"id": ident, "parent": parent, "genes": genes, "cash": 150.0, "senior": 20 - junior, "junior": junior,
            "reputation": 1.0, "backlog": 30.0, "rework": 0.0, "price": 1.0, "alive": True,
            "weeks_in_debt": 0, "quarter_cash": 150.0, "history": []}


def ai_gain(week, pace):
    return .15 + PACE[pace] * week / 52


def capacity(f, week, pace):
    g = f["genes"]
    return ((f["senior"] + .55 * f["junior"]) * (1 + ai_gain(week, pace) * g["autonomy"] / 1.5)
            * (1 - .05 * g["review"]))


def defect_rate(f):
    g = f["genes"]
    return (.05 + .06 * g["autonomy"] + .08 * g["junior"]) * math.exp(-.45 * g["review"])


def tick(firms, week, pace, r):
    """Advance every living firm by one week. Returns the week's shock, or None."""
    event = r.choice(("insource", "outage", "poach")) if r.random() < .08 else None
    live, gain = [f for f in firms if f["alive"]], ai_gain(week, pace)
    demand = (45 * len(firms) * (1 + .1 * math.sin(week / 8)) * (1 + .5 * gain)
              * (.75 if event == "insource" else 1))
    expected = 1 / (1 + gain - .15)  # clients expect part of the AI saving
    pull = [math.exp(3 * (f["reputation"] - 1) - 2.5 * (f["price"] / expected - 1)
                     - .04 * f["backlog"] / max(1, capacity(f, week, pace))) for f in live]
    # Clients can also walk away (stay in-house or do nothing), so firms cannot all raise prices for free.
    total = sum(pull) + 2 * len(firms)
    for f, share in zip(live, pull):
        g, defects = f["genes"], defect_rate(f)
        f["backlog"] += demand * share / total
        cap = capacity(f, week, pace) * (1 - .25 * g["autonomy"] / 3 if event == "outage" else 1)
        fix = min(f["rework"], .5 * cap)
        done = min(f["backlog"], cap - fix)
        f["backlog"] -= done
        f["rework"] += done * defects - fix
        terms = {"time": 1 / (1 + .45 * gain * g["autonomy"] / 1.5), "fixed": .9, "outcome": 1.04 - 2 * defects}
        people = f["senior"] + f["junior"]
        f["cash"] += (done * 2.5 * f["price"] * terms[g["pricing"]]
                      - f["senior"] * SENIOR_COST - f["junior"] * JUNIOR_COST - .12 * g["autonomy"] * people - 4)
        late = f["backlog"] / max(1, cap)
        f["reputation"] = min(1.5, max(.3, f["reputation"] + .01 * (1 - f["reputation"])
                                       + .06 * (.10 - defects) - .006 * max(0, late - 4)))
        if r.random() < .004 * people * (4 if event == "poach" else 1):
            who = "senior" if r.random() < .7 or not f["junior"] else "junior"
            f[who] = max(1 if who == "senior" else 0, f[who] - 1)
        f["weeks_in_debt"] = f["weeks_in_debt"] + 1 if f["cash"] < 0 else 0
        f["alive"] = f["weeks_in_debt"] < 4
    return event


def view(f, firms, week, pace, events):
    """What one leadership team may see: its own books, rivals' public facts and recent news."""
    return {"week": week + 1, "firm": f["id"], "genes": dict(f["genes"]), "cash": round(f["cash"], 1),
            "senior": f["senior"], "junior": f["junior"], "price": round(f["price"], 3),
            "reputation": round(f["reputation"], 3), "backlog": round(f["backlog"], 1),
            "rework": round(f["rework"], 1), "capacity": round(capacity(f, week, pace), 1),
            "history": [dict(h) for h in f["history"][-MEMORY:]], "events": events[-MEETING_WEEKS:],
            "rivals": [{"firm": o["id"], "price": round(o["price"], 3), "reputation": round(o["reputation"], 3)}
                       for o in firms if o["alive"] and o is not f]}


def rules(v):
    """Baseline manager: hire when late, shrink when idle, hold the best fixed price found at base pace."""
    people, late = v["senior"] + v["junior"], v["backlog"] / max(1, v["capacity"])
    d = {"hire_senior": 0, "hire_junior": 0, "price": 1.2, "memo": ""}
    short = v["junior"] < v["genes"]["junior"] * people
    if late > 3 and v["cash"] > 60:
        d["hire_junior" if short else "hire_senior"] = 2
    elif late < 1 + 5 * v["genes"]["bench"] and people > 6:
        d["hire_senior" if short or v["junior"] < 2 else "hire_junior"] = -2
    return d


def apply(f, d, week):
    """Apply a decision inside hard limits, whatever was asked for."""
    for who, key in (("senior", "hire_senior"), ("junior", "hire_junior")):
        before = f[who]
        f[who] = max(1 if who == "senior" else 0, before + max(-3, min(3, int(d[key]))))
        change = f[who] - before
        f["cash"] -= 6 * change if change > 0 else -4 * change
    f["price"] = min(1.5, max(.5, min(f["price"] * 1.1, max(f["price"] * .9, float(d["price"])))))
    f["history"].append({"week": week + 1, "cash": round(f["cash"], 1), "price": round(f["price"], 3),
                         "hire_senior": d["hire_senior"], "hire_junior": d["hire_junior"],
                         "memo": str(d.get("memo", ""))[:400]})


def evolve(firms, r):
    """Quarterly selection on cash earned: failed firms are replaced, the weakest quarter copy a leader."""
    # Sort key is minus the cash earned, so rank[0] is the best earner and the end of the list the worst.
    rank = sorted((f for f in firms if f["alive"]), key=lambda f: f["quarter_cash"] - f["cash"])
    if rank:
        for f in rank[-max(1, len(firms) // 4):] if len(rank) > 2 else []:
            leader = rank[r.randrange(2)]
            f["genes"], f["parent"] = mutate(leader["genes"], r), leader["id"]
        for i, f in enumerate(firms):
            if not f["alive"]:
                firms[i] = new_firm(f["id"], mutate(rank[0]["genes"], r), rank[0]["id"])
    for f in firms:
        f["quarter_cash"] = f["cash"]


def run(seed, pace="base", weeks=104, firms=8, decide=rules):
    r = random.Random(seed)
    market, events, failures = [new_firm(i, new_genes(r)) for i in range(firms)], [], 0
    for week in range(weeks):
        before = sum(f["alive"] for f in market)
        events.append(tick(market, week, pace, r))
        failures += before - sum(f["alive"] for f in market)
        if (week + 1) % MEETING_WEEKS == 0:
            live = [f for f in market if f["alive"]]
            for f, d in [(f, decide(view(f, market, week, pace, events))) for f in live]:
                apply(f, d, week)
        if (week + 1) % QUARTER_WEEKS == 0:
            evolve(market, r)
    return {"firms": market, "failures": failures, "events": events}
