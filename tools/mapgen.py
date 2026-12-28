"""Seeded generator of unseen Decode the Storm maps (statistics matched to the public suite).

Seven themes mirror what docs/RULES_AND_SCORING.md says the hidden maps cover:
tighter budgets, heavy cargo, pad contention, blackouts, relays and hidden recon zones.
"""

from __future__ import annotations

import math
import random

THEMES = ["mixed", "tight_budget", "heavy_cargo", "pad_contention", "blackout", "relay", "storm_archipelago"]
BIOMES = {"mixed": "valley", "tight_budget": "valley", "heavy_cargo": "mountain_frontier", "pad_contention": "urban_night",
          "blackout": "urban_night", "relay": "mountain_frontier", "storm_archipelago": "archipelago"}


def _hubs(r: random.Random, theme: str) -> list[dict]:
    n = {"storm_archipelago": r.choice([4, 5]), "relay": 3}.get(theme, r.choice([3, 3, 4]))
    if theme == "relay":
        side = r.random() < 0.5
        pts = [(r.uniform(110, 200), r.uniform(200, 380)), (r.uniform(110, 200), r.uniform(620, 800)),
               (r.uniform(480, 600), r.uniform(400, 600))]
        if side:
            pts = [(1000 - x, y) for x, y in pts]
    else:
        gap = 300.0
        while True:
            pts = []
            for _ in range(300):
                p = (r.uniform(150, 850), r.uniform(190, 810))
                if all(math.dist(p, q) >= gap for q in pts):
                    pts.append(p)
                    if len(pts) == n:
                        break
            if len(pts) == n:
                break
            gap *= 0.95
    pads = {"pad_contention": [1, 1, 2]}.get(theme, [2, 2, 3, 3])
    return [{"id": f"H{i+1}", "name": f"Hub {i+1}", "x": round(x), "y": round(y), "charge_pads": r.choice(pads)}
            for i, (x, y) in enumerate(pts)]


def _position(r: random.Random, theme: str, hubs: list[dict]) -> tuple[float, float, str]:
    while True:
        x, y = r.uniform(45, 955), r.uniform(45, 955)
        near = sorted(hubs, key=lambda h: math.dist((x, y), (h["x"], h["y"])))
        if theme == "relay":
            far = abs(x - hubs[2]["x"]) < 420 and (x - hubs[2]["x"]) * (hubs[0]["x"] - hubs[2]["x"]) < 0
            if r.random() < 0.55 and not far:
                continue
            h = r.choice(hubs[:2]) if far and r.random() < 0.88 else near[0]
            lo, hi = 123, 910
        else:
            h = near[0] if r.random() < 0.78 else r.choice(near[1:])
            lo, hi = 125, 440
        if lo <= math.dist((x, y), (h["x"], h["y"])) <= hi:
            return round(x, 1), round(y, 1), h["id"]


def _cargo(r: random.Random, theme: str, dist: float) -> dict:
    pc, pu = {"pad_contention": (0.33, 0.32), "blackout": (0.33, 0.32)}.get(theme, (r.uniform(0.17, 0.25), r.uniform(0.33, 0.43)))
    q = r.random()
    pr = "CRITICAL" if q < pc else "URGENT" if q < pc + pu else "STANDARD"
    ph = {"heavy_cargo": 0.42, "relay": 0.27, "pad_contention": 0.14}.get(theme, 0.25)
    pl = {"heavy_cargo": 0.27, "pad_contention": 0.62}.get(theme, 0.43)
    q = r.random()
    w = r.uniform(7.6, 11.5) if q < ph else r.uniform(1.0, 4.0) if q < ph + pl else r.uniform(4.0, 7.5)
    extra = max(0.0, dist - 300) * 0.022 if theme == "relay" else 0.0
    dl = {"STANDARD": r.uniform(32, 50), "URGENT": r.uniform(25, 38), "CRITICAL": r.uniform(21, 30)}[pr] + extra
    ex = {"STANDARD": r.uniform(22, 36), "URGENT": r.uniform(20, 32), "CRITICAL": r.uniform(18, 28)}[pr]
    rw = {"STANDARD": 80 + r.uniform(0, 30), "URGENT": 95 + r.uniform(0, 45), "CRITICAL": 125 + r.uniform(0, 55)}[pr] + 0.06 * dist
    per = r.random() < {"STANDARD": 0.0, "URGENT": 0.42, "CRITICAL": 0.68}[pr]
    return {"weight": round(w, 1), "priority": pr, "dl": int(dl), "ex": int(ex), "base_reward": round(rw, 1),
            "perishable": per, "decay_rate": round(r.uniform(0.020, 0.032), 3) if per else 0.0}


def generate(seed: int, theme: str | None = None) -> dict:
    theme = theme or THEMES[seed % len(THEMES)]
    r = random.Random(f"{theme}-{seed}")
    hubs = _hubs(r, theme)
    budget = {"tight_budget": r.choice([800, 850, 900]), "heavy_cargo": r.choice([1000, 1100])}.get(
        theme, r.choice([950, 1000, 1050, 1100]))
    ns = 2 if theme == "storm_archipelago" else r.choice([1, 1, 2])
    storms = []
    for i in range(ns):
        rad = round(r.uniform(72, 95))
        st = r.randint(50, 130)
        storms.append({"id": f"S{i+1}", "x": round(r.uniform(300, 700)), "y": round(r.uniform(280, 720)),
                       "vx": round(r.choice([-1, 1]) * r.uniform(1.5, 3.2), 1), "vy": round(r.choice([-1, 1]) * r.uniform(1.2, 2.6), 1),
                       "radius": float(rad),
                       "surges": [{"warn_tick": st - 10, "start_tick": st, "end_tick": st + r.randint(40, 55),
                                   "surge_radius": round(rad * r.uniform(1.35, 1.5), 1)}] if r.random() < 0.65 else []})
    nfz = []
    for i in range(r.choice([1, 1, 2, 2])):
        st = r.randint(40, 90) + 90 * i
        while True:
            x, y, rr = r.uniform(300, 700), r.uniform(300, 700), r.uniform(70, 92)
            if all(math.dist((x, y), (h["x"], h["y"])) > rr + 30 for h in hubs):
                break
        nfz.append({"id": f"NFZ-{i+1}", "x": round(x), "y": round(y), "radius": round(rr), "warn_tick": st - 15,
                    "start_tick": st, "end_tick": st + r.randint(55, 72)})
    bl = []
    nb = {"blackout": 2, "relay": 1}.get(theme, r.choice([0, 0, 1]))
    for i, h in enumerate(r.sample(hubs, nb)):
        st = r.randint(30, 120) + 20 * i
        bl.append({"id": f"BO-{i+1}", "hub_id": h["id"], "warn_tick": st - 15, "start_tick": st, "end_tick": st + r.randint(35, 50)})
    amp = r.uniform(8, 20)
    wind, t = [], 0
    while t < 220:
        a = r.uniform(0, 2 * math.pi)
        m = amp * r.uniform(0.8, 1.1)
        wind.append({"tick": t, "vx": round(m * math.cos(a), 1), "vy": round(m * math.sin(a), 1)})
        t += r.randint(45, 85)
    recon, hidden = [], []
    for i in range(r.choice([0, 1, 1, 2])):
        while True:
            x, y = r.uniform(130, 870), r.uniform(130, 870)
            h = min(hubs, key=lambda q: math.dist((x, y), (q["x"], q["y"])))
            if 200 <= math.dist((x, y), (h["x"], h["y"])) <= 440:
                break
        recon.append({"id": f"R{i+1}", "x": round(x), "y": round(y), "radius": 85.0, "active_tick": r.randint(20, 40), "expire_tick": r.randint(175, 195)})
        for _ in range(r.randint(5, 8)):
            c = _cargo(r, "pad_contention", 300)
            hidden.append({"id": f"HO{len(hidden)+1:03d}", "recon_zone_id": f"R{i+1}", "x": round(x + r.uniform(-60, 60), 1),
                           "y": round(y + r.uniform(-60, 60), 1), "hub_id": h["id"], "origin_hub_id": h["id"], "weight": min(6.5, c["weight"]),
                           "priority": c["priority"], "rel_deadline": r.randint(24, 38), "rel_expire": r.randint(50, 69),
                           "base_reward": c["base_reward"], "perishable": False, "decay_rate": 0.0})
    orders = []
    for _ in range(r.randint(145, 205) - len(hidden)):
        x, y, hid = _position(r, theme, hubs)
        hb = next(h for h in hubs if h["id"] == hid)
        c = _cargo(r, theme, math.dist((x, y), (hb["x"], hb["y"])))
        sp = r.randint(0, 205)
        orders.append({"x": x, "y": y, "hub_id": hid, "origin_hub_id": hid, "weight": c["weight"], "priority": c["priority"],
                       "spawn_tick": sp, "deadline_tick": sp + c["dl"], "expire_tick": sp + c["dl"] + c["ex"],
                       "base_reward": c["base_reward"], "perishable": c["perishable"], "decay_rate": c["decay_rate"]})
    orders.sort(key=lambda o: o["spawn_tick"])
    for i, o in enumerate(orders):
        o["id"] = f"O{i+1:03d}"
    classes = ["SCOUT", "RUNNER", "HEAVY", "SCOUT", "RUNNER", "SCOUT", "RUNNER"]
    return {"id": f"gen_{theme}_{seed}", "name": f"Gen {theme} {seed}", "biome": BIOMES[theme], "seed": seed, "max_ticks": 240,
            "fleet_budget": budget, "max_fleet_size": 14,
            "default_fleet": [{"drone_class": c, "home_hub": hubs[i % len(hubs)]["id"]} for i, c in enumerate(classes)],
            "hubs": hubs, "storms": storms, "wind_schedule": wind, "no_fly_zones": nfz, "hub_blackouts": bl,
            "recon_zones": recon, "orders": orders, "hidden_orders": hidden}
