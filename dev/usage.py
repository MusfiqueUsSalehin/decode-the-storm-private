"""How each drone class spends its time, and what it delivers. py dev/usage.py SPLIT [k=v]"""
import sys, json, math
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
sys.path.insert(0, __file__.rsplit("usage.py", 1)[0])
import evalbot as E
def one(a):
    path, cfg = a
    import run
    from skyfleet.engine import SimulationEngine
    cls, _, mod, _ = run._load_controller_class(E.ROOT / "bot.py"); mod.CFG.update(cfg)
    sc = json.loads(Path(path).read_text(encoding="utf-8-sig")); m = SimulationEngine(sc, record_replay=False)
    e = SimulationEngine(sc, record_replay=False, fleet_draft=cls(m.get_init_config()).select_fleet(m.get_init_config()))
    c = cls(e.get_init_config()); r = Counter()
    for _ in range(e.max_ticks):
        ac = c.decide(e.get_observation()); e.step(ac)
        for q in ac:
            if q["type"] == "IDLE": r[q["drone_id"][-1], "why", ("early " if e.tick < 205 else "late ") + q["debug_label"].split()[0]] += 1
        for d in e.drones:
            k = d["drone_class"][0]; r[k, "n"] += 1; s = d["status"]
            if s == "MOVING": s = "fly_loaded" if d["cargo"] else "fly_empty"
            r[k, s] += 1
    cl = {d["id"]: d["drone_class"][0] for d in e.drones}
    for ev in e.events:
        if ev["type"] == "DELIVERY":
            w = e._order_map[ev["order_id"]]["weight"]; r[cl[ev["drone_id"]], "ord<=4" if w <= 4 else "ord<=7.5" if w <= 7.5 else "ord>7.5"] += 1
    for k in cl.values(): r[k, "drones"] += 1
    return r
if __name__ == "__main__":
    cfg = {k: float(v) for k, v in (x.split("=") for x in sys.argv[2:])}
    fs = [(str(p), cfg) for s in sys.argv[1].split("+") for p in E.files(s)]
    with ProcessPoolExecutor(6) as ex: R = sum(ex.map(one, fs), Counter())
    for k in "SRH":
        n = R[k, "n"] or 1; dn = R[k, "drones"] or 1
        print(k, " ".join(f"{s}={R[k,s]/n:.0%}" for s in ("fly_loaded", "fly_empty", "DELIVERING", "LOADING", "CHARGING", "WAITING_PAD", "NO_POWER", "DOCKED", "HOVER")), "| per drone:", " ".join(f"{s}={R[k,s]/dn:.1f}" for s in ("ord<=4", "ord<=7.5", "ord>7.5")))
        print("    idle reasons:", " ".join(f"{a[2]}={v/n:.1%}" for a, v in sorted(R.items(), key=lambda q: -q[1]) if len(a) == 3 and a[0] == k))
