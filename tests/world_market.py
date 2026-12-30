"""Contract checks for the supplied market; run with python3 tests/world_market.py."""

import ast
from collections import deque
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ROOT / "evolve" / "targets"
WORLD_PATH = TARGETS / "world.py"
POLICY_PATH = TARGETS / "world_policy.py"
WORLD_SHA256 = "0da433c7cf39e19c0e952e87fabecaa319de0c6fb0b05941c86bf5e945b9a9ed"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(TARGETS))
from evolve.spec import BLOCK_END, BLOCK_START, _region_spans
import world
import world_policy


class WorldMarketTests(unittest.TestCase):
    def test_01_world_bytes_are_pinned(self):
        self.assertEqual(hashlib.sha256(WORLD_PATH.read_bytes()).hexdigest(), WORLD_SHA256)

    def test_02_run_is_deterministic_and_replayable(self):
        seed = 3
        expected = json.dumps(world.run(seed), sort_keys=True)
        self.assertEqual(json.dumps(world.run(seed), sort_keys=True), expected)
        log = deque()

        def record(v):
            decision = world.rules(v)
            log.append((v["week"], v["firm"], decision.copy()))
            return decision

        recorded = world.run(seed, decide=record)
        self.assertGreater(len(log), 180)  # up to 208, fewer when a firm fails or a centre leaves
        self.assertEqual(json.dumps(recorded, sort_keys=True), expected)

        def replay(v):
            self.assertTrue(log, "replay requested more decisions than were recorded")
            week, firm, decision = log.popleft()
            self.assertEqual((v["week"], v["firm"]), (week, firm))
            return decision

        replayed = world.run(seed, decide=replay)
        self.assertFalse(log, "replay left unused decisions in the log")
        self.assertEqual(json.dumps(replayed, sort_keys=True), expected)

    def test_03_all_live_firms_decide_before_any_apply(self):
        seen = {}
        with patch.object(world, "apply", wraps=world.apply) as apply:
            def decide(v):
                apply.assert_not_called()
                self.assertNotIn(v["firm"], seen)
                seen[v["firm"]] = v
                return {"hire_senior": 1, "hire_junior": 0, "price": 1.1, "memo": ""}

            result = world.run(3, weeks=4, firms=8, decide=decide)

        live = {f["id"]: f for f in result["firms"] if f["alive"]}
        self.assertGreater(len(live), 1)
        self.assertEqual(set(seen), set(live))
        self.assertEqual(apply.call_count, len(live))
        for ident, v in seen.items():
            with self.subTest(firm=ident):
                self.assertEqual(v["week"], 4)
                self.assertEqual(v["price"], 1.0)
                self.assertNotIn("seed", v)
                self.assertEqual({r["firm"]: r["price"] for r in v["rivals"]},
                                 dict.fromkeys(live.keys() - {ident}, 1.0))
                self.assertEqual(live[ident]["price"], 1.1)

    def test_04_history_rows_are_copies(self):
        genes = {"pricing": "fixed", "autonomy": 1, "review": 2, "junior": 0.25, "bench": 0.1,
                 "care": 1, "vision": 1, "control": 1, "pressure": 1}
        firm = world.new_firm(0, genes)
        world.apply(firm, {"hire_senior": 0, "hire_junior": 0, "price": 1.0, "memo": "hold"}, 3)
        original = firm["history"][0].copy()
        snapshot = world.view(firm, [firm], 7, "base", [])
        self.assertEqual(snapshot["history"], [original])
        snapshot["history"][0]["memo"] = "rewritten"
        self.assertEqual(firm["history"], [original])

    def test_05_region_wraps_only_decide_body(self):
        source = POLICY_PATH.read_text(encoding="utf-8")
        spans = _region_spans(source.splitlines())
        self.assertEqual(len(spans), 1)
        (start, end), = spans
        decisions = [node for node in ast.parse(source).body
                     if isinstance(node, ast.FunctionDef) and node.name == "decide"]
        self.assertEqual(len(decisions), 1)
        body = decisions[0].body
        self.assertEqual(start + 1, body[0].lineno - 1)
        self.assertEqual(end + 1, body[-1].end_lineno + 1)
        world_source = WORLD_PATH.read_text(encoding="utf-8")
        self.assertNotIn(BLOCK_START, world_source)
        self.assertNotIn(BLOCK_END, world_source)

    def test_06_seed_policy_matches_rules(self):
        views = []
        world.run(5, decide=lambda v: views.append(v) or world.rules(v))
        self.assertEqual({v["type"] for v in views}, {"services", "product", "centre"})
        for v in views:
            self.assertEqual(world_policy.decide(v), world.rules(v))

    def test_07_seed_policy_reproduces_full_runs(self):
        for seed in (1, 2, 3):
            self.assertEqual(json.dumps(world.run(seed, decide=world_policy.decide), sort_keys=True),
                             json.dumps(world.run(seed), sort_keys=True))

    def test_08_shipped_gate_blocks_policies_that_could_reach_the_scorer(self):
        spec = json.loads((ROOT / "evolve/specs/world.json").read_text(encoding="utf-8"))
        policy = (ROOT / spec["program"]).read_text(encoding="utf-8")

        def passes(extra, signature="decide(v)"):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / spec["program"]
                path.parent.mkdir(parents=True)
                path.write_text(policy.replace("decide(v)", signature) + extra, encoding="utf-8")
                return subprocess.run(
                    [sys.executable, *spec["gate"]["command"][1:]], cwd=directory, capture_output=True,
                ).returncode == 0

        for extra in ("", "\nimport math\nROOT = math.sqrt(2)\n", "\nZEROS = [0 for _ in range(3)]\n",
                      "\nNOTE = 'EVOLVE-BLOCK-START'\n"):
            self.assertTrue(passes(extra), extra)
        for extra in ("import os", "import world", "import math, os", "from random import _os", "from . import x",
                      "().__class__", "__import__('os')", "open('/out/score.json')", "getattr(1, 'real')",
                      "# EVOLVE-BLOCK-START\n# EVOLVE-BLOCK-END"):
            self.assertFalse(passes(f"\n{extra}\n"), extra)
        for signature in ("decide()", "decide(v, w)", "decide(v, *, x=1)", "decide(v, *rest)", "decide(v, **kw)"):
            self.assertFalse(passes("", signature), signature)

    def test_09_decisions_never_change_the_shocks(self):
        def hold(v):
            return {"hire_senior": 0, "hire_junior": 0, "price": 1.0}

        for seed in range(1, 6):
            self.assertEqual(world.run(seed)["events"], world.run(seed, decide=hold)["events"])

    def test_10_severance_follows_the_statutory_bands_and_cap(self):
        # 2.5 months a year to year 5, 2 to year 14, 1.5 to 19, 1 to 24, .5 to 34, never above 48 months.
        for years, months in ((1, 2.5), (3, 7.5), (5, 12.5), (10, 22.5), (14, 30.5), (19, 38), (24, 43), (34, 48), (40, 48)):
            self.assertAlmostEqual(world.severance_months(years), months)
        firm, now = self.firm(), world.sky(0, 104, 8)[60]
        month = world.wage(firm, "senior", now) * 52 / 12
        cap = world.SEVERANCE_CAP / now["fx"]
        self.assertEqual(world.leaving_cost(firm, "senior", 60 - 25, 60, now), 0)              # on probation
        self.assertAlmostEqual(world.leaving_cost(firm, "senior", 60 - 52, 60, now), min(2.5 * month, cap))
        self.assertAlmostEqual(world.leaving_cost(firm, "senior", 60 - 312, 60, now), cap + 3 * month)
        self.assertAlmostEqual(world.leaving_cost(firm, "senior", 60 - 312, 60, now, severance=False), 3 * month)
        firm["staff"] = {"senior": [[-300, 14]], "junior": []}
        self.assertEqual(world.leaving_cost(firm, "senior", -300, 60, now), 0)                 # under 15 people

    def test_11_defects_follow_the_real_team_not_the_wanted_mix(self):
        firm = self.firm()
        before = world.defect_rate(firm)
        firm["staff"]["junior"], firm["staff"]["senior"] = [[-100, 180]], [[-100, 20]]
        self.assertGreater(world.defect_rate(firm), before)

    def test_12_bonus_multiplier_stays_inside_its_range(self):
        rates = [float(note.split()[-1]) for seed in range(1, 11) for f in world.run(seed)["firms"]
                 for _, note in f["own_news"] if note.startswith("bonus")]
        self.assertGreaterEqual(min(rates), world.BONUS_RANGE[0])
        self.assertLessEqual(max(rates), world.BONUS_RANGE[1])
        self.assertGreater(max(rates) - min(rates), .2)

    def test_12b_bonus_is_paid_in_september_and_owed_until_then(self):
        weeks = {week for f in world.run(2)["firms"] for week, note in f["own_news"] if note.startswith("bonus")}
        dates = {(world.START + world.datetime.timedelta(weeks=week - 1)).isoformat()[:7] for week in weeks}
        self.assertEqual(dates, {"2027-09", "2028-09"})
        for ident in range(8):
            firm = self.firm(ident)
            self.assertGreater(world.bonus_due(firm), 0)          # the last quarter of 2026 is already owed
            self.assertAlmostEqual(world.made(firm), 0)           # and nobody opens with a profit or a loss

    def test_12c_about_eighteen_percent_resign_in_a_year(self):
        left = people = 0
        real = world.lose_people

        def count(f, *rest):
            nonlocal left, people
            people += world.heads(f)
            gone = real(f, *rest)
            left += gone
            return gone

        def with_raises(v):                                       # keeping up with the market, as most firms do
            return {k: x for k, x in world.own_habits(v).items() if k != "pay"}

        with patch.object(world, "lose_people", count):
            for seed in range(1, 21):
                world.run(seed, decide=with_raises)
        # 19.6% since the Gulf correction. The world stays as it is so scores compare with the culture-market runs.
        self.assertAlmostEqual(1 - (1 - left / people) ** 52, .18, delta=.02)

    def test_12d_a_skipped_raise_adds_a_few_points_and_less_when_jobs_are_scarce(self):
        def added(jobs):
            behind = 1 + (.9 ** -world.PAY_PULL - 1) * jobs        # low pay itself, then the morale it costs
            return 100 * world.ATTRITION * (behind * math.exp(-world.QUIT_PULL * 45 * math.log(.9)) - 1)

        self.assertTrue(2 < added(1.0) < 5)
        self.assertLess(added(.6), added(1.0))

    def test_12e_jobs_elsewhere_shrink_as_ai_gets_cheaper(self):
        weeks = [week for seed in range(1, 41) for week in world.sky(seed, 104, 8)]
        few = [w["jobs"] for w in weeks if w["models"] <= 1]
        many = [w["jobs"] for w in weeks if w["models"] >= 5]
        self.assertLess(sum(many) / len(many), sum(few) / len(few) - .08)

    def test_13_no_culture_changes_in_the_last_quarter(self):
        with patch.object(world, "evolve", wraps=world.evolve) as evolve:
            world.run(4)
        self.assertEqual(evolve.call_count, 7)

    def test_14_replacement_money_is_not_value(self):
        failed = self.firm(4)
        failed.update(alive=False, cash=-50.0, owed=[], week=20)
        fresh = world.new_firm(4, failed["genes"], parent=5, week=20, past=world.made(failed))
        self.assertGreater(fresh["cash"], 0)
        self.assertAlmostEqual(world.made(fresh), world.made(failed))

    def test_15_firing_everyone_or_buying_the_market_never_pays(self):
        base = [world.score(world.run(seed)) for seed in range(1, 6)]
        for bad in ({"hire_senior": -99, "hire_junior": -99, "price": 1.0}, {"hire_senior": 99, "hire_junior": 0, "price": 1.0},
                    {"hire_senior": 0, "hire_junior": 0, "price": .5}):
            for seed, want in enumerate(base, 1):
                self.assertLess(world.score(world.run(seed, decide=lambda v: dict(bad))), want)

    def test_16_the_source_file_agrees_with_the_world(self):
        try:
            import yaml
        except ImportError:
            # A skip here is what let the Gulf mismatch through: a green suite that never read the provenance file.
            self.fail("PyYAML is required for the source-agreement check; install it rather than letting this pass unread")
        notes = yaml.safe_load((TARGETS / "sri_lanka_2026.yaml").read_text(encoding="utf-8"))
        pay, end, money = notes["payroll"], notes["termination"], notes["economics"]
        self.assertAlmostEqual(pay["epf_employer"]["value"] + pay["etf_employer"]["value"], world.EPF_ETF)
        self.assertEqual((pay["bonus"]["target_share_of_annual_pay"], tuple(pay["bonus"]["company_multiplier"])),
                         (world.BONUS, world.BONUS_RANGE))
        self.assertEqual(pay["bonus"]["paid_month"], world.BONUS_MONTH)
        self.assertEqual(notes["attrition"]["yearly_outcome"]["value"], world.ATTRITION)
        self.assertEqual(notes["attrition"]["rate_at_morale_60"]["value"], world.QUIT_BASE)
        self.assertEqual([notes["culture"][k][n] for k, n in (("quitting", "per_point"), ("output_per_point", "value"), ("defects_per_point", "value"))],
                         [world.QUIT_PULL, world.OUTPUT_PULL, world.DEFECT_PULL])
        self.assertEqual(tuple(notes["capacity"]["month_attrition"]["value"]), world.MONTH_LEAVERS)
        self.assertEqual(tuple(notes["capacity"]["month_capacity"]["value"]), world.MONTH_CAPACITY)
        self.assertEqual([(row[1], row[2]) for row in end["months_per_year_by_service"]["value"]], list(world.SEVERANCE))
        self.assertEqual(end["cap_lkr"]["value"], world.SEVERANCE_CAP * 1000)
        self.assertEqual(end["applies_from_headcount"]["value"], world.LAW_HEADS)
        self.assertEqual(notes["home"]["usd_lkr"]["value"], world.FX)
        self.assertEqual(notes["hiring"]["lag_weeks"], world.HIRE_LAG)
        self.assertEqual([v / 1000 for v in money["ai"]["tool_usd_per_head_week"]["value"]], list(world.TOOLS))
        for role, (typical, output) in world.ROLES.items():
            self.assertEqual((notes["roles"][role]["pay"][1], notes["roles"][role]["output"]), (typical * 1000, output))
        self.assertEqual({name: row["per_quarter"] for name, row in notes["random_events"].items()},
                         {name: row[0] for name, row in world.SHOCKS.items()})
        for name, row in notes["random_events"].items():
            self.assertEqual(tuple(row["weeks"]), tuple(world.SHOCKS[name][2:4]),
                             msg=f"random_events[{name!r}] weeks disagree with world.SHOCKS")
        self.assertEqual([row["headcount"] for row in notes["firms"]], [row[2] for row in world.PROFILES])
        regions = notes["client_markets"]["regions"]
        self.assertEqual(sorted(regions), sorted(world.REGIONS), "the provenance file and REGIONS name different markets")
        for name, row in regions.items():
            for slot, year in enumerate((2026, 2027, 2028)):
                want = row["gdp"].get(year)
                if isinstance(want, dict):        # a slot may carry its own type, confidence and source
                    want = want.get("value")
                self.assertIsNotNone(want, f"REGIONS[{name!r}] {year} has no value in sri_lanka_2026.yaml; "
                                           "a missing slot must be filled, not left to skip the comparison")
                self.assertAlmostEqual(world.REGIONS[name][slot], want, places=3,
                                       msg=f"REGIONS[{name!r}] {year} disagrees with sri_lanka_2026.yaml ({want})")
        self.assertEqual([{k: row[k] for k in row_genes} for row, row_genes in ((r, p[5]) for r, p in zip(notes["firms"], world.PROFILES))],
                         [p[5] for p in world.PROFILES])

    def test_17_scores_stay_on_the_scale_and_start_ordinary(self):
        for seed in range(1, 6):
            for f in world.run(seed)["firms"]:
                for _, morale, managers in f["people_log"]:
                    self.assertTrue(5 <= morale <= 95 and 5 <= managers <= 95)
        self.assertEqual((self.firm()["morale"], self.firm()["managers"]), (60, 60))

    def test_18_poor_balance_and_poor_managers_hurt_teams_most(self):
        lows = self.after(26, late=6, overtime=.12), self.after(26, control=3, vision=0)
        others = self.after(26, shock=8), self.after(26, pay=.93)            # an 8% layoff at the start, a skipped raise
        self.assertLess(max(m for m, _ in lows), min(m for m, _ in others))

    def test_19_cuts_reports_and_a_flat_team_wear_managers_down(self):
        plain = self.after(12)[1]
        self.assertLess(self.after(12, shock=15)[1], plain - 5)
        self.assertLess(self.after(12, control=3)[1], plain - 5)
        self.assertLess(self.after(12, team=30)[1], plain - 2)

    def test_20_most_of_a_layoff_has_worn_off_after_six_months(self):
        plain = [self.after(w)[0] for w in range(1, 53)]
        hit = [self.after(w, shock=15)[0] for w in range(1, 53)]
        gap = [a - b for a, b in zip(plain, hit)]
        self.assertGreater(max(gap), 5)
        self.assertLess(gap[25], .4 * max(gap))
        self.assertLess(gap[51], .15 * max(gap))

    def test_21_no_management_trick_beats_the_baseline(self):
        seeds = range(1, 13)
        base = [world.score(world.run(s)) for s in seeds]
        for trick in ({"overtime": .10}, {"overtime": .25}, {"people_time": .10}, {"people_time": 0}, {"control": 3}, {"share_plan": 0}):
            got = [world.score(world.run(s, decide=lambda v: {**world.rules(v), **trick})) for s in seeds]
            self.assertLess(sum(got), sum(base), trick)

    def test_22_leaders_see_the_survey(self):
        views = []
        world.run(3, decide=lambda v: views.append(v) or world.rules(v))
        self.assertEqual(set(views[-1]["people"]), {"team_morale", "manager_satisfaction", "past_surveys", "morale_reasons",
                                                    "manager_reasons", "people_time", "control", "overtime", "clear_direction"})
        self.assertEqual(len(views[-1]["people"]["past_surveys"]), world.SURVEY)

    def after(self, weeks, late=0, overtime=0, control=1, vision=2, shock=0, pay=1.0, team=None):
        """Morale and manager satisfaction of one steady firm after some weeks of one thing going wrong."""
        f = self.firm(2)
        f["genes"].update(vision=vision)
        f.update(control=control, overtime=overtime, clarity=vision, shock=float(shock), backlog=late * 100.0, cap=100.0)
        for week in range(weeks):
            now = {**world.sky(3, 104, 8)[0], "live": []}
            f.update(week=week, gone=world.heads(f) * world.ATTRITION / 52)
            f["pay"] = pay * now["wages"]
            if team is not None:
                f["morale"] = team
            world.feel(f, now, set())
        return f["morale"], f["managers"]

    @staticmethod
    def firm(ident=5):
        return world.new_firm(ident, dict(world.PROFILES[ident][5]))


if __name__ == "__main__":
    unittest.main()
