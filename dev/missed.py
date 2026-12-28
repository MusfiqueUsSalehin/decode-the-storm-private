"""Share of total map value lost, by priority and weight band."""
import sys, json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
sys.path.insert(0, __file__.rsplit("missed.py", 1)[0])
import evalbot as E
W = {"STANDARD": 1, "URGENT": 2, "CRITICAL": 4}
def one(a):
    path, cfg = a
    import run
    from skyfleet.engine import SimulationEngine
    cls, _, mod, _ = run._load_controller_class(E.ROOT / "bot.py"); mod.CFG.update(cfg)
    sc = json.loads(Path(path).read_text(encoding="utf-8-sig")); m = SimulationEngine(sc, record_replay=False)
    e = SimulationEngine(sc, record_replay=False, fleet_draft=cls(m.get_init_config()).select_fleet(m.get_init_config()))
    c = cls(e.get_init_config()); idle = busy = chg = 0
    for _ in range(e.max_ticks):
        act = c.decide(e.get_observation()); e.step(act)
        for d in e.drones:
            idle += d["status"] == "DOCKED"; chg += d["status"] in ("CHARGING", "WAITING_PAD", "NO_POWER"); busy += d["status"] in ("MOVING", "DELIVERING", "LOADING")
    T = sum(o["base_reward"] * W[o["priority"]] for o in e._all_orders); r = {}
    for o in e._all_orders:
        b = "<=4" if o["weight"] <= 4 else "<=7.5" if o["weight"] <= 7.5 else ">7.5"
        v = o["base_reward"] * W[o["priority"]] / T; got = o["status"] == "DELIVERED"
        k = (o["priority"][:4], b); q = r.setdefault(k, [0, 0, 0, 0]); q[0] += v; q[2] += 1
        if got: q[1] += v; q[3] += 1
    n = idle + busy + chg
    return Path(path).stem, r, (idle / n, chg / n, busy / n)
if __name__ == "__main__":
    cfg = {k: float(v) for k, v in (x.split("=") for x in sys.argv[2:])}
    fs = [(str(p), cfg) for s in sys.argv[1].split("+") for p in E.files(s)]
    with ProcessPoolExecutor(6) as ex: R = list(ex.map(one, fs))
    keys = sorted({k for _, r, _ in R for k in r})
    print("priority weight | value share | delivered value % | count delivered/total")
    for k in keys:
        q = [sum(r.get(k, [0] * 4)[i] for _, r, _ in R) for i in range(4)]
        print(f"{k[0]:<5}{k[1]:>6} | {q[0]/len(R):6.1%} | {q[1]/max(q[0],1e-9):6.1%} | {q[3]}/{q[2]}")
    print("time idle/charge/busy", [round(sum(u[i] for _, _, u in R) / len(R), 3) for i in range(3)])
