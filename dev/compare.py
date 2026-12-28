"""Paired online benchmarks with a fresh engine, validated draft and sandbox per map.

Example from the participant root:
  py dev/compare.py old.py bot.py --suite public validation unseen shifted --csv paired.csv
No scenario files are created. No future orders or non-public fields enter the controller.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
import json
import math
from pathlib import Path
import random
import statistics
import sys
import time

import gen_maps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import run
from skyfleet.engine import SimulationEngine
from skyfleet.scoring import aggregate_round_scores
from skyfleet.security import validate_bot_source
from skyfleet.validator import validate_fleet_draft


def scenario(kind, seed, shifted):
    """Generate locally, with a separate family of deliberately different demand patterns."""
    m = gen_maps.make(kind, seed)
    if shifted:
        r = random.Random(13017 + seed)
        hubs = m["hubs"]
        hot = r.choice(hubs)
        anchors = [(r.uniform(100, 900), r.uniform(100, 900)) for _ in range(5)]
        for o in m["orders"]:
            if r.random() < .35:
                o["hub_id"] = o["origin_hub_id"] = hot["id"]
            if r.random() < .6:
                x, y = r.choice(anchors)
                o["x"] = round(max(30, min(970, r.gauss(x, 52))), 1)
                o["y"] = round(max(30, min(970, r.gauss(y, 52))), 1)
            t = o["spawn_tick"]
            start = max(0, t // 18 * 18 + r.randint(0, 4))
            h = next(h for h in hubs if h["id"] == o["hub_id"])
            extra = round(.016 * math.hypot(h["x"]-o["x"], h["y"]-o["y"]))
            o.update(spawn_tick=start, deadline_tick=o["deadline_tick"]+start-t+extra,
                     expire_tick=o["expire_tick"]+start-t+extra)
        m["orders"].sort(key=lambda o: o["spawn_tick"])
        r.shuffle(hubs)
        for h in hubs:
            h["charge_pads"] = r.choice((1, 2, 2, 3))
        for w in m["wind_schedule"]:
            w["vx"], w["vy"] = -w["vy"], w["vx"]
    # Some generator budgets have a default fleet over budget. Provide a valid default.
    costs = {"SCOUT":80, "RUNNER":110, "HEAVY":150}
    while sum(costs[q["drone_class"]] for q in m["default_fleet"]) > m["fleet_budget"]:
        m["default_fleet"].pop()
    m["orders"] = m["orders"][:205-len(m["hidden_orders"])]
    return m


SUITES = {"train": (1, 2, 3), "validation": (101, 102, 103),
          "unseen": (7319, 8923, 9403), "shifted": (11039, 14011, 19031)}


def jobs(suite):
    if suite == "public":
        return [(suite, p.stem, -1) for p in sorted((ROOT/"scenarios").glob("*.json"))]
    return [(suite, kind, seed) for kind in gen_maps.ARCH for seed in SUITES[suite]]


def trial(job):
    path, (suite, kind, seed) = job
    m = (json.loads((ROOT/"scenarios"/(kind+".json")).read_text(encoding="utf-8-sig"))
         if seed == -1 else scenario(kind, seed, suite == "shifted"))
    cls, _, _, _ = run._load_controller_class(Path(path), sandboxed=True)
    meta = SimulationEngine(m, record_replay=False)
    c = cls(meta.get_init_config())
    proposal = c.select_fleet(meta.get_init_config())
    draft, errors = validate_fleet_draft(proposal, meta.fleet_budget, meta.max_fleet_size,
                                         {h["id"] for h in meta.hubs})
    if errors:
        raise ValueError(errors)
    e = SimulationEngine(m, record_replay=False, fleet_draft=draft)
    c = cls(e.get_init_config())
    peak = cpu = 0
    for _ in range(e.max_ticks):
        obs = e.get_observation()
        start, wall = time.process_time(), time.perf_counter()
        actions = c.decide(obs)
        peak = max(peak, time.perf_counter() - wall)
        cpu += time.process_time() - start
        e.step(actions)
    result = e.get_score()
    s = result["stats"]
    return dict(suite=suite, scenario=m["id"], bot=Path(path).name,
                score=result["total_score"], **result["components"],
                **{k:s[k] for k in ("delivered_orders", "ontime_orders", "late_orders",
                                    "crashed_drones", "nfz_violations", "invalid_actions",
                                    "recon_scanned", "recon_total", "total_orders")},
                fallbacks=getattr(c,"errors",0), cpu_s=round(cpu,3), peak_ms=round(1000*peak,2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bots", nargs="+", type=Path)
    parser.add_argument("--suite", nargs="+", choices=["public", *SUITES], default=["public"])
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--workers", type=int, default=5)
    args = parser.parse_args()
    for path in args.bots:
        valid, issues = validate_bot_source(path.read_text(encoding="utf-8-sig"))
        if not valid:
            raise ValueError(issues)
    rows = []
    with ProcessPoolExecutor(args.workers) as pool:
        for suite in args.suite:
            batch = jobs(suite)
            tasks = [(p, item) for item in batch for p in args.bots]
            results = list(pool.map(trial, tasks))
            rows.extend(results)
            for i, bot in enumerate(args.bots):
                group = results[i::len(args.bots)]
                scores = [r["score"] for r in group]
                agg = aggregate_round_scores(scores)
                delta = [v-r["score"] for v,r in zip(scores,results[::len(args.bots)])]
                safety = [sum(r[k] for r in group) for k in
                          ("crashed_drones","nfz_violations","invalid_actions","fallbacks")]
                print(suite,bot.name,agg,"wins",sum(x>0 for x in delta),"of",len(batch),
                      "mean delta",round(statistics.mean(delta),2),"safety",safety,
                      "max cpu",max(r["cpu_s"] for r in group),"peak ms",max(r["peak_ms"] for r in group),flush=True)
            if args.csv:
                with args.csv.open("w",encoding="utf-8",newline="") as f:
                    writer=csv.DictWriter(f, fieldnames=list(rows[0]))
                    writer.writeheader()
                    writer.writerows(rows)


if __name__ == "__main__":
    main()
