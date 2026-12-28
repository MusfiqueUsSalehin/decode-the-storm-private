"""Parallel benchmark: py tools/bench.py [--bot bot.py] [--seeds 0:56] [--pub] [--set NAME=VALUE ...]

--set overrides a module-level constant of the bot (used for ablations and tuning).
"""

from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import time
import types
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

import mapgen  # noqa: E402
from skyfleet.engine import SimulationEngine  # noqa: E402
from skyfleet.scoring import aggregate_round_scores  # noqa: E402
from skyfleet.validator import validate_fleet_draft  # noqa: E402


def run(job):
    bot, src, over = job
    ns = types.ModuleType("skyfleet_bot")
    sys.modules["skyfleet_bot"] = ns
    exec(compile(Path(bot).read_text(encoding="utf-8"), bot, "exec"), ns.__dict__)
    for k, v in over.items():
        if k not in ns.__dict__:
            raise KeyError(k)
        ns.__dict__[k] = v
    sc = mapgen.generate(src) if isinstance(src, int) else json.loads(Path(src).read_text(encoding="utf-8-sig"))
    meta = SimulationEngine(sc, record_replay=False)
    cls = ns.SkyFleetController
    c0 = time.process_time()
    draft = cls(meta.get_init_config()).select_fleet(meta.get_init_config())
    if draft is not None:
        draft, errs = validate_fleet_draft(draft, meta.fleet_budget, meta.max_fleet_size, {h["id"] for h in meta.hubs})
        assert not errs, errs
    eng = SimulationEngine(sc, record_replay=False, fleet_draft=draft)
    ctl = cls(eng.get_init_config())
    init = time.process_time() - c0
    cpu, worst, errors = 0.0, 0.0, []
    for _ in range(eng.max_ticks):
        obs = eng.get_observation()
        c, w = time.process_time(), time.perf_counter()
        acts = ctl.decide(obs)
        cpu += time.process_time() - c
        worst = max(worst, time.perf_counter() - w)
        errors += eng.step(acts)
    s = eng.get_score()
    fs = eng.fleet_summary
    return {"id": sc["id"], "score": s["total_score"], **s["components"], **s["stats"], "init": init, "cpu": cpu, "worst": worst,
            "fleet": f"{fs['SCOUT']}/{fs['RUNNER']}/{fs['HEAVY']}", "errs": errors[:3]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bot", default=str(ROOT / "bot.py"))
    ap.add_argument("--seeds", default="0:56")
    ap.add_argument("--pub", action="store_true")
    ap.add_argument("--set", nargs="*", default=[])
    ap.add_argument("-v", action="store_true")
    ap.add_argument("-j", type=int, default=14)
    a = ap.parse_args()
    lo, hi = map(int, a.seeds.split(":"))
    srcs = [str(p) for p in sorted((ROOT / "scenarios").glob("*.json"))] if a.pub else list(range(lo, hi))
    over = {k: eval(v) for k, v in (x.split("=", 1) for x in a.set)}
    with ProcessPoolExecutor(a.j) as ex:
        R = list(ex.map(run, [(a.bot, s, over) for s in srcs]))
    if a.v or a.pub:
        for r in R:
            print(f"{r['id']:<28}{r['score']:8.1f} val{r['delivery_value']:6.1f} sla{r['ontime_sla']:6.1f} eff{r['energy_efficiency']:6.1f} "
                  f"safe{r['fleet_safety']:6.1f} early{r['early_bonus']:5.1f} del {r['delivered_orders']:3d}/{r['total_orders']} late {r['late_orders']:2d} "
                  f"rec {r['recon_scanned']}/{r['recon_total']} cr {r['crashed_drones']} nfz {r['nfz_violations']} inv {r['invalid_actions']} "
                  f"cpu {r['cpu']:5.1f}s worst {r['worst']*1000:4.0f}ms {r['fleet']} {r['errs'] or ''}")
    if not a.pub:
        th = {}
        for r in R:
            th.setdefault(r["id"].rsplit("_", 1)[0][4:], []).append(r["score"])
        print("  ".join(f"{k}={st.mean(v):.0f}" for k, v in th.items()))
    m = lambda k: st.mean(r[k] for r in R)
    g = aggregate_round_scores([r["score"] for r in R])
    print(f"{' '.join(a.set) or 'default'} | n={len(R)} AVG {g['avg_score']:.1f} MIN {g['min_score']:.1f} FINAL {g['final_score']:.1f} | val {m('delivery_value'):.1f} "
          f"sla {m('ontime_sla'):.1f} eff {m('energy_efficiency'):.1f} safe {m('fleet_safety'):.1f} early {m('early_bonus'):.1f} "
          f"late {m('late_orders'):.1f} crash {sum(r['crashed_drones'] for r in R)} nfz {sum(r['nfz_violations'] for r in R)} "
          f"inv {sum(r['invalid_actions'] for r in R)} cpu avg {m('cpu'):.1f} max {max(r['cpu'] for r in R):.1f} worst {max(r['worst'] for r in R)*1000:.0f}ms")


if __name__ == "__main__":
    main()
