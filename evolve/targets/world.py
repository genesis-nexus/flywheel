"""Sri Lanka 2026: the rules of a simulated Colombo software market. Standard library only.

Eight fictional firms run from 4 January 2027 for 104 weeks: four services firms, two product firms and two
capability centres owned by foreign parents. Code owns money, staff, law, clients and limits. A `decide(view)`
function makes each firm's four-weekly leadership decision; `rules` below is the baseline to beat.

A run is fully determined by (seed, pace, weeks, firms) plus the decisions. Everything outside a firm's control
(shocks, exchange rates, client markets, luck) comes from `sky` and `luck`, which depend on the seed and never on
the decisions, so two policies on one seed always face the same world.

Money is in thousands of US dollars. One unit of work is what one senior delivers in a week before AI.
Tags: [law] statute, [fact] sourced, [forecast] sourced forecast, [guess] our assumption, to confirm or sweep.
Sources are in sri_lanka_2026.yaml. No firm here stands for a real company, and nothing here is legal advice.
"""
import datetime
import functools
import math
import random

START = datetime.date(2027, 1, 4)
MEETING_WEEKS, QUARTER_WEEKS, YEAR_WEEKS, MEMORY = 4, 13, 52, 6
PRICING = ("time", "fixed", "outcome")
BANDS = ("senior", "junior")

# --- People and pay. Typical gross LKR thousands a month [fact, Glassdoor Colombo; leads smoothed], output [guess].
ROLES = {"associate_se": (105, .50), "software_eng": (175, .75), "qe_engineer": (105, .70),
         "senior_se": (260, 1.0), "tech_lead": (400, 1.2), "architect": (661, 1.4), "qe_lead": (272, 1.0)}
MIX = {"junior": {"associate_se": .3, "software_eng": .5, "qe_engineer": .2},               # [guess]
       "senior": {"senior_se": .6, "tech_lead": .2, "architect": .05, "qe_lead": .15}}
PAY = {b: sum(ROLES[k][0] * w for k, w in m.items()) for b, m in MIX.items()}
_OUT = {b: sum(ROLES[k][1] * w for k, w in m.items()) for b, m in MIX.items()}
OUTPUT = {b: _OUT[b] / _OUT["senior"] for b in BANDS}
EPF_ETF = .12 + .03                       # employer share of pay [law]
BONUS = .10                               # target bonus, share of annual pay [practitioner]
BONUS_RANGE = (.65, 1.15)                 # company multiplier on that bonus, bad year to good year [practitioner]
BONUS_MONTH = 9                           # paid at the end of September, for October to September [practitioner]
WAGE_GROWTH = {2027: .08, 2028: .06}      # market pay growth, follows inflation easing from 8.3% to 5% [guess]
TENURE = ((.25, .12), (.75, .13), (1.5, .20), (2.5, .17), (3.5, .13), (4.5, .08), (6, .10), (9, .07))  # [guess]
ATTRITION = .18                           # a year, averaged over firms that give normal raises [practitioner]
QUIT_BASE = .150                          # the yearly rate at morale 60, tuned so that average comes out at ATTRITION
PAY_PULL = 1.0                            # with the morale it costs, pay 10% behind adds about 3 points [practitioner]
AI_CLOSES_JOBS = .96                      # each cheaper AI model leaves this share of the openings elsewhere [guess]
HIRE_LAG = {"senior": 10, "junior": 5}    # weeks from decision to first day [guess]
RAMP_WEEKS = 12                           # new joiners work at half speed this long [guess]
HIRE_COST = 1.5                           # months of pay per hire [guess]

# --- Law on leaving.
LAW_HEADS, PROBATION_WEEKS = 15, 26       # termination and gratuity acts start at 15 staff, and at 180 days [law]
SEVERANCE = ((5, 2.5), (14, 2.0), (19, 1.5), (24, 1.0), (34, .5))   # months of pay per year, up to year n [law]
SEVERANCE_MONTHS, SEVERANCE_CAP = 48, 2500                          # months, LKR thousands [law]
GRATUITY_YEARS, GRATUITY_MONTHS = 5, .5   # half a month a year once five years are served, also on resignation [law]
NOTICE = {"senior": 8, "junior": 4}       # weeks [guess]
APPROVAL_WEEKS = (8, 26)                  # Labour Commissioner's route [guess]

# --- Economics.
FX, FX_DRIFT = 333.0, .03                 # rupees per dollar [fact, 22 Dec 2026], yearly slide [guess]
OVERHEAD = .16                            # a head a week: offices, support staff, sales [guess]
OVERHEAD_FIXED = .6                       # share of overhead that stays when people leave [guess]
MARGIN, LOAD = .15, .90                   # a typical firm's opening margin and workload [guess]
TAX = .15                                 # on yearly profit from service exports [law, confirm the rate that applies]
TOOLS = (0, .005, .015, .040)             # AI tools a head a week, paid in dollars [guess]
VENDOR = 1.30                             # an outside vendor against a capability centre, per unit of work [guess]
TERMS_WEEKS = 6                           # clients pay about 45 days after the work [guess]

# --- AI and quality [guess].
PACE = {"slow": .06, "base": .12, "fast": .25}   # productivity gain added per year at full autonomy
AI_NOW, AI_USE = .15, (0, .4, .75, 1.0)
REVIEW_COST = (0, .04, .11, .21)          # share of capacity
AI_APPEAL = .8                            # how much buyers favour firms that visibly use AI
SHARED = .6                               # share of the AI gain that clients expect back in price

MONTH_CAPACITY = (.95, .97, .93, .80, .92, .96, 1.0, .97, .97, .93, .97, .85)      # holidays, leave [guess]
MONTH_LEAVERS = (1.05, 1.05, 1.05, 1.05, 1.05, 1.05, .95, .85, .9, 1.35, 1.3, 1.0)  # wait for the bonus, then go [guess]
AVERAGE_MONTH = sum(MONTH_CAPACITY) / 12

# --- Client markets: GDP growth 2026, 2027, 2028 [forecast, OECD Dec 2026 except the Gulf, which is the IMF regional
# outlook], how often policy changes and how likely a sudden change is blocked, both 0 to 1 [guess], yearly
# currency swing against the dollar [guess].
REGIONS = {"us": (.025, .024, .022, .8, .6, 0), "uk": (.016, .012, .013, .4, .8, .08),
           "nordics": (.027, .023, .021, .2, .9, .10), "netherlands": (.018, .012, .013, .3, .9, .08),
           "australia": (.020, .013, .019, .3, .9, .10),
           "gulf": (-.048, .091, .010, .6, .2, 0)}   # IMF regional outlook Oct 2026, GCC: -4.8% in 2026 and +9.1% in
           # 2027 [forecast]; no source gives 2028, so that slot stays a guess
SERVICES_GROWTH, GDP_PULL = .021, 2.0     # [forecast, ISG], [guess]
RIVAL_SITES = "India, the Philippines or the Middle East"

# --- Culture, morale and managers. Morale and manager satisfaction run from 0 to 100, and 60 is an ordinary month.
# What hurts most [practitioner]: for teams, poor work-life balance and managers who have no vision and micromanage; for
# managers, ranking people for cuts and pay freezes, constant reports and a low-energy team. Points are [guess].
# Four habits, 0 to 3: care (time managers give people), vision (how clear the direction is), control (how closely work is
# checked and reported) and pressure (how hard people are pushed when work is late).
NEUTRAL = 60.0
QUIT_PULL = .023                          # 30 points of morale halves quitting [fact, Gallup: a link, not proof of cause]
OUTPUT_PULL, DEFECT_PULL = .0024, .0064   # 30 points: 7% output, 17% defects, half of Gallup's link [guess]
FALL, RISE = .30, .15                     # share of the gap closed in a week: trust goes faster than it returns [guess]
PAY_FADE = .5 ** (1 / 52)                 # people get used to new pay, nearly all of it within four years [fact]
SHOCK_FADE = .5 ** (1 / 4)                # most of a layoff has worn off after about six months [practitioner]
BONUS_FADE, TIRED = .5 ** (1 / 10), .5 ** (1 / 6)   # tiredness from long hours halves in six weeks [guess]
PEOPLE_TIME, CARE_LIFT = .025, 26.0       # usual share of the week spent on people, and the most it can add [guess]
CHECKING = (1.06, 1.0, .97, .95)          # defects by level of control: some checking helps, more helps little [guess]
REPORTS = .015                            # share of capacity each step of control above 1 costs [guess]
USUAL = {"morale": 7.0, "managers": 7.0}  # small irritations every firm has, already inside a score of 60 [tuned]
SURVEY = 3                                # past surveys a leadership team can see

# Eight fictional firms [guess]: type, client regions or parent, opening staff, pay against market, dollar-linked pay.
PROFILES = (
    ("centre", {"us": 1}, 250, 1.10, False, dict(pricing="fixed", autonomy=2, review=2, junior=.35, bench=.05,
          care=2, vision=2, control=2, pressure=1)),
    ("centre", {"uk": 1}, 300, 1.10, False, dict(pricing="fixed", autonomy=1, review=3, junior=.30, bench=.05,
          care=2, vision=1, control=2, pressure=1)),
    ("product", {"netherlands": .7, "nordics": .3}, 400, 1.00, False,
     dict(pricing="outcome", autonomy=2, review=2, junior=.40, bench=.05,
          care=1, vision=2, control=1, pressure=1)),
    ("product", {"us": .6, "uk": .2, "australia": .2}, 80, 1.10, False,
     dict(pricing="outcome", autonomy=2, review=1, junior=.30, bench=.05,
          care=1, vision=3, control=1, pressure=2)),
    ("services", {"nordics": .8, "netherlands": .2}, 200, .90, False,
     dict(pricing="time", autonomy=1, review=2, junior=.45, bench=.10,
          care=1, vision=1, control=2, pressure=2)),
    ("services", {"us": .8, "uk": .2}, 400, .70, False,
     dict(pricing="time", autonomy=1, review=1, junior=.60, bench=.15,
          care=0, vision=1, control=3, pressure=3)),
    ("services", {"australia": .5, "uk": .3, "gulf": .2}, 60, 1.50, True,
     dict(pricing="time", autonomy=2, review=2, junior=.20, bench=.05,
          care=1, vision=2, control=1, pressure=2)),
    ("services", {"us": .5, "australia": .3, "gulf": .2}, 40, 1.30, True,
     dict(pricing="outcome", autonomy=2, review=1, junior=.30, bench=.03,
          care=2, vision=2, control=0, pressure=2)),
)
CLIENTS = (.35, .20, .15, .12, .10, .08)  # opening contracts, as shares of a services firm's work [guess]

# Shocks: chance a quarter, who is hit, how long in weeks. Sizes are in `sky`. All chances are [guess].
SHOCKS = {
    "cheaper_ai_model": (.50, "all", 26, 52), "ai_vendor_outage": (.15, "all", 1, 2),
    "us_outsourcing_tax": (.01, "us", 104, 104), "us_visa_squeeze": (.08, "us", 26, 52),
    "client_market_downturn": (.04, "region", 26, 52), "gulf_conflict_flareup": (.12, "gulf", 8, 26),
    "largest_client_lost": (.12, "services", 1, 1), "client_builds_own_centre": (.10, "services", 26, 52),
    "owner_sold": (.04, "owned", 26, 52), "peer_layoff_wave": (.15, "all", 26, 26),
    "energy_shock": (.10, "all", 26, 39), "rupee_step": (.10, "all", 1, 1), "flood": (.0375, "all", 1, 2),
}
DATED = {11: "imf_programme_ends", 19: "bank_centre_exit_batch", 32: "bank_centre_exit_batch",
         50: "bank_centre_exit_batch", 84: "us_election_season"}     # week numbers [fact, except the last]
STEP_DOWN = {"healthy": .08, "cost_pressure": .10, "restructuring": .05}   # a parent gets worse, a quarter [guess]
STEP_UP = {"cost_pressure": .20, "restructuring": .60}
PARENT_BONUS = {"healthy": 1.05, "cost_pressure": .85, "restructuring": .65, "leaving": .65}
EXIT_WEEKS = (9, 31, 44, 61)              # four rounds after the news, as one bank's centre is doing now [fact]


def luck(seed, *key):
    return random.Random(":".join(map(str, (seed, *key))))


def ai_gain(week, pace, models=0):
    return AI_NOW + PACE[pace] * week / YEAR_WEEKS + .03 * models


def clamp(x, low, high):
    return max(low, min(high, x))


@functools.lru_cache(maxsize=512)
def sky(seed, weeks, firms):
    """Everything outside the firms' control, week by week. Never depends on a decision."""
    r, out, live = luck(seed, "sky"), [], []
    types = [PROFILES[i % len(PROFILES)][0] for i in range(firms)]
    slots = {"services": [i for i, t in enumerate(types) if t == "services"],
             "owned": [i for i, t in enumerate(types) if t != "services"]}
    fx, wages, models, tax_season = FX, 1.0, 0, 0
    money, mood = dict.fromkeys(REGIONS, 1.0), {k: ["calm", 0] for k in REGIONS}
    for week in range(weeks):
        day = START + datetime.timedelta(weeks=week)
        month, year, news = day.month - 1, min(day.year, 2028), []
        # Every shock uses the same number of draws whether or not it lands, which keeps the stream steady.
        for name, (chance, who, low, high) in SHOCKS.items():
            hit, long, pick = r.random(), r.randint(low, high), r.random()
            if name == "flood":
                chance *= 2.5 if month in (9, 10, 11) else .5
            if name == "rupee_step" and week + 1 >= 11:
                chance *= 1.5
            if hit < chance / QUARTER_WEEKS and not (name.startswith("us_out") and any(e[0] == name for e in live)):
                where = who
                if who == "region":
                    where = sorted(REGIONS)[int(pick * len(REGIONS))]
                elif who in slots:
                    if not slots[who]:
                        continue
                    where = slots[who][int(pick * len(slots[who]))]
                live.append((name, where, week + long))
                news.append((name, where))
                models += name == "cheaper_ai_model"
                fx *= 1.07 if name == "rupee_step" else 1
        live = [e for e in live if e[2] > week]
        if week + 1 in DATED:
            news.append((DATED[week + 1], "all"))
        on = {}
        for name, where, _ in live:
            on.setdefault(name, []).append(where)
        fx *= (1 + FX_DRIFT) ** (1 / YEAR_WEEKS)
        wages *= (1 + WAGE_GROWTH[year] + (.04 if "energy_shock" in on else 0)) ** (1 / YEAR_WEEKS)
        demand, delay = {}, {}
        for name, (g26, g27, g28, moves, checks, swing) in REGIONS.items():
            state, turn, change = mood[name], r.random(), r.random()
            money[name] *= math.exp(swing / math.sqrt(YEAR_WEEKS) * r.gauss(0, 1))
            if state[1] > 0:
                state[1] -= 1
            elif state[0] == "calm" and turn < .03 * moves:
                state[:] = ["tense", 8 + int(18 * change)]
            elif state[0] == "tense" and turn < .35:
                state[:] = ["shock", int((13 + 26 * change) * (.4 if r.random() < checks else 1))]
                news.append(("policy_shock", name))
            elif state[0] != "calm":
                state[:] = ["calm", 0]
            level = {"calm": 1.0, "tense": .9, "shock": .7}[state[0]]
            if name == "us" and week + 1 >= 84:
                level = min(level, .9)
            growth = g27 if year == 2027 else g28
            level *= (1 + SERVICES_GROWTH) ** (week / YEAR_WEEKS) * math.exp(GDP_PULL * (growth - g26))
            wait = 0
            if name == "us":
                level *= (.6 if "us_outsourcing_tax" in on else 1) * (1.1 if "us_visa_squeeze" in on else 1)
            if name in on.get("client_market_downturn", ()):
                level, wait = level * .75, 3
            if name == "gulf" and "gulf_conflict_flareup" in on:
                level, wait = level * .7, 4
            demand[name], delay[name] = level, wait
        after_exit = any(0 <= week + 1 - w < 8 for w, n in DATED.items() if n == "bank_centre_exit_batch")
        # Jobs elsewhere: fewer after each AI release and in layoff waves, more when client markets are strong.
        jobs = clamp(sum(demand.values()) / len(demand) * AI_CLOSES_JOBS ** models
                     * (.7 if "peer_layoff_wave" in on else 1) * (.9 if after_exit else 1), .3, 1.3)
        out.append({
            "date": day.isoformat(), "month": month, "fx": fx, "wages": wages, "models": models,
            "capacity": MONTH_CAPACITY[month] * (.55 if "flood" in on else 1), "outage": "ai_vendor_outage" in on,
            "leavers": MONTH_LEAVERS[month] * jobs, "jobs": jobs,
            "supply": jobs < .75, "cheap": .93 if "cheaper_ai_model" in on else 1.0,
            "demand": demand, "delay": delay, "money": dict(money),
            "slots": [(n, w) for n, ws in on.items() for w in ws if isinstance(w, int)], "news": news,
            "live": [(n, w) for n, ws in on.items() for w in ws]})
    return out


def new_genes(r, ident=0):
    """The profile's culture with one or two things shifted, so no two seeds open alike."""
    genes = dict(PROFILES[ident % len(PROFILES)][5])
    for _ in range(r.randint(1, 2)):
        genes = mutate(genes, r)
    return genes


def mutate(genes, r):
    g, key = dict(genes), r.choice(sorted(genes))
    if key == "pricing":
        g[key] = r.choice(PRICING)
    elif key in ("autonomy", "review", "care", "vision", "control", "pressure"):
        g[key] = min(3, max(0, g[key] + r.choice((-1, 1))))
    else:
        top, step = (.6, .15) if key == "junior" else (.2, .06)
        g[key] = round(min(top, max(0, g[key] + r.uniform(-step, step))), 2)
    return g


def people_time(f):
    """Share of the week managers give to one-to-ones, coaching and thanks: the leader's choice, or the habit."""
    return .010 + .015 * f["genes"]["care"] if f["people_time"] is None else f["people_time"]


def control(f):
    return f["genes"]["control"] if f["control"] is None else f["control"]


def overtime(f):
    """Extra hours: the leader's choice, or the habit of pushing people once work is late."""
    if f["overtime"] is not None:
        return f["overtime"]
    return .04 * f["genes"]["pressure"] * clamp((f["backlog"] / f["cap"] - .5) / 2, 0, 1)


def feel(f, now, shocks):
    """Move team morale and manager satisfaction by one week, and keep the reasons, in points."""
    stand, late, extra = standing(f, now), clamp(f["backlog"] / f["cap"] - 1, 0, 6), overtime(f)
    f["used_to"] = f["used_to"] * PAY_FADE + stand * (1 - PAY_FADE)
    f["tired"] = f["tired"] * TIRED + extra * (1 - TIRED)
    f["shock"], f["bonus_mood"] = f["shock"] * SHOCK_FADE, f["bonus_mood"] * BONUS_FADE
    f["quits"] = (f["quits"] + [f["gone"] / max(1, heads(f))])[-QUARTER_WEEKS:]
    leaving = sum(f["quits"]) / len(f["quits"]) * YEAR_WEEKS - ATTRITION
    change, closely = clamp(45 * math.log(stand / f["used_to"]), -12, 12), max(0, control(f) - 1)
    news = (-3 * any(n == "peer_layoff_wave" for n, _ in now["live"]) - 6 * ("owner_sold" in shocks)
            - {"cost_pressure": 3, "restructuring": 8, "leaving": 20}.get(f["health"], 0))
    boss = {"cutting people": -1.5 * f["shock"], "frozen pay": 1.2 * min(0, change), "raises": .4 * max(0, change),
            "reports": -6 * closely - 1.2 * late, "low-energy team": .35 * (f["morale"] - NEUTRAL),
            "long hours": -10 * extra - 25 * f["tired"], "people leaving": clamp(-25 * leaving, -6, 2),
            "direction": 3 * (f["clarity"] - 1.5), "bonus": f["bonus_mood"], "news": news}
    team = {"late work": -2.8 * late, "long hours": -35 * extra - 65 * f["tired"],
            "their managers": .35 * (f["managers"] - NEUTRAL), "direction": 5 * (f["clarity"] - 1.5),
            "micromanaging": -4.5 * closely, "layoffs": -.8 * f["shock"], "pay": change + 10 * (min(stand, 1.1) - 1),
            "time for people": CARE_LIFT * (math.exp(-PEOPLE_TIME / .03) - math.exp(-people_time(f) / .03)),
            "bonus": f["bonus_mood"], "people leaving": clamp(-30 * leaving, -6, 2), "news": news}
    for name, reasons in (("managers", boss), ("morale", team)):
        gap = NEUTRAL + USUAL[name] + sum(reasons.values()) - f[name]
        f[name] = clamp(f[name] + (FALL if gap < 0 else RISE) * gap, 5, 95)
    f["why"] = {"morale": team, "managers": boss}
    f["people_log"].append([f["week"] + 1, round(f["morale"], 1), round(f["managers"], 1)])


def heads(f, band=None):
    return sum(n for b in BANDS if band in (None, b) for _, n in f["staff"][b])


def wage(f, band, now):
    """One person's weekly pay in thousands of dollars, before statutory add-ons."""
    link = now["fx"] / FX if f["dollar_linked"] else 1
    return PAY[band] * f["pay"] * link * 12 / YEAR_WEEKS / now["fx"]


def standing(f, now):
    """Pay against the market for the same job: 1.0 is the market rate."""
    return f["pay"] * (now["fx"] / FX if f["dollar_linked"] else 1) / now["wages"]


def severance_months(years):
    total, start = 0.0, 0
    for end, months in SEVERANCE:
        total, start = total + months * clamp(math.floor(years) - start, 0, end - start), end
    return min(SEVERANCE_MONTHS, total)


def leaving_cost(f, band, joined, week, now, severance=True):
    """What one leaver is owed, in thousands of dollars: severance if let go, gratuity if five years are served."""
    years = (week - joined) / YEAR_WEEKS
    if heads(f) < LAW_HEADS:
        return 0.0
    month = wage(f, band, now) * YEAR_WEEKS / 12
    owed = 0.0
    if severance and week - joined >= PROBATION_WEEKS:
        # Someone past probation but under a year is counted as one year, the cautious reading.
        owed = min(severance_months(max(1, years)) * month, SEVERANCE_CAP / now["fx"])
    if years >= GRATUITY_YEARS:
        owed += GRATUITY_MONTHS * math.floor(years) * month
    return owed


def gratuity_due(f, now):
    return sum(n * leaving_cost(f, b, joined, f["week"], now, severance=False)
               for b in BANDS for joined, n in f["staff"][b])


def power(f, week):
    """Working strength in units a week, before AI, review and the calendar. New joiners start at half speed."""
    return sum(OUTPUT[b] * n * (.5 if week - joined < RAMP_WEEKS else 1) for b in BANDS for joined, n in f["staff"][b])


def capacity(f, week, pace, now=None):
    g, now = f["genes"], now or sky(f["seed"], f["horizon"], f["firms"])[min(week, f["horizon"] - 1)]
    use = AI_USE[g["autonomy"]]
    review = REVIEW_COST[g["review"]] * (1 + .15 * g["autonomy"])       # AI output needs more checking
    return (power(f, week) * (1 + ai_gain(week, pace, now["models"]) * use) * (1 - review)
            * now["capacity"] * (1 - .25 * use if now["outage"] else 1)
            # Long hours add work at first, then tired people give it back.
            * (1 + OUTPUT_PULL * (f["morale"] - NEUTRAL)) * (1 + .8 * overtime(f) - 1.1 * f["tired"])
            * (1 + PEOPLE_TIME - people_time(f) - .005 * (f["shared"] > 4) - REPORTS * max(0, control(f) - 1)))


def defect_rate(f):
    """Uses the juniors actually on the team, not the share the culture says it wants."""
    g, people = f["genes"], max(1, heads(f))
    share = heads(f, "junior") / people
    new = sum(n for b in BANDS for joined, n in f["staff"][b] if f["week"] - joined < PROBATION_WEEKS) / people
    care = math.exp(-.45 * g["review"] - DEFECT_PULL * (f["morale"] - NEUTRAL)) * CHECKING[round(control(f))]
    return (.040 + .02 * g["autonomy"] + .08 * share + .05 * new) * care * (1 + 1.5 * f["tired"])


def expected_price(week, pace, now):
    """What clients think is fair: they want part of the AI saving back."""
    return now["cheap"] / (1 + SHARED * (ai_gain(week, pace, now["models"]) - AI_NOW))


def payroll(f, now):
    return sum(heads(f, b) * wage(f, b, now) for b in BANDS)


def running_cost(f, now):
    """Weekly cost without the bonus, which is paid once a year in September."""
    people = heads(f)
    return (payroll(f, now) * (1 + EPF_ETF) + people * TOOLS[f["genes"]["autonomy"]]
            + OVERHEAD * (OVERHEAD_FIXED * f["opening"] + (1 - OVERHEAD_FIXED) * people))


def new_firm(ident, genes, parent=None, seed=0, week=0, horizon=104, firms=8, past=0.0):
    kind, regions, size, pay, linked, _ = PROFILES[ident % len(PROFILES)]
    now = sky(seed, horizon, firms)[min(week, horizon - 1)]
    if parent is not None:
        size = max(20, size // 4)                                       # a replacement starts small
    junior = round(size * genes["junior"])
    f = {"id": ident, "type": kind, "regions": dict(regions), "parent": parent, "genes": dict(genes), "alive": True,
         "seed": seed, "horizon": horizon, "firms": firms, "week": week, "opening": size, "dollar_linked": linked,
         "pay": pay * (1 if linked else now["wages"]), "pay_goal": pay, "cut": 1.0, "price": 1.0, "reputation": 1.0,
         "staff": {"senior": [], "junior": []}, "joining": [], "leaving": [], "backlog": 0.0, "rework": 0.0,
         "contracts": [], "won": {}, "owed": [], "arr": 0.0, "health": "healthy", "exit_week": None,
         "weeks_in_debt": 0, "bonus_income": 0.0, "bonus_profit": 0.0, "bonus_health": 0.0,
         "bonus_pay": 0.0, "bonus_start": week, "tax_profit": 0.0, "surplus": 0.0, "past": past, "recent": [], "own_news": [],
         "changed": None, "history": [], "cap": 1.0, "people_time": None, "control": None, "overtime": None,
         "clarity": float(genes["vision"]), "shared": 0, "morale": NEUTRAL, "managers": NEUTRAL,
         "shock": 0.0, "bonus_mood": 0.0, "tired": 0.0,
         "quits": [ATTRITION / YEAR_WEEKS] * QUARTER_WEEKS, "gone": 0, "used_to": pay, "why": {"morale": {}, "managers": {}},
         "people_log": []}
    for band, total in (("senior", size - junior), ("junior", junior)):
        left = total
        for k, (years, share) in enumerate(TENURE):
            n = left if k == len(TENURE) - 1 else min(left, round(total * share))
            left -= n
            if n:
                f["staff"][band].append([week - round(years * YEAR_WEEKS) if parent is None else week - 1, n])
    f["senior"], f["junior"] = size - junior, junior
    # Opening price is solved, not typed in: a neutral culture at normal load earns the target margin.
    plain = dict(f, genes=dict(genes, autonomy=1, review=1))
    cost = running_cost(plain, now) + payroll(f, now) * BONUS
    work = (power(f, week + 99) * (1 + AI_NOW * AI_USE[1]) * (1 - REVIEW_COST[1] * 1.15) * AVERAGE_MONTH) * LOAD
    f["work"] = work                                                    # opening units a week
    if kind == "services":
        f["rate"] = cost / (work * .95 * (1 - MARGIN))
        spots = sorted(regions, key=regions.get, reverse=True)
        room, r = {k: v for k, v in regions.items()}, luck(seed, "clients", ident, week)
        for share in CLIENTS:
            region = max(spots, key=lambda k: room[k])
            room[region] -= share
            f["contracts"].append({"region": region, "work": work * share, "price": 1.0,
                                   "ends": week + r.randint(6, 78)})
        weekly = work * f["rate"] * .95
        f["owed"] = [[week + k, weekly] for k in range(TERMS_WEEKS)] if parent is None else []
    elif kind == "product":
        f["arr"] = cost * YEAR_WEEKS / (1 - .40 - MARGIN)               # 40% of revenue goes on selling and hosting
        f["rate"] = f["arr"] / YEAR_WEEKS / work
    else:
        f["rate"] = cost * 1.10 / work * VENDOR                         # what an outside vendor would charge
        f["budget"] = cost * 1.10 * 1.05
    f["year_scale"] = (work * f["rate"] * .95 if kind == "services" else f["arr"] / YEAR_WEEKS
                       if kind == "product" else cost * 1.10) * YEAR_WEEKS       # opening yearly income
    f["cash"] = round(cost * (8 if parent is None else 12), 1)
    if parent is None:                                                  # October to December 2026 is already owed
        f["bonus_pay"] = QUARTER_WEEKS * payroll(f, now)
        f["surplus"] = 1.10 * bonus_due(f)                              # and belongs to the time before the run
    f["quarter_cash"], f["opening_book"] = f["cash"], f["cash"] + sum(a for _, a in f["owed"]) - gratuity_due(f, now) - bonus_due(f)
    f["opening_arr"], f["list"], f["left"] = f["arr"], 1.0, 0
    f["quarter_value"], f["cap"] = 0.0, max(.1, capacity(f, week, "base", now))
    return f


def bonus_due(f):
    """Bonus earned so far and not yet paid, at a normal year's rate."""
    return f["bonus_pay"] * BONUS


def book(f):
    """Cash, plus what clients owe, minus the bonus and gratuity staff have already earned."""
    now = sky(f["seed"], f["horizon"], f["firms"])[min(f["week"], f["horizon"] - 1)]
    return f["cash"] + sum(a for _, a in f["owed"]) - gratuity_due(f, now) - bonus_due(f)


def made(f):
    """Value created since the start, in thousands of dollars. Opening and replacement money is never counted."""
    if f["type"] == "centre":
        return f["past"] + f["surplus"] - 1.10 * bonus_due(f)           # what the parent saved against a vendor
    growth = f["arr"] - f["opening_arr"]                                # a year of the revenue added, none if it failed
    return f["past"] + book(f) - f["opening_book"] + (growth if f["alive"] else min(0, growth))


def value(f):
    """`made` plus half a year of recent profit for a firm that is still open, so stripping it at the end never pays."""
    going = 0.0
    if f["alive"] and f["recent"] and f["type"] != "centre":
        going = 26 * sum(p for _, _, p in f["recent"]) / len(f["recent"])
    return made(f) + going


def score(result):
    """The number to compare policies on. 1,000 means no value was created; each 10 points is 1% of opening income.

    Every firm counts equally, whatever its size, so a 40-person boutique matters as much as a 400-person firm.
    """
    return 1000 + sum(1000 * value(f) / f["slot_scale"] for f in result["firms"]) / len(result["firms"])


def remove(f, band, count, week, now, severance, newest_first=True):
    """Take people off the team and return what they are owed."""
    owed, groups = 0.0, f["staff"][band]
    order = sorted(groups, key=lambda g: -g[0]) if newest_first else groups
    for g in order:
        n = min(g[1], count)
        if n:
            owed += n * leaving_cost(f, band, g[0], week, now, severance)
            g[1], count = g[1] - n, count - n
    f["staff"][band] = [g for g in groups if g[1]]
    return owed


def lose_people(f, week, now, extra):
    """Resignations. Returns how many left and pays any gratuity due."""
    r, gone = luck(f["seed"], "people", f["id"], week), 0
    # Low pay only moves people when there is somewhere to go.
    pull = clamp(1 + (standing(f, now) ** -PAY_PULL - 1) * now["jobs"], .4, 3) * now["leavers"] * extra
    for band in BANDS:
        mood = (f["morale"] + f["managers"]) / 2 if band == "senior" else f["morale"]   # managers are seniors
        weekly = 1 - (1 - min(.6, QUIT_BASE * pull * math.exp(-QUIT_PULL * (mood - NEUTRAL)))) ** (1 / YEAR_WEEKS)
        kept = []
        for joined, n in f["staff"][band]:
            left = sum(r.random() < weekly for _ in range(n))
            if left:
                f["cash"] -= left * leaving_cost(f, band, joined, week, now, severance=False)
                gone += left
            if n > left:
                kept.append([joined, n - left])
        f["staff"][band] = kept
    if not f["staff"]["senior"]:                                        # someone always stays to run it
        f["staff"]["senior"] = [[week, 1]]
    return gone


def cut_shock(f, share):
    """Layoffs hit harder where people are closely controlled, and when a plan had just been shared."""
    f["shock"] = min(25, f["shock"] + 140 * share * (.85 + .15 * control(f)) * (1.3 if f["shared"] > 0 else 1))


def let_go(f, band, count, week, now, offer=1.0, approval=False):
    """Reduce a team by the lawful routes. Returns how many are going."""
    fresh = sum(n for joined, n in f["staff"][band] if week - joined < PROBATION_WEEKS)
    small = heads(f) < LAW_HEADS
    quick = count if small else min(count, fresh)
    rest = count - quick
    if quick:                                                           # probation, or a firm under 15 people
        f["cash"] -= remove(f, band, quick, week, now, False) + quick * NOTICE["junior"] / 2 * wage(f, band, now)
    if rest and approval:                                               # sure, slow, and wages run until it lands
        f["leaving"].append([week + luck(f["seed"], "approval", f["id"], week).randint(*APPROVAL_WEEKS), band, rest])
    elif rest:                                                          # people choose, and a better offer moves more
        rest = min(rest, round(rest * clamp(.6 + .9 * (offer - 1), .1, .95)))
        dues = remove(f, band, rest, week, now, True)
        f["cash"] -= dues * offer + rest * NOTICE[band] * wage(f, band, now)
    if quick + rest:
        cut_shock(f, (quick + rest) / max(1, heads(f) + quick + rest))
    return quick + rest


def pay_bonus(f, week):
    """End of September: a tenth of the year's pay, scaled by how the firm did. A thin bonus sends people looking."""
    if f["type"] == "centre":
        multiple = f["bonus_health"] / max(1, week + 1 - f["bonus_start"])
    else:
        multiple = 1 + 1.5 * (f["bonus_profit"] / max(1, f["bonus_income"]) - MARGIN)
    multiple = clamp(multiple, *BONUS_RANGE)
    paid = bonus_due(f) * multiple
    if f["type"] == "centre":                                           # the parent pays it, plus the usual 10%
        f["surplus"] -= paid * 1.10
        f["cash"] += paid * .10
    else:
        f["cash"] -= paid
        f["tax_profit"] -= paid
    f["own_news"].append([week + 1, f"bonus multiplier {multiple:.2f}"])
    f.update(bonus_mood=25 * (multiple - 1), bonus_income=0.0, bonus_profit=0.0, bonus_health=0.0, bonus_pay=0.0,
             bonus_start=week + 1)


def pay_tax(f):
    if f["type"] != "centre":
        f["cash"] -= TAX * max(0, f["tax_profit"])
    f["tax_profit"] = 0.0


def sell(live, week, pace, now):
    """Every four weeks services firms compete for new work, region by region, against each other and everyone else."""
    fair, pulls = expected_price(week, pace, now), {}
    for f in live:
        if f["type"] == "services":
            pulls[f["id"]] = math.exp(3 * (f["reputation"] - 1) - 2.5 * (f["price"] / fair - 1)
                                      - .05 * f["backlog"] / max(1, f["cap"])
                                      + AI_APPEAL * AI_USE[f["genes"]["autonomy"]])
    for region in REGIONS:
        here = [f for f in live if f["type"] == "services" and region in f["regions"]]
        for f in here:
            rivals = sum(pulls[o["id"]] for o in here) / len(here)
            fresh = f["work"] * f["regions"][region] * .30 / QUARTER_WEEKS * now["demand"][region]
            f["won"][region] = f["won"].get(region, 0) + fresh * 2 * pulls[f["id"]] / (1 + rivals)
            if f["won"][region] > .03 * f["work"]:
                length = luck(f["seed"], "length", f["id"], week, region).randint(26, 78)
                f["contracts"].append({"region": region, "work": f["won"].pop(region), "price": f["price"],
                                       "ends": week + length})


def run_services(f, week, pace, now, shocks):
    fair, kept = expected_price(week, pace, now), []
    if "largest_client_lost" in shocks and f["contracts"]:
        f["contracts"].remove(max(f["contracts"], key=lambda c: c["work"]))
        f["own_news"].append([week + 1, "largest client left"])
    if any(n == "client_builds_own_centre" and w == f["id"] for n, w in now["news"]) and len(f["contracts"]) > 1:
        f["contracts"].remove(sorted(f["contracts"], key=lambda c: -c["work"])[1])
        f["own_news"].append([week + 1, "a client is building its own centre here"])
    for k, c in enumerate(f["contracts"]):
        if c["ends"] <= week:
            chance = .80 + .6 * (f["reputation"] - 1) - .8 * (f["price"] / fair - 1) - .02 * f["backlog"] / max(1, f["cap"])
            chance += .10 * AI_APPEAL * AI_USE[f["genes"]["autonomy"]]
            chance *= min(1, .5 + .5 * now["demand"][c["region"]])
            if luck(f["seed"], "renew", f["id"], week, k).random() >= clamp(chance, .05, .97):
                f["own_news"].append([week + 1, f"lost a {c['region']} client worth {c['work'] / f['work']:.0%}"])
                continue
            c.update(price=f["price"], ends=week + luck(f["seed"], "again", f["id"], week, k).randint(26, 78))
        kept.append(c)
    f["contracts"] = kept
    return sum(c["work"] for c in kept)


def run_parent(f, week, now):
    """A capability centre lives or dies on its parent's health, its country's politics and its own value for money."""
    moves, r = REGIONS[next(iter(f["regions"]))][3], luck(f["seed"], "parent", f["id"], week)
    if f["exit_week"] is None and (week + 1) % QUARTER_WEEKS == 0:
        u, up, cut = r.random(), r.random(), r.uniform(.10, .20)
        recent = f["recent"][-QUARTER_WEEKS:]
        worth = sum(d for _, d, _ in recent) * f["rate"] / max(1e-9, sum(-p for _, _, p in recent)) if recent else VENDOR
        risk = STEP_DOWN[f["health"]] * (1 + moves) * clamp(1 + 4 * (VENDOR - worth), .5, 3)
        if u < risk:
            f["health"] = {"healthy": "cost_pressure", "cost_pressure": "restructuring",
                           "restructuring": "leaving"}[f["health"]]
            f["own_news"].append([week + 1, f"parent: {f['health'].replace('_', ' ')}"])
            if f["health"] == "restructuring":
                f["order"] = cut
            if f["health"] == "leaving":
                f["exit_week"] = week
        elif up < STEP_UP.get(f["health"], 0):
            f["health"] = {"cost_pressure": "healthy", "restructuring": "cost_pressure"}[f["health"]]
            f["own_news"].append([week + 1, f"parent: {f['health'].replace('_', ' ')}"])
    share = f.pop("order", 0)
    if f["exit_week"] is not None and week - f["exit_week"] in EXIT_WEEKS:
        share = 1 / (len(EXIT_WEEKS) - EXIT_WEEKS.index(week - f["exit_week"]))
    bill = 0.0
    if share:                                                           # head office pays for its own cuts
        for band in BANDS:
            n = round(heads(f, band) * share)
            bill += remove(f, band, n, week, now, True) + n * NOTICE[band] * wage(f, band, now)
        f["cut"] *= 1 - share
        cut_shock(f, share)
    level = {"healthy": 1.0, "cost_pressure": .95, "restructuring": .95, "leaving": 1.0}[f["health"]]
    return f["work"] * (1 + SERVICES_GROWTH) ** (week / YEAR_WEEKS) * level * f["cut"], bill


def tick(firms, week, pace, r=None):
    """Advance every living firm by one week. Returns the week's public news as text, or None."""
    now = sky(firms[0]["seed"], firms[0]["horizon"], firms[0]["firms"])[week]
    live = [f for f in firms if f["alive"]]
    fair = expected_price(week, pace, now)
    if week % MEETING_WEEKS == 0:
        sell(live, week, pace, now)
    for f in live:
        g, f["week"] = f["genes"], week
        shocks = {n for n, w in now["slots"] if w == f["id"]}
        for item in [j for j in f["joining"] if j[0] <= week]:
            f["staff"][item[1]].append([week, item[2]])
        f["joining"] = [j for j in f["joining"] if j[0] > week]
        for item in [x for x in f["leaving"] if x[0] <= week]:
            f["cash"] -= remove(f, item[1], min(item[2], heads(f, item[1]) - (item[1] == "senior")), week, now, True)
        f["leaving"] = [x for x in f["leaving"] if x[0] > week]
        f["cap"] = cap = max(.1, capacity(f, week, pace, now))
        defects, bill = defect_rate(f), 0.0
        if f["type"] == "services":
            orders = run_services(f, week, pace, now, shocks)
        elif f["type"] == "centre":
            orders, bill = run_parent(f, week, now)
        else:
            orders = f["work"]                                          # the road map; spare time becomes features
        f["backlog"] += orders
        fix = min(f["rework"], .5 * cap)
        done = min(f["backlog"], cap - fix)
        extra = cap - fix - done if f["type"] == "product" else 0.0
        f["backlog"] -= done
        f["rework"] += (done + extra) * defects - fix
        if f["backlog"] > 10 * cap:                                     # work this late gets cancelled
            f["backlog"] = 10 * cap
        cost = running_cost(f, now)
        terms = {"time": 1 / (1 + .5 * ai_gain(week, pace, now["models"]) * AI_USE[g["autonomy"]]),
                 "fixed": .94, "outcome": 1.05 - 1.6 * defects}[g["pricing"]]
        if f["type"] == "services":
            income = 0.0
            for c in f["contracts"]:
                paid = done * c["work"] / max(1e-9, orders) * f["rate"] * c["price"] * terms * now["money"][c["region"]]
                income += paid
                f["owed"].append([week + TERMS_WEEKS + now["delay"][c["region"]], paid])
            f["cash"] += sum(a for due, a in f["owed"] if due <= week) - cost
            f["owed"] = [o for o in f["owed"] if o[0] > week]
        elif f["type"] == "product":
            market = sum(s * now["demand"][k] for k, s in f["regions"].items())
            sale = math.exp(2.5 * (f["reputation"] - 1) - 1.5 * (f["price"] / fair - 1))
            grow = .19 * market * sale * clamp((done + extra) / f["work"], .3, 1.6) ** .6
            churn = .12 * math.exp(-2 * (f["reputation"] - 1) + 1.2 * (f["price"] / fair - 1))
            old, f["list"] = f["list"], f["list"] + (f["price"] - f["list"]) / YEAR_WEEKS   # renewals move to today's price
            f["arr"] *= (1 + (grow * f["price"] / f["list"] - churn) / YEAR_WEEKS) * f["list"] / old
            income = f["arr"] / YEAR_WEEKS * (terms if g["pricing"] != "time" else .97)
            cost += .40 * f["arr"] / YEAR_WEEKS
            f["cash"] += income - cost
        else:
            income = min(cost, f["budget"] * f["cut"] * now["wages"] ** .6 / (now["fx"] / FX) ** .5) * 1.10 + bill * 1.0
            f["cash"] += income - cost - bill
            f["surplus"] += done * (1 - 1.5 * defects) * f["rate"] * fair - max(income, cost + bill)
            f["bonus_health"] += PARENT_BONUS[f["health"]]
        f["bonus_income"] += income
        f["bonus_profit"] += income - cost
        f["tax_profit"] += income - cost
        f["bonus_pay"] += payroll(f, now)
        f["recent"] = (f["recent"] + [[orders, done + extra, income - cost - payroll(f, now) * BONUS
                                       if f["type"] != "centre" else -income]])[-QUARTER_WEEKS:]
        late = f["backlog"] / cap
        f["reputation"] = clamp(f["reputation"] + .012 * (1 - f["reputation"]) + .08 * (.075 - defects)
                                - .006 * clamp(late - 2, 0, 4), .4, 1.4)
        extra_pull = 1.4 if "owner_sold" in shocks else 1.2 if "client_builds_own_centre" in shocks else 1
        extra_pull *= {"cost_pressure": 1.1, "restructuring": 1.4, "leaving": 1.8}.get(f["health"], 1)
        f["gone"] = lose_people(f, week, now, extra_pull)
        f["left"] += f["gone"]
        feel(f, now, shocks)
        f["shared"] = max(0, f["shared"] - 1)
        today, next_week = (START + datetime.timedelta(weeks=week + k) for k in (0, 1))
        if today.month == BONUS_MONTH != next_week.month:
            pay_bonus(f, week)
        if next_week.year > today.year:
            pay_tax(f)
        f["weeks_in_debt"] = f["weeks_in_debt"] + 1 if f["cash"] < 0 else 0
        f["senior"], f["junior"], f["week"] = heads(f, "senior"), heads(f, "junior"), week + 1
        if f["type"] == "centre":
            f["alive"] = f["exit_week"] is None or week - f["exit_week"] < EXIT_WEEKS[-1]
        else:
            f["alive"] = f["weeks_in_debt"] < 4
    public = [n if w == "all" else f"{n} ({w})" for n, w in now["news"] if not isinstance(w, int)]
    return "; ".join(public) or None


def limit(f):
    """The most people a leadership team can add or cut in one band at one meeting."""
    return max(3, round(.08 * heads(f)))


def view(f, firms, week, pace, events):
    """What one leadership team may see: its own books, rivals' public facts and recent news."""
    now = sky(f["seed"], f["horizon"], f["firms"])[week]
    cap, last = max(.1, capacity(f, week, pace, now)), f["recent"][-MEETING_WEEKS:]
    v = {"week": week + 1, "date": now["date"], "firm": f["id"], "type": f["type"], "regions": dict(f["regions"]),
         "genes": dict(f["genes"]), "cash": round(f["cash"], 1), "bonus_due": round(bonus_due(f), 1), "weekly_cost": round(running_cost(f, now), 1),
         "senior": f["senior"], "junior": f["junior"], "limit": limit(f),
         "joining": sum(j[2] for j in f["joining"]), "leaving": sum(x[2] for x in f["leaving"]),
         "left_since_last_meeting": f["left"], "pay": round(standing(f, now), 3), "job_market": round(now["jobs"], 2),
         "price": round(f["price"], 3), "fair_price": round(expected_price(week, pace, now), 3),
         "people": {"team_morale": round(f["morale"]), "manager_satisfaction": round(f["managers"]),
                    "past_surveys": [[w, round(m), round(b)]
                                     for w, m, b in f["people_log"][-1 - MEETING_WEEKS::-MEETING_WEEKS][:SURVEY]],
                    "morale_reasons": {k: round(x) for k, x in f["why"]["morale"].items() if abs(x) >= 1},
                    "manager_reasons": {k: round(x) for k, x in f["why"]["managers"].items() if abs(x) >= 1},
                    "people_time": round(people_time(f), 3), "control": control(f), "overtime": round(overtime(f), 3),
                    "clear_direction": round(f["clarity"], 1)},
         "reputation": round(f["reputation"], 3), "defects": round(defect_rate(f), 3),
         "backlog": round(f["backlog"], 1), "rework": round(f["rework"], 1), "capacity": round(cap, 1),
         "usual_capacity": round(cap / now["capacity"] * AVERAGE_MONTH, 1),
         "orders": round(sum(x[0] for x in last) / max(1, len(last)), 1),
         "done": round(sum(x[1] for x in last) / max(1, len(last)), 1),
         "exit_cost": {b: round(typical_exit(f, b, week, now), 2) for b in BANDS},
         "history": [dict(h) for h in f["history"][-MEMORY:]], "events": events[-MEETING_WEEKS:],
         "own_news": [n for w, n in f["own_news"] if w > week + 1 - MEETING_WEEKS],
         "culture_change": dict(f["changed"]) if f["changed"] and week + 1 - f["changed"]["week"] < QUARTER_WEEKS else None,
         "rivals": [{"firm": o["id"], "type": o["type"], "price": round(o["price"], 3),
                     "reputation": round(o["reputation"], 3)} for o in firms if o["alive"] and o is not f]}
    if f["type"] == "services":
        total = sum(c["work"] for c in f["contracts"]) or 1
        v.update(owed_by_clients=round(sum(a for _, a in f["owed"]), 1),
                 largest_client=round(max((c["work"] for c in f["contracts"]), default=0) / total, 2),
                 renewing_soon=round(sum(c["work"] for c in f["contracts"] if c["ends"] <= week + 13) / total, 2))
    elif f["type"] == "product":
        v["recurring_revenue"] = round(f["arr"], 1)
    else:
        v.update(parent=f["health"], approved_work=round(f["recent"][-1][0], 1) if f["recent"] else round(f["work"], 1))
    return v


def typical_exit(f, band, week, now):
    """Average cost of letting one person past probation go, in thousands of dollars."""
    settled = [(j, n) for j, n in f["staff"][band] if week - j >= PROBATION_WEEKS]
    people = sum(n for _, n in settled)
    return sum(n * leaving_cost(f, band, j, week, now) for j, n in settled) / people if people else 0.0


BRIEF = {
    "all": """You lead one software firm in Colombo from January 2027. Every four weeks you set hiring and price.
Money is in thousands of US dollars. Rupee pay, dollar income. Your aim is a firm that lasts and creates value.

- People past six months can only go with their agreement and a package, or with the Labour Commissioner's approval,
  which takes 8 to 26 weeks while you keep paying them. `exit_cost` shows the average package for one person.
- Anyone with five years' service is owed gratuity when they leave, even if they resign.
- A hire costs six weeks' pay, starts in about 10 weeks (senior) or 5 (junior), and is slow for the first 12 weeks.
- People resign more in October and November, once the bonus is paid, and when morale is low. Pay that slips 10% behind
  the market adds only a few points a year. `job_market` shows how many jobs there are elsewhere (1.0 is
  normal). AI cost cutting has been shrinking it, and people stay put when it is low.
- April and December deliver less. The yearly bonus is paid at the end of September and shrinks in a bad year. `bonus_due`
  is what you owe so far, so keep cash for it.
- `usual_capacity` is what your team delivers in an average week. `orders` is the work arriving each week.
- Clients expect prices to fall as AI improves. `fair_price` is what they think is reasonable now.
- `people` is your staff survey, 0 to 100, where 60 is an ordinary month, with the reasons in points. Low morale means more
  resignations, less output and more mistakes. It falls faster than it recovers, and most of a layoff takes about six
  months to wear off. Teams are hurt most by late work, long hours and managers who micromanage or give no direction.
  Managers are worn down most by choosing who to cut, explaining frozen pay, constant reports and a low-energy team.
- Your culture (how you charge, AI use 0-3, review 0-3, junior share, bench, and the habits care, vision, control and
  pressure, 0-3) can change once a quarter if you are the weakest of your kind. `culture_change` tells you when it did.""",
    "services": """You live on client contracts. Clients pay about six weeks after the work. A price change reaches new
and renewing contracts only. `renewing_soon` is the share of work up for renewal in 13 weeks, and `largest_client` is how
much depends on one name. Late or faulty work costs you renewals. Four weeks below zero cash and the firm fails.""",
    "product": """You live on subscriptions. Spare capacity becomes new features, which win sales. Faults and price rises
raise cancellations. A price change reaches existing customers slowly. Four weeks below zero cash and the firm fails.""",
    "centre": """You are owned by a foreign parent that pays your costs plus 10%, up to a budget, and decides how much work
you get. `price` does nothing for you. You are judged on what the parent saves against an outside vendor, and compared with
""" + RIVAL_SITES + """. If the parent comes under pressure it can order cuts or leave,
even when your work is good. Costing less for the same work lowers that risk.""",
}


def brief(kind):
    """What an AI leader is told. Kept beside the rules so the two can't drift apart."""
    return BRIEF["all"] + "\n\n" + BRIEF[kind]


def rules(v):
    """Baseline manager: size the team to the work, let resignations do the shrinking, price just above fair, skip raises,
    check work lightly, share the plan and keep hours normal.

    Skipped raises and the four people choices are here because each wins on nearly every seed. With them in the baseline,
    a search has to find something better. `own_habits` is the same manager leaving people matters to the firm's habits.
    """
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


def own_habits(v):
    return {k: x for k, x in rules(v).items() if k not in ("people_time", "control", "share_plan", "overtime")}


def apply(f, d, week):
    """Apply a decision inside the law and hard limits, whatever was asked for.

    Optional numbers: `pay`, the wanted pay against market (nominal pay never falls); `offer`, the voluntary exit
    package as a multiple of the legal formula (.8 to 1.5); `approval`, 1 to use the Labour Commissioner instead;
    `people_time` (0 to .10), `control` (0 to 3) and `overtime` (0 to .25), which stay until changed; `share_plan`, 1 to
    spend time this month explaining where the firm is going.
    """
    now, most = sky(f["seed"], f["horizon"], f["firms"])[week], limit(f)
    frozen = any(n == "owner_sold" and w == f["id"] for n, w in now["slots"]) or f["exit_week"] is not None
    for band in BANDS:
        n = max(-most, min(most, int(d["hire_" + band])))
        if n > 0 and not frozen:
            lag = max(2, round(HIRE_LAG[band] * (.7 if now["supply"] else 1)))
            f["joining"].append([week + lag, band, n])
            f["cash"] -= n * HIRE_COST * wage(f, band, now) * YEAR_WEEKS / 12
        elif n < 0:
            room = heads(f, band) - (1 if band == "senior" else 0)
            if room > 0:
                let_go(f, band, min(-n, room), week, now, clamp(float(d.get("offer", 1.0)), .8, 1.5), d.get("approval", 0) >= .5)
    for key, top in (("people_time", .10), ("control", 3), ("overtime", .25)):
        if d.get(key) is not None:
            f[key] = clamp(round(d[key]) if key == "control" else float(d[key]), 0, top)
    if d.get("share_plan", 0) >= .5:
        f["clarity"], f["shared"] = min(3, f["clarity"] + .3), 8
    else:                                                               # a direction nobody repeats fades to the habit
        f["clarity"] += .1 * (f["genes"]["vision"] - f["clarity"])
    f["pay_goal"] = clamp(float(d.get("pay", f["pay_goal"])), .5, 2.0)
    f["pay"] = clamp(f["pay"] * f["pay_goal"] / standing(f, now), f["pay"], f["pay"] * 1.05)
    f["price"] = min(1.5, max(.5, min(f["price"] * 1.1, max(f["price"] * .9, float(d["price"])))))
    f["senior"], f["junior"], f["left"] = heads(f, "senior"), heads(f, "junior"), 0
    f["history"].append({"week": week + 1, "cash": round(f["cash"], 1), "price": round(f["price"], 3),
                         "hire_senior": d["hire_senior"], "hire_junior": d["hire_junior"],
                         "memo": str(d.get("memo", ""))[:400]})


def evolve(firms, r=None, week=None):
    """Quarterly learning inside each firm type. The weakest copies one habit from the best; a failed firm is replaced.

    `week` is the week the market now stands at. A dead firm stops being ticked, so its own `week` is the week it died;
    using that to build its replacement would start the new firm's staff, contracts and bonus clock up to a quarter in
    the past, eating into the ramp and probation. Pass the current week, and fall back to the newest week on the market.
    """
    for kind in ("services", "product", "centre"):
        group = [f for f in firms if f["type"] == kind]
        rank = sorted((f for f in group if f["alive"]),
                      key=lambda f: (made(f) - f["quarter_value"]) / f["year_scale"], reverse=True)
        if len(rank) > 1:
            best, worst = rank[0], rank[-1]
            q = luck(best["seed"], "evolve", kind, best["week"])
            differ = [k for k in sorted(worst["genes"]) if worst["genes"][k] != best["genes"][k]]
            before, genes = worst["genes"], dict(worst["genes"])
            if differ and q.random() < .75:
                key = q.choice(differ)
                genes[key] = best["genes"][key]
            else:
                genes = mutate(genes, q)
            changed = [k for k in genes if genes[k] != before[k]]
            if changed:
                worst["genes"], worst["parent"] = genes, best["id"]
                worst["changed"] = {"week": worst["week"], "habit": changed[0], "was": before[changed[0]],
                                    "now": genes[changed[0]], "copied_firm": best["id"]}
        for i, f in enumerate(firms):
            if f["type"] == kind and not f["alive"] and kind != "centre":   # a centre that leaves does not come back
                source = rank[0] if rank else f
                at = week if week is not None else max((o["week"] for o in firms), default=0)
                fresh = new_firm(f["id"], mutate(source["genes"], luck(f["seed"], "reborn", f["id"], at)),
                                 source["id"], f["seed"], at, f["horizon"], f["firms"], made(f))
                fresh["slot_scale"] = f["slot_scale"]
                fresh["quarter_value"] = made(fresh)
                firms[i] = fresh
    for f in firms:
        f["quarter_cash"], f["quarter_value"] = f["cash"], made(f)


def run(seed, pace="base", weeks=104, firms=8, decide=rules):
    r = random.Random(seed)
    market, events, failures = [], [], 0
    for i in range(firms):
        f = new_firm(i, new_genes(luck(seed, "genes", i), i), seed=seed, horizon=weeks, firms=firms)
        f["slot_scale"] = f["year_scale"]
        market.append(f)
    for week in range(weeks):
        before = sum(f["alive"] for f in market)
        events.append(tick(market, week, pace, r))
        failures += before - sum(f["alive"] for f in market)
        if (week + 1) % MEETING_WEEKS == 0:
            live = [f for f in market if f["alive"]]
            for f, d in [(f, decide(view(f, market, week, pace, events))) for f in live]:
                apply(f, d, week)
        if (week + 1) % QUARTER_WEEKS == 0 and week + 1 < weeks:        # never change a culture that won't be played
            evolve(market, r, week + 1)
    return {"firms": market, "failures": failures, "events": events}
