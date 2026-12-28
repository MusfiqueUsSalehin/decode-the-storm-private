"""Parallel scorer: py dev/evalbot.py BOT.py [pub|train|hold|all] [-v] [KEY=VALUE overrides of the bot's CFG dict]
Mirrors run.py's loop but keeps the controller, so swallowed planner errors are visible."""
from __future__ import annotations
import json, sys, time, traceback
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
WORKERS = 6


def files(split):
    pub = sorted((ROOT / "scenarios").glob("*.json"))
    if split == "pub":
        return pub
    g = sorted((ROOT / "dev" / "maps").glob("*.json" if split == "all" else f"{split}_*.json"))
    return (pub if split == "all" else []) + g


def one(args):
    bot, path, cfg = args
    import run
    from skyfleet.engine import SimulationEngine
    from skyfleet.validator import validate_fleet_draft
    try:
        cls, _, mod, _ = run._load_controller_class(Path(bot))
        if cfg and hasattr(mod, "CFG"):
            mod.CFG.update(cfg)
        sc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        meta = SimulationEngine(sc, record_replay=False)
        t0 = time.process_time()
        draft = cls(meta.get_init_config()).select_fleet(meta.get_init_config())
        if draft is not None:
            draft, errs = validate_fleet_draft(draft, meta.fleet_budget, meta.max_fleet_size, {h["id"] for h in meta.hubs})
            if errs:
                return Path(path).stem, 0.0, {"error": str(errs)}
        e = SimulationEngine(sc, record_replay=False, fleet_draft=draft)
        c = cls(e.get_init_config())
        t1 = time.process_time(); worst = 0.0
        for _ in range(e.max_ticks):
            ob = e.get_observation()
            if cfg.get("clair"):  # upper-bound experiment only: reveal future orders to the planner
                for o in e._all_orders:
                    if o["status"] == "PENDING" and e.tick < o["spawn_tick"] <= e.tick + cfg["clair"]:
                        ob["orders"].append({k: v for k, v in o.items()} | {"status": "AVAILABLE"})
            a = time.perf_counter(); act = c.decide(ob); worst = max(worst, time.perf_counter() - a)
            e.step(act)
        cpu = time.process_time() - t1
        s = e.get_score()
        return Path(path).stem, s["total_score"], {"c": s["components"], "s": s["stats"], "cpu": cpu, "init": t1 - t0, "worst": worst,
                                                  "err": getattr(c, "errors", 0), "errmsg": getattr(c, "last_error", ""), "fleet": "/".join(str(e.fleet_summary[k]) for k in ("SCOUT", "RUNNER", "HEAVY"))}
    except Exception:
        return Path(path).stem, 0.0, {"error": traceback.format_exc()[-900:]}


def agg(v):
    return .7 * sum(v) / len(v) + .3 * min(v) if v else 0.0


def evaluate(bot, split, cfg=None, pool=None):
    jobs = [(str(bot), str(p), cfg or {}) for p in files(split)]
    if pool is None:
        with ProcessPoolExecutor(WORKERS) as ex:
            return list(ex.map(one, jobs))
    return list(pool.map(one, jobs))


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if not x.startswith("-") and "=" not in x]
    cfg = {k: float(v) for k, v in (x.split("=") for x in sys.argv[1:] if "=" in x)}
    split = a[1] if len(a) > 1 else "pub"
    t = time.time(); res = evaluate(a[0], split, cfg)
    for name, sc, i in res:
        if "error" in i:
            print(f"{name:<26} FAILED {i['error']}"); continue
        c, s = i["c"], i["s"]
        if "-v" in sys.argv or i["err"]:
            print(f"{name:<26}{sc:7.1f} val{c['delivery_value']:6.1f} sla{c['ontime_sla']:6.1f} eff{c['energy_efficiency']:6.1f} saf{c['fleet_safety']:6.1f} erl{c['early_bonus']:5.1f} | {s['delivered_orders']:>3}/{s['total_orders']} late{s['late_orders']:>3} cr{s['crashed_drones']} nfz{s['nfz_violations']} inv{s['invalid_actions']} rec{s['recon_scanned']}/{s['recon_total']} raw{s['efficiency_raw']:5.1f} | {i['fleet']} cpu{i['cpu']:5.1f}s worst{i['worst']*1000:5.0f}ms" + (f" ERR{i['err']} {i['errmsg'][-300:]}" if i["err"] else ""))
    groups = {}
    for name, sc, _ in res:
        groups.setdefault(name.split("_")[0], []).append(sc)
    for g, v in sorted(groups.items()):
        print(f"[{g}] final {agg(v):.1f}  avg {sum(v)/len(v):.1f}  min {min(v):.1f}  n={len(v)}")
    print(f"wall {time.time()-t:.0f}s")
