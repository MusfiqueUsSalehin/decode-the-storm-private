"""Small deterministic regression tests. Run with python dev/test_regression.py."""
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bot import Drone, SkyFleetController, World
from skyfleet.engine import SimulationEngine
from skyfleet.security import validate_bot_source
from skyfleet.validator import validate_fleet_draft
from gen_maps import make


class ControllerTests(unittest.TestCase):
    def setUp(self):
        sc = make("tight", 19)
        sc.update(orders=[], hidden_orders=[], recon_zones=[], storms=[], no_fly_zones=[],
                  hub_blackouts=[], wind_schedule=[dict(tick=0, vx=0, vy=0)])
        engine = SimulationEngine(sc, record_replay=False)
        self.config = engine.get_init_config()
        self.bot = SkyFleetController(self.config)
        obs = engine.get_observation()
        self.bot.decide(obs)
        self.assertEqual(self.bot.errors, 0)
        self.bot.hubs = {"West": (100., 300.), "East": (700., 300.)}
        self.bot.hub_ids = list(self.bot.hubs)
        self.bot.W = World({"surge": {}}, obs)
        self.drone = Drone()
        d = self.drone
        d.x, d.y, d.s, d.base, d.b, d.pay = 300., 300., 32., 1.1, 90., 0.
        d.id, d.cargo, d.hub = "R", [], None

    def test_files_match_and_are_legal(self):
        src = (ROOT / "bot.py").read_text(encoding="utf-8-sig")
        self.assertEqual(src, (ROOT / "TEAM_CODE.py").read_text(encoding="utf-8-sig"))
        ok, issues = validate_bot_source(src)
        self.assertTrue(ok, issues)

    def test_budget_boundaries_and_new_hub_names(self):
        cfg = self.config
        for i, h in enumerate(cfg["hubs"]):
            h["id"] = "Depot_" + str(i*17)
        for budget in (80, 110, 150, 205, 500, 799, 800, 900, 939, 940, 1039, 1040, 1100, 2500):
            for limit in (1, 4, 14):
                cfg.update(fleet_budget=budget, max_fleet_size=limit)
                proposal = self.bot.select_fleet(cfg)
                _, errs = validate_fleet_draft(proposal, budget, limit, {h["id"] for h in cfg["hubs"]})
                self.assertFalse(errs, (budget, limit, errs))

    def test_hover_never_overrides_a_pickup(self):
        b, d = self.bot, self.drone
        b.t = 220
        required = b.chain(d, d.x, d.y, 0, [], "East", 0, terminal=False)
        optional = b.chain(d, d.x, d.y, 0, [], "East", 0, terminal=True)
        self.assertIsNotNone(required[3][0])
        self.assertEqual(optional[3], (None, None))
        self.assertLess(optional[0], required[0])

    def test_dropped_plan_still_services_cargo(self):
        b, d = self.bot, self.drone
        d.cargo = ["parcel"]
        b.orders = {"parcel": dict(id="parcel", x=319.5, y=300., deadline_tick=44, v=1.)}
        b.plans[d.id] = []
        self.assertEqual(b.act(d, {})["order_id"], "parcel")

    def test_leave_warning_before_delivering(self):
        b, d = self.bot, self.drone
        b.W.nfz = [(280., 300., 40., 1, 50)]
        a = b.escape_warning(d, dict(type="DELIVER", drone_id=d.id, order_id="parcel"))
        self.assertEqual(a["type"], "MOVE")
        self.assertGreater(math.hypot(a["x"]-280, a["y"]-300), 40)

    def test_service_alignment_keeps_current_drop_reachable(self):
        b, d = self.bot, self.drone
        b.orders = {"a": dict(x=330., y=300.), "b": dict(x=330., y=420.)}
        b.plans[d.id] = [("D","a"), ("D","b")]
        a = dict(type="MOVE", x=311., y=300., drone_id=d.id)
        b.align_arrival(d,a)
        nx,ny,_,_ = b.advance(d.x,d.y,a["x"]-d.x,a["y"]-d.y,d.s,0.,0.)
        self.assertLess(math.hypot(nx-330., ny-300.), 20.)
        self.assertLess(math.hypot(nx-330., ny-420.), math.hypot(19.,120.))


if __name__ == "__main__":
    unittest.main()
