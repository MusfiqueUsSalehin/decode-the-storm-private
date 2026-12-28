"""Synthetic scenario generator. Mirrors the statistics of the 4 public maps and stretches them
toward what the guide says the 7 private maps contain. Writes only to dev/maps/."""
from __future__ import annotations
import json, math, random
from pathlib import Path

OUT = Path(__file__).resolve().parent / "maps"
ARCH = ["tight", "heavy", "pads", "blackout", "relay", "recon", "gale"]


def make(arch: str, seed: int) -> dict:
    r = random.Random(f"{arch}-{seed}")
    U = r.uniform
    nh = {"tight": 3, "heavy": 3, "pads": 4, "blackout": 4, "relay": 3, "recon": 4, "gale": 4}[arch]
    if r.random() < 0.3:
        nh = max(3, min(5, nh + r.choice((-1, 1))))
    hubs = []
    if arch == "relay":
        pts = [(U(120, 220), U(200, 380)), (U(120, 240), U(620, 800)), (U(480, 600), U(420, 580))] + [(U(700, 860), U(200, 800)) for _ in range(nh - 3)]
    else:
        pts = []
        gap = 380
        while len(pts) < nh:
            p = (U(140, 860), U(140, 860))
            if all(math.dist(p, q) > gap for q in pts):
                pts.append(p)
            gap *= 0.998
    for i, (x, y) in enumerate(pts):
        pads = {"pads": r.choice((1, 1, 2)), "tight": r.choice((2, 2, 3)), "blackout": r.choice((2, 2, 3))}.get(arch, r.choice((2, 2, 3)))
        hubs.append({"id": f"H{i+1}", "name": f"Hub {i+1}", "x": round(x, 1), "y": round(y, 1), "charge_pads": pads})
    budget = {"tight": r.choice((800, 850, 900)), "heavy": r.choice((950, 1000, 1050)), "pads": 1000, "blackout": 1000, "relay": r.choice((1000, 1100)), "recon": 1000, "gale": 1050}[arch]
    wp = {"heavy": (.25, .30, .45), "relay": (.38, .32, .30), "blackout": (.55, .27, .18)}.get(arch, (.47, .30, .23))
    pp = {"blackout": (.31, .33, .36), "pads": (.36, .35, .29)}.get(arch, (.42, .35, .23))
    n = r.randint(150, 200) if arch in ("pads", "heavy", "recon") else r.randint(145, 175)
    share = [U(.7, 1.3) for _ in hubs]
    if arch == "relay":
        share = [1.4, 1.2, .5] + [.3] * (nh - 3)

    def drop(h):
        for _ in range(200):
            d = U(125, 330) if r.random() < .8 else U(330, 460)
            if arch == "relay" and h["id"] in ("H1", "H2") and r.random() < .62:
                d = U(480, 880)
            a = U(0, 2 * math.pi)
            x, y = h["x"] + d * math.cos(a), h["y"] + d * math.sin(a)
            if 45 <= x <= 955 and 45 <= y <= 955:
                return round(x, 1), round(y, 1), d
        return 500.0, 500.0, math.dist((500, 500), (h["x"], h["y"]))

    def order(hidden=False):
        h = r.choices(hubs, share)[0]
        x, y, d = drop(h)
        p = r.choices(("STANDARD", "URGENT", "CRITICAL"), pp if not hidden else (.2, .4, .4))[0]
        w = r.choices((U(1, 4), U(4.1, 7.5), U(7.6, 11.8)), wp if not hidden else (.7, .3, 0))[0]
        rew = {"STANDARD": 90 + .05 * d + U(-15, 15), "URGENT": 113 + .06 * d + U(-22, 22), "CRITICAL": 147 + .08 * d + U(-27, 27)}[p]
        per = p != "STANDARD" and r.random() < (.7 if p == "CRITICAL" else .45)
        far = .022 * d if arch == "relay" else 0
        slack = {"STANDARD": U(31, 48), "URGENT": U(26, 39), "CRITICAL": U(18, 28)}[p] + far
        return {"x": x, "y": y, "hub_id": h["id"], "origin_hub_id": h["id"], "weight": round(w, 1), "priority": p, "base_reward": round(rew, 1),
                "perishable": per, "decay_rate": round(U(.02, .035), 3) if per else 0.0}, int(slack), r.randint(18, 36)

    orders = []
    for _ in range(n):
        o, s, g = order()
        t = r.randint(0, 6) if r.random() < .07 else r.randint(0, 208)
        o.update(spawn_tick=t, deadline_tick=t + s, expire_tick=t + s + g)
        orders.append(o)
    orders.sort(key=lambda o: o["spawn_tick"])
    for i, o in enumerate(orders):
        o["id"] = f"O{i+1:03d}"
    recon, hidden = [], []
    for z in range({"recon": 2, "tight": r.choice((0, 1)), "heavy": r.choice((0, 1))}.get(arch, 1)):
        zid = f"R{z+1}"
        recon.append({"id": zid, "x": round(U(150, 850), 1), "y": round(U(150, 850), 1), "radius": round(U(80, 130), 1), "active_tick": r.randint(20, 45), "expire_tick": r.randint(170, 200)})
        for _ in range(r.randint(6, 10)):
            o, s, g = order(True)
            o.update(id=f"HO{len(hidden)+1:03d}", recon_zone_id=zid, rel_deadline=r.randint(24, 38), rel_expire=0)
            o["rel_expire"] = o["rel_deadline"] + r.randint(23, 34)
            hidden.append(o)
    storms = []
    for i in range(2 if arch in ("gale", "recon") or r.random() < .3 else 1):
        st = r.randint(60, 120)
        sr = round(U(100, 125), 1)
        storms.append({"id": f"S{i+1}", "x": round(U(250, 750), 1), "y": round(U(250, 750), 1), "vx": round(U(-3, 3), 1), "vy": round(U(-3, 3), 1), "radius": round(U(72, 88), 1),
                       "surges": [{"warn_tick": st - 10, "start_tick": st, "end_tick": st + r.randint(40, 55), "surge_radius": sr}] if i == 0 and r.random() < .75 else []})
    nfz = []
    for i in range(r.choice((1, 2, 2))):
        a = r.randint(40, 90) + i * 90
        nfz.append({"id": f"NFZ-{i+1}", "x": round(U(280, 720), 1), "y": round(U(280, 720), 1), "radius": round(U(70, 98), 1), "warn_tick": a - 15, "start_tick": a, "end_tick": min(235, a + r.randint(55, 75))})
    bo = []
    if arch == "blackout":
        t = r.randint(25, 45)
        for i, h in enumerate(r.sample(hubs, len(hubs))):
            e = t + r.randint(30, 45)
            if t > 215:
                break
            bo.append({"id": f"BO-{i+1}", "hub_id": h["id"], "warn_tick": t - 15, "start_tick": t, "end_tick": e})
            t = e + r.randint(-5, 12)
    elif arch in ("relay", "pads") or r.random() < .3:
        t = r.randint(70, 120)
        bo.append({"id": "BO-1", "hub_id": r.choice(hubs)["id"], "warn_tick": t - 15, "start_tick": t, "end_tick": t + r.randint(35, 50)})
    wind, t, mag = [], 0, (14, 21) if arch in ("gale", "recon") else (7, 14)
    while t < 230:
        m, a = U(*mag), U(0, 2 * math.pi)
        wind.append({"tick": t, "vx": round(m * math.cos(a), 1), "vy": round(m * math.sin(a), 1)})
        t += r.randint(45, 85)
    fleet = ["SCOUT"] * 4 + ["RUNNER"] * 3 + ["HEAVY"] * 2 if budget >= 950 else ["SCOUT"] * 3 + ["RUNNER"] * 2 + ["HEAVY"] * 2
    return {"id": f"{arch}_{seed}", "name": f"{arch} {seed}", "biome": "valley", "seed": seed, "max_ticks": 240, "fleet_budget": budget, "max_fleet_size": 14, "hubs": hubs,
            "default_fleet": [{"drone_class": c, "home_hub": hubs[i % nh]["id"]} for i, c in enumerate(fleet)],
            "storms": storms, "no_fly_zones": nfz, "hub_blackouts": bo, "recon_zones": recon, "wind_schedule": wind, "orders": orders, "hidden_orders": hidden}


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for split, seeds in (("train", (1, 2, 3)), ("hold", (101, 102, 103))):
        for a in ARCH:
            for s in seeds:
                (OUT / f"{split}_{a}_{s}.json").write_text(json.dumps(make(a, s)), encoding="utf-8")
    print("maps written:", len(list(OUT.glob("*.json"))))
