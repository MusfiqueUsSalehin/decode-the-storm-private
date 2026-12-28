"""Hostile maps: nothing here should crash the bot, break a rule, or fall back to safe mode."""
import sys, json, copy
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
sys.path.insert(0, __file__.rsplit("stress.py", 1)[0])
import evalbot as E, gen_maps as G
D = Path(__file__).with_name("stress_maps"); D.mkdir(exist_ok=True)
def build():
    b = lambda a="pads", s=900: G.make(a, s); M = {}
    m = b(); h = m["hubs"][0]; m["hubs"] = [h]
    for o in m["orders"] + m["hidden_orders"]: o["hub_id"] = o["origin_hub_id"] = h["id"]
    m["hub_blackouts"] = []; m["default_fleet"] = [{"drone_class": "SCOUT", "home_hub": h["id"]}]; M["one_hub"] = m
    m = b(); m["fleet_budget"] = 80; M["one_scout_budget"] = m
    m = b(); m["fleet_budget"] = 2500; M["huge_budget"] = m
    m = b("gale"); m["wind_schedule"] = [{"tick": t, "vx": v, "vy": -v} for t, v in ((0, 24), (60, -24), (120, 24), (180, -24))]; M["hurricane"] = m
    m = b("blackout"); m["hub_blackouts"] = [{"id": f"B{i}", "hub_id": q["id"], "warn_tick": 45, "start_tick": 60, "end_tick": 150} for i, q in enumerate(m["hubs"])]; M["all_hubs_dark"] = m
    m = b("gale"); m["no_fly_zones"] = [{"id": f"N{i}", "x": q["x"], "y": q["y"], "radius": 90, "warn_tick": 35 + 20 * i, "start_tick": 50 + 20 * i, "end_tick": 120 + 20 * i} for i, q in enumerate(m["hubs"])]; M["nfz_on_hubs"] = m
    m = b("gale"); m["storms"] = [{"id": f"S{i}", "x": 200 + 150 * i, "y": 500, "vx": 3, "vy": -3, "radius": 110, "surges": [{"warn_tick": 50, "start_tick": 60, "end_tick": 160, "surge_radius": 170}]} for i in range(5)]; M["five_storms"] = m
    m = b(); m["orders"] = []; m["hidden_orders"] = []; m["recon_zones"] = []; M["no_orders"] = m
    m = b("heavy")
    for o in m["orders"]: o["weight"] = 15.5
    M["all_heavy"] = m
    m = b()
    for i, o in enumerate(m["orders"]): o["x"], o["y"] = ((0, 0), (1000, 1000), (0, 1000), (1000, 0))[i % 4]
    M["corner_drops"] = m
    m = b("recon"); m["orders"] = m["orders"] + [{**copy.deepcopy(o), "id": o["id"] + "b"} for o in m["orders"]]; M["double_orders"] = m
    for k, m in M.items(): m["id"] = k; (D / f"{k}.json").write_text(json.dumps(m))
if __name__ == "__main__":
    build(); bad = 0
    bot = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else E.ROOT / "bot.py"
    with ProcessPoolExecutor(4) as ex:
        for n, sc, i in ex.map(E.one, [(str(bot), str(p), {}) for p in sorted(D.glob("*.json"))]):
            if "error" in i: print(n, "FAILED", i["error"]); bad += 1; continue
            s = i["s"]; print(f"{n:<18}{sc:7.1f} {s['delivered_orders']:>3}/{s['total_orders']} crash{s['crashed_drones']} nfz{s['nfz_violations']} inv{s['invalid_actions']} swallowed{i['err']} {i['errmsg'][:90]} fleet {i['fleet']} cpu{i['cpu']:.1f}s worst{i['worst']*1000:.0f}ms")
    print("hard failures:", bad)
