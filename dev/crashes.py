"""Trace crashes / NFZ hits: py dev/crashes.py SPLIT [k=v ...]"""
import sys, json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
sys.path.insert(0, __file__.rsplit("crashes.py", 1)[0])
import evalbot as E

def trace(a):
    path, cfg = a
    import run
    from skyfleet.engine import SimulationEngine
    cls, _, mod, _ = run._load_controller_class(E.ROOT / "bot.py"); mod.CFG.update(cfg)
    sc = json.loads(Path(path).read_text(encoding="utf-8-sig")); m = SimulationEngine(sc, record_replay=False)
    e = SimulationEngine(sc, record_replay=False, fleet_draft=cls(m.get_init_config()).select_fleet(m.get_init_config()))
    c = cls(e.get_init_config()); hist = {}; out = []; seen = 0
    for _ in range(e.max_ticks):
        obs = e.get_observation(); act = c.decide(obs); by = {q["drone_id"]: q for q in act}
        for d in obs["drones"]:
            q = by.get(d["id"], {})
            hist.setdefault(d["id"], []).append((obs["tick"], round(d["x"]), round(d["y"]), round(d["battery"], 1), d["payload_weight"], q.get("type"), q.get("debug_label"), [s for s in c.plans.get(d["id"], [])][:3]))
        e.step(act)
        for ev in e.events[seen:]:
            if ev["type"] in ("CRASH", "NFZ_VIOLATION"):
                st = [(round(s["x"]), round(s["y"]), round(s["radius"]), s["surge_status"]) for s in obs["storms"]]
                out.append(f"--- {Path(path).stem} {ev['type']} {ev['drone_id']} t{ev['tick']} wind {obs['wind']} storms {st} nfz {[(round(z['x']),round(z['y']),z['radius'],z['start_tick'],z['end_tick']) for z in obs['no_fly_zones']]}\n" + "\n".join("   " + str(h) for h in hist[ev["drone_id"]][-9:]))
        seen = len(e.events)
    return "\n".join(out)

if __name__ == "__main__":
    cfg = {k: float(v) for k, v in (x.split("=") for x in sys.argv[2:])}
    with ProcessPoolExecutor(5) as ex:
        for s in ex.map(trace, [(str(p), cfg) for p in E.files(sys.argv[1])]):
            if s: print(s)
