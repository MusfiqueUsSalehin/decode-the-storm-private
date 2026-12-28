"""Decode the Storm controller: rolling-horizon fleet routing with large-neighbourhood search.

Every tick:
  1. World model  - predict wind, storms (drift, bounce, surge), NFZ windows and hub power.
  2. Planner      - keep one multi-stop route per drone; improve all routes jointly with
                    ruin-and-recreate search, scoring candidates in real scenario points.
  3. Pilot        - fly each first leg with wind-corrected aim and exact look-ahead simulation
                    around storms and no-fly zones; charge only as much as the plan needs.
Search effort is a fixed evaluation count (never wall-clock), so replays are deterministic.
"""

from __future__ import annotations

import math
import random

from skyfleet.helpers import (
    CHARGE_RATE_PER_TICK,
    DIST_DRAIN_COEFF,
    DRONE_SPECS,
    HOVER_DRAIN,
    NFZ_EXTRA_DRAIN,
    NFZ_SPEED_MULT,
    PERISHABLE_MIN_FRESHNESS,
    STORM_BATTERY_MULT,
    STORM_SPEED_MULT,
    STORM_WIND_COUPLING,
    WEIGHT_DRAIN_COEFF,
    WIND_DRIFT_FACTOR,
    WORK_WEIGHT_FLOOR,
    segment_intersects_circle,
)

PRIORITY_WEIGHT = {"STANDARD": 1.0, "URGENT": 2.0, "CRITICAL": 4.0}
DOCK_R = 24.5  # stay strictly inside the engine's 25 / 20 unit radii (observations are rounded)
DROP_R = 19.5
BAD = -1e9

# --- tunables -------------------------------------------------------------------------------
EVALS_PER_TICK = 900     # route evaluations per tick (deterministic CPU budget)
TIME_COST = 0.10          # points charged per drone-tick a plan consumes
IDLE_RELIEF = 0.0         # how strongly idle peers discount that price
LAST_SPAWN = 206          # orders stop arriving around here (public suite and docs)
FADE = 25.0               # ticks over which future demand fades out before LAST_SPAWN
GHOSTS = 240              # node slots reserved for anticipated (sampled) orders
GHOST_HORIZON = 24        # how far ahead arrivals are anticipated
GHOST_VALUE = 0.0         # discount on anticipated orders relative to real ones
COVER = 0.10              # value of ending at a hub, per point of demand expected there
COVER_HORIZON = 20.0      # ticks of future arrivals a waiting drone can hope to serve
BATTERY_MARGIN = 5.0      # reserve on arrival at the next hub, required when leaving a hub
FLIGHT_MARGIN = 0.8       # hard reserve once airborne (aborting a drop costs more than finishing it)
MARGIN_RISK = 0.06        # extra dispatch reserve per unit of planned energy (storms, unforecast wind)
MARGIN_PRICE = 0.3        # points per unit of missing reserve while airborne
NFZ_PAD = 6.0             # clearance around no-fly zones
STORM_PAD = 5.0
ANNEAL_T = 0.25           # acceptance temperature, in points
RECON_VALUE = 0.9         # planning points per hidden order revealed
HEAVY_SHARE = 0.30        # fleet draft: budget share spent on HEAVY
RUNNER_SHARE = 0.5        # share of the remainder spent on RUNNER (rest: SCOUT)


class World:
    """Forecast of every time-dependent hazard, indexed by absolute tick."""

    def __init__(self, config: dict) -> None:
        self.end = int(config["max_ticks"])
        self.surge_start: dict[str, int] = {}
        self.last_radius: dict[str, float] = {}
        self.ramp_down: set[str] = set()

    def update(self, state: dict) -> None:
        now, end = state["tick"], self.end
        sched = [(now, state["wind"]["vx"], state["wind"]["vy"])]
        sched += [(w["tick"], w["vx"], w["vy"]) for w in state["wind_forecast"]]
        sched.sort()
        self.wind = [(0.0, 0.0)] * (end + 60)
        j = 0
        for t in range(now, end + 60):
            while j + 1 < len(sched) and sched[j + 1][0] <= t:
                j += 1
            self.wind[t] = (WIND_DRIFT_FACTOR * sched[j][1], WIND_DRIFT_FACTOR * sched[j][2])
        self.nfz = [(z["x"], z["y"], z["radius"], z["start_tick"], z["end_tick"]) for z in state["no_fly_zones"]]
        self.storms = [self._storm_track(s, now) for s in state["storms"]]
        self.outage = {}
        for b in state["hub_blackouts"]:
            self.outage.setdefault(b["hub_id"], []).append((b["start_tick"], b["end_tick"]))

    def _storm_track(self, s: dict, now: int) -> list:
        sid, status = s["id"], s["surge_status"]
        base, target = s["base_radius"], s["target_radius"]
        if status == "WARNING" and sid not in self.surge_start:
            self.surge_start[sid] = now + 10
        elif status == "SURGE":
            self.surge_start.setdefault(sid, now)
            if s["radius"] < self.last_radius.get(sid, 0.0) - 1e-6:
                self.ramp_down.add(sid)
        elif status == "CALM":
            self.surge_start.pop(sid, None)
            self.ramp_down.discard(sid)
        self.last_radius[sid] = s["radius"]
        start = self.surge_start.get(sid)
        x, y, vx, vy = s["x"], s["y"], s["vx"], s["vy"]
        k = STORM_WIND_COUPLING / WIND_DRIFT_FACTOR
        track = [None] * now + [(x, y, s["radius"])]
        rad = s["radius"]
        for t in range(now + 1, self.end + 60):
            wx, wy = self.wind[t]
            x += vx + k * wx
            y += vy + k * wy
            if x < 0.0:
                x, vx = -x, abs(vx)
            elif x > 1000.0:
                x, vx = 2000.0 - x, -abs(vx)
            if y < 0.0:
                y, vy = -y, abs(vy)
            elif y > 1000.0:
                y, vy = 2000.0 - y, -abs(vy)
            x = max(0.0, min(1000.0, x))
            y = max(0.0, min(1000.0, y))
            if sid in self.ramp_down:
                rad = max(base, rad - (target - base) / 5.0)
            elif start is not None:
                rad = base + (target - base) * max(0.0, min(1.0, (t - start) / 5.0))
            track.append((x, y, rad))
        return track

    def powered(self, hub_id: str, t: int) -> bool:
        for a, b in self.outage.get(hub_id, ()):
            if a <= t <= b:
                return False
        return True


def detour(px: float, py: float, qx: float, qy: float, cx: float, cy: float, r: float, d: float) -> float:
    """Extra length of the shortest path p->q that stays outside a circle (0 if already clear)."""
    a, b = math.hypot(px - cx, py - cy), math.hypot(qx - cx, qy - cy)
    if a <= r or b <= r:
        return 0.0
    cosang = max(-1.0, min(1.0, ((px - cx) * (qx - cx) + (py - cy) * (qy - cy)) / (a * b)))
    theta = math.acos(cosang) - math.acos(r / a) - math.acos(r / b)
    if theta <= 0.0:
        return 0.0
    return math.sqrt(a * a - r * r) + math.sqrt(b * b - r * r) + r * theta - d


class SkyFleetController:
    def __init__(self, config: dict) -> None:
        self.config = config
        self.end = int(config["max_ticks"])
        self.hubs = config["hubs"]
        self.nh = len(self.hubs)
        self.hub_index = {h["id"]: i for i, h in enumerate(self.hubs)}
        # Nodes: hubs first, then recon zones and orders appended as they become visible.
        self.X = [float(h["x"]) for h in self.hubs]
        self.Y = [float(h["y"]) for h in self.hubs]
        self.W = [0.0] * self.nh
        self.HUB = [-1] * self.nh
        self.RAW = [0.0] * self.nh
        self.DL = [0] * self.nh
        self.EX = [0] * self.nh
        self.SPAN = [0] * self.nh  # 0 when the order earns no early bonus
        self.DEC = [0.0] * self.nh
        self.FL = [None] * self.nh
        self.WORK = [0.0] * self.nh
        self.ids: list[str] = [h["id"] for h in self.hubs]
        self.SP = [0] * self.nh
        self.ghost0, self.ghost_next, self.ghost_acc = self.nh, 0, 0.0
        for g in range(GHOSTS):
            for arr, v in ((self.X, 0.0), (self.Y, 0.0), (self.W, 99.0), (self.HUB, 0), (self.RAW, 0.0), (self.DL, -1),
                           (self.EX, -1), (self.SPAN, 0), (self.DEC, 0.0), (self.FL, None), (self.WORK, 0.0), (self.SP, -1)):
                arr.append(v)
            self.ids.append(f"ghost{g}")
        self.real0 = self.nh + GHOSTS
        self.ghosts: set[int] = set()
        self.seen: list[dict] = []
        self.index: dict[str, int] = {}
        self.routes: dict[str, tuple] = {}
        self.world = World(config)
        self.rng = random.Random(20261228)
        self.seen_value = 0.0
        self.used = 0.0
        self.work = 0.0
        self.prev_batt: dict[str, float] = {}
        self.carried: dict[int, str] = {}
        self.first_charge = 0
        self.end_hub = 0
        self.fade = [max(0.0, min(1.0, (LAST_SPAWN - t) / FADE)) for t in range(self.end + 61)]
        self.cum = [0.0]
        for f in self.fade:
            self.cum.append(self.cum[-1] + f)
        # Demand seen so far per hub and weight band (<=4 any, <=7.5 runner+, heavier HEAVY only).
        self.demand = [[600.0 / self.nh, 500.0 / self.nh, 450.0 / self.nh] for _ in self.hubs]
        self.pull = {}

    # ------------------------------------------------------------------ fleet draft
    def select_fleet(self, config: dict) -> list[dict] | None:
        budget, cap = int(config["fleet_budget"]), int(config["max_fleet_size"])
        cost = {k: int(v["cost"]) for k, v in config["drone_specs"].items()}
        # HEAVY_SHARE of the budget goes to HEAVY, then RUNNER_SHARE of the rest to RUNNER, then SCOUT.
        counts = {"HEAVY": round(HEAVY_SHARE * budget / cost["HEAVY"])}
        left = budget - counts["HEAVY"] * cost["HEAVY"]
        room = cap - counts["HEAVY"]
        target = RUNNER_SHARE * left
        r, s = min(
            ((r, s) for r in range(room + 1) for s in range(room + 1 - r)
             if r * cost["RUNNER"] + s * cost["SCOUT"] <= left),
            key=lambda q: (left - q[0] * cost["RUNNER"] - q[1] * cost["SCOUT"]
                           + 0.35 * abs(q[0] * cost["RUNNER"] - target), q),
        )
        counts["RUNNER"], counts["SCOUT"] = r, s
        hubs = config["hubs"]
        draft = []
        k = 0
        for c in ("HEAVY", "RUNNER", "SCOUT"):
            for _ in range(counts[c]):
                draft.append({"drone_class": c, "home_hub": hubs[k % len(hubs)]["id"]})
                k += 1
        return draft

    # ------------------------------------------------------------------ observation
    def _add_node(self, o: dict) -> int:
        i = len(self.X)
        self.index[o["id"]] = i
        self.ids.append(o["id"])
        self.X.append(o["x"])
        self.Y.append(o["y"])
        self.W.append(o["weight"])
        self.SP.append(0)
        self.seen.append(o)
        self.HUB.append(self.hub_index[o["hub_id"]])
        raw = o["base_reward"] * PRIORITY_WEIGHT.get(o["priority"], 1.0)
        self.RAW.append(raw)
        self.DL.append(o["deadline_tick"])
        self.EX.append(o["expire_tick"])
        self.SPAN.append(max(1, o["deadline_tick"] - o["spawn_tick"]) if o["priority"] != "STANDARD" else 0)
        self.DEC.append(o["decay_rate"] if o["perishable"] else 0.0)
        self.FL.append(o["first_loaded_tick"])
        h = self.hub_index[o["origin_hub_id"]]
        self.WORK.append((o["weight"] + WORK_WEIGHT_FLOOR) * math.hypot(o["x"] - self.X[h], o["y"] - self.Y[h]))
        self.seen_value += raw
        self.demand[h][self._band(o["weight"])] += raw
        return i

    def _sample_ghost(self, spawn: int) -> None:
        """Fill the next ghost slot with a plausible future order: bootstrap from history, else a prior."""
        if self.ghost_next >= GHOSTS:
            return
        rng = self.rng
        i = self.ghost0 + self.ghost_next
        self.ghost_next += 1
        n = len(self.seen)
        if rng.random() < n / (n + 12.0):
            o = self.seen[rng.randrange(n)]
            h = self.hub_index[o["origin_hub_id"]]
            x, y, w, pr = o["x"] + rng.uniform(-70, 70), o["y"] + rng.uniform(-70, 70), o["weight"], o["priority"]
            dl, ex = o["deadline_tick"] - o["spawn_tick"], o["expire_tick"] - o["spawn_tick"]
            raw, dec = o["base_reward"] * PRIORITY_WEIGHT.get(pr, 1.0), o["decay_rate"]
        else:
            h = rng.randrange(self.nh)
            a, r = rng.uniform(0.0, 2.0 * math.pi), rng.uniform(130.0, 400.0)
            x, y = self.X[h] + r * math.cos(a), self.Y[h] + r * math.sin(a)
            w = rng.choice((1.5, 2.5, 3.5, 5.0, 6.5, 9.0, 10.5))
            pr = rng.choice(("STANDARD", "STANDARD", "URGENT", "URGENT", "CRITICAL"))
            dl = {"STANDARD": 40, "URGENT": 31, "CRITICAL": 24}[pr]
            ex, dec = dl + 25, 0.0
            raw = {"STANDARD": 107.0, "URGENT": 264.0, "CRITICAL": 664.0}[pr]
        self.X[i], self.Y[i] = max(30.0, min(970.0, x)), max(30.0, min(970.0, y))
        self.W[i], self.HUB[i], self.RAW[i], self.DEC[i] = w, h, raw * GHOST_VALUE, dec
        self.SP[i], self.DL[i], self.EX[i] = spawn, spawn + dl, spawn + ex
        self.SPAN[i] = dl if pr != "STANDARD" else 0
        self.ghosts.add(i)

    def _anticipate(self) -> None:
        now = self.now
        self.ghosts = {g for g in self.ghosts if self.SP[g] > now}
        rate = (len(self.seen) + 12.0) / (now + 15.0)
        for spawn in (range(1, GHOST_HORIZON + 1) if now == 0 else (now + GHOST_HORIZON,)):
            if spawn >= LAST_SPAWN:
                break
            self.ghost_acc += rate
            while self.ghost_acc >= 1.0:
                self.ghost_acc -= 1.0
                self._sample_ghost(spawn)
        self.live |= self.ghosts

    @staticmethod
    def _band(w: float) -> int:
        return 0 if w <= 4.0 else 1 if w <= 7.5 else 2

    def _coverage(self) -> None:
        """pull[drone][hub]: value of being based there, given where every other drone will end up."""
        ends = {}
        for did, dr in self.drones.items():
            self.pull[did] = [0.0] * self.nh
            r = self.routes.get(did, ())
            if r and r[-1] < self.nh:
                ends[did] = r[-1]
                continue
            x, y = (self.X[r[-1]], self.Y[r[-1]]) if r else (dr[0], dr[1])
            ends[did] = min(range(self.nh), key=lambda h: math.hypot(self.X[h] - x, self.Y[h] - y))
        self.ends = ends
        self.demand_rate = 700.0 * self.scale * COVER * COVER_HORIZON / (self.now + 6.0) * self.fade[self.now]
        for did in self.drones:
            self._pull_for(did)

    def _pull_for(self, did) -> None:
        top = self._band(self.drones[did][6] - 0.01) if self.drones[did][6] < 16 else 2
        n = [[0, 0, 0] for _ in range(self.nh)]
        for other, h in self.ends.items():
            if other != did:
                for b in range((0 if self.drones[other][6] <= 4 else 1 if self.drones[other][6] <= 7.5 else 2) + 1):
                    n[h][b] += 1
        self.pull[did] = [self.demand_rate * sum(self.demand[h][b] / (1.0 + n[h][b]) for b in range(top + 1))
                          for h in range(self.nh)]

    def _observe(self, state: dict) -> None:
        self.now = now = state["tick"]
        self.world.update(state)
        live, loaded = set(), {}
        for o in state["orders"]:
            i = self.index.get(o["id"])
            if i is None:
                i = self._add_node(o)
            self.FL[i] = o["first_loaded_tick"]
            self.HUB[i] = self.hub_index[o["hub_id"]]
            live.add(i)
            if o["status"] == "LOADED":
                loaded[i] = o["assigned_drone"]
        self.live, self.loaded = live, loaded
        # Drone tuples: x, y, battery, max battery, speed, base drain, max payload, cargo, payload, time cost, id
        self.drones = {}
        for d in state["drones"]:
            if d["crashed"]:
                self.routes.pop(d["id"], None)
                continue
            cargo = frozenset(self.index[c] for c in d["cargo"] if c in self.index)
            self.drones[d["id"]] = (
                d["x"], d["y"], d["battery"] - 0.001, d["max_battery"], d["max_speed"],
                DRONE_SPECS[d["drone_class"]]["base_drain"], d["max_payload"], cargo, d["payload_weight"],
                TIME_COST, d["id"],
            )
            was = self.prev_batt.get(d["id"])
            if was is not None and d["battery"] < was:
                self.used += was - d["battery"]
            self.prev_batt[d["id"]] = d["battery"]
        if GHOST_VALUE > 0.0:
            self._anticipate()
        # Point scales: total possible value is unknown online, so extrapolate from arrivals so far.
        frac = min(1.0, (now + 1) / 206.0)
        total = (self.seen_value + 0.15 * 45000.0) / (frac + 0.15)
        self.scale = 1.0 / total
        # Marginal efficiency value of battery and work around a prior-smoothed operating point.
        wk, bt = 220000.0, 5000.0
        den = (wk + 32.0 * bt) ** 2
        self.c_energy = 175.0 * 32.0 * wk / den
        self.c_work = 175.0 * 32.0 * bt / den
        s = self.scale
        self.V = [r * s for r in self.RAW]
        self._coverage()
        if IDLE_RELIEF:
            idle = [d for d in self.drones if not self.routes.get(d)]
            for did, dr in list(self.drones.items()):
                peers = sum(1 for d in idle if d != did and self.drones[d][6] >= dr[6])
                self.drones[did] = dr[:9] + (dr[9] / (1.0 + IDLE_RELIEF * peers), did)

    # ------------------------------------------------------------------ route evaluation
    def _leg(self, px, py, k, rad, t, speed):
        """Predict one flight: (ticks, end x, end y, motor-tick multiplier sum, weighted distance)."""
        dx, dy = self.X[k] - px, self.Y[k] - py
        d = math.hypot(dx, dy)
        if d <= rad + 0.45:  # touch-downs land exactly on `rad`; tolerate rounding
            return 0, px, py, 0.0, 0.0
        length = d - rad
        ux, uy = dx / d, dy / d
        world = self.world
        if t > self.end:
            t = self.end
        wx, wy = world.wind[t]
        cross = wx * uy - wy * ux
        g = wx * ux + wy * uy + math.sqrt(speed * speed - cross * cross)
        n = length / g
        w2 = world.wind[min(t + int(n), self.end)]
        if w2 != (wx, wy):  # the wind turns during this leg: average the ground speed over it
            left, k = length, t
            while left > 0.0 and k < self.end + 50:
                ax, ay = world.wind[k]
                cross = ax * uy - ay * ux
                g = ax * ux + ay * uy + math.sqrt(speed * speed - cross * cross)
                left -= g
                k += 1
            n = k - t + left / g
            g = length / n
        qx, qy = px + ux * length, py + uy * length
        extra_t = extra_m = extra_len = 0.0
        for zx, zy, zr, zs, ze in world.nfz:
            if t > ze or t + n + 1 < zs:
                continue
            s = (zx - px) * ux + (zy - py) * uy
            off = abs((zx - px) * uy - (zy - py) * ux)
            zr += NFZ_PAD
            if off >= zr or s < -zr or s > length + zr:
                continue
            half = math.sqrt(zr * zr - off * off)
            if s + half < 0 or s - half > length:
                continue
            if t + max(0.0, s - half) / g > ze or t + min(length, s + half) / g + 1 < zs:
                continue
            if math.hypot(px - zx, py - zy) < zr - NFZ_PAD and t > self.now:
                return 999, qx, qy, 0.0, 0.0  # would still be inside when the zone goes active
            if math.hypot(qx - zx, qy - zy) < zr - NFZ_PAD:
                return 999, qx, qy, 0.0, 0.0
            extra_len += detour(px, py, qx, qy, zx, zy, zr, length)
        for track in world.storms:
            s0 = (track[t][0] - px) * ux + (track[t][1] - py) * uy
            tm = t + int(max(0.0, min(length, s0)) / g)
            cx, cy, cr = track[tm] if tm < len(track) else track[-1]
            s = (cx - px) * ux + (cy - py) * uy
            off = abs((cx - px) * uy - (cy - py) * ux)
            if off >= cr:
                continue
            half = math.sqrt(cr * cr - off * off)
            inside = min(length, s + half) - max(0.0, s - half)
            if inside <= 0.0:
                continue
            slow = inside / g * (1.0 / STORM_SPEED_MULT)
            cost_through = (slow + 0.7) * STORM_BATTERY_MULT - inside / g - 0.7  # boundary ticks count in full
            det = detour(px, py, qx, qy, cx, cy, cr + STORM_PAD, length)
            if det > 0.0 and det / g < cost_through:
                extra_len += det
            else:
                extra_t += slow - inside / g
                extra_m += cost_through
        length += extra_len
        ticks = math.ceil(length / g + extra_t - 1e-9)
        return ticks, qx, qy, ticks + extra_m - extra_t, length + (extra_m * g * 0.5)

    def evaluate(self, dr, route):
        """Objective (in scenario points) of a drone following `route`; BAD if infeasible."""
        self.evals += 1
        x, y, batt, maxb, speed, base, maxp, cargo, pay, tcost, did = dr
        tprice = tcost * self.fade[min(self.end, self.now + 12)]
        nh, HUB, W, SP, end = self.nh, self.HUB, self.W, self.SP, self.end
        t = self.now
        obj = energy_total = 0.0
        self.first_charge = 0
        loaded = set(cargo)
        n = len(route)
        i = 0
        hub = -1
        leg = self._leg
        while True:
            # --- one segment: optional pickups at `hub`, deliveries, then flight to the next hub
            load_tick = 0
            ready = 0
            if hub >= 0:
                for k in range(i, n):
                    o = route[k]
                    if o == hub:
                        break
                    if o >= nh and HUB[o] == hub and o not in loaded:
                        loaded.add(o)
                        pay += W[o]
                        load_tick = 1
                        if SP[o] > ready:
                            ready = SP[o]
                if pay > maxp + 1e-6:
                    return BAD
            t0 = max(t, ready) + load_tick
            tt = t0
            need = 0.0
            stops = []
            p = pay
            nxt = -1
            while i < n:
                o = route[i]
                i += 1
                if o < nh:
                    nxt = o
                    break
                if o not in loaded:
                    return BAD
                k, x, y, m, dist = leg(x, y, o, DROP_R, tt, speed)
                tt += k
                need += (base + WEIGHT_DRAIN_COEFF * p) * m + DIST_DRAIN_COEFF * dist + 0.3
                if tt >= end or tt > self.EX[o]:
                    return BAD
                stops.append((o, tt))
                p -= W[o]
                tt += 1
            last = nxt < 0
            if last:
                pull = self.pull[did]
                back_leg, bv = None, BAD
                ds = [math.hypot(self.X[h] - x, self.Y[h] - y) for h in range(nh)]
                bd = min(ds)
                room = batt if hub < 0 else maxb
                for h in range(nh):
                    if h != ds.index(bd):
                        # quick bound: skip hubs that cannot beat the current choice
                        extra = (ds[h] - bd) / speed
                        if pull[h] - tprice * extra <= bv or need + (base + 0.035 * speed) * ds[h] / speed > room:
                            continue
                    q = leg(x, y, h, DOCK_R, tt, speed)
                    if q[0] == 999:
                        continue
                    e = (base + WEIGHT_DRAIN_COEFF * p) * q[3] + DIST_DRAIN_COEFF * q[4]
                    if back_leg is not None and need + e + BATTERY_MARGIN > room:
                        continue
                    v = pull[h] - tprice * q[0] - self.c_energy * e
                    if v > bv:
                        back_leg, nxt, bv = q, h, v
                if back_leg is None:
                    return BAD
                k, x, y, m, dist = back_leg
                obj += pull[nxt]
                self.end_hub = nxt
            else:
                k, x, y, m, dist = leg(x, y, nxt, DOCK_R, tt, speed)
            if k == 999:
                return BAD
            back = (base + WEIGHT_DRAIN_COEFF * p) * m + DIST_DRAIN_COEFF * dist
            if last and tt + k >= end:
                back = min(back, HOVER_DRAIN * STORM_BATTERY_MULT * max(0, end - tt))
                k = max(0, end - tt)
            need += back
            tt += k
            margin = BATTERY_MARGIN + MARGIN_RISK * need
            short = need + margin - batt
            if short > 0.0 and need > 0.0:
                if hub < 0:
                    obj -= MARGIN_PRICE * short
                    if short > margin - FLIGHT_MARGIN:
                        if stops:
                            return BAD
                        obj -= 5.0 * short  # emergency return: keep comparable, never prune
                else:
                    if need + margin > maxb:
                        return BAD
                    c = self._charge_ticks(hub, t, short)
                    if self.first_charge == 0 and t == self.now:
                        self.first_charge = c
                    batt = min(maxb, batt + math.ceil(short / CHARGE_RATE_PER_TICK) * CHARGE_RATE_PER_TICK)
                    c = max(0, c - max(0, ready - t))  # charging overlaps with waiting for cargo
                    t0 += c
                    tt += c
                    if stops:
                        stops = [(o, a + c) for o, a in stops]
            for o, a in stops:
                if a >= end or a > self.EX[o]:
                    return BAD
                f = 1.0
                if self.DEC[o]:
                    fl = self.FL[o]
                    f = 1.0 - self.DEC[o] * (a - (t0 - 1 if fl is None else fl))
                    if f < PERISHABLE_MIN_FRESHNESS:
                        f = PERISHABLE_MIN_FRESHNESS
                if a <= self.DL[o]:
                    pts = 700.0
                    if self.SPAN[o]:
                        pts += 60.0 * (self.DL[o] - a) / self.SPAN[o]
                else:
                    pts = 225.0
                obj += self.V[o] * f * pts + self.c_work * self.WORK[o]
            batt -= need
            energy_total += need
            pay = p
            t = tt
            hub = nxt
            if last:
                break
        obj -= self.c_energy * energy_total
        t = min(int(t + max(0.0, maxb - batt) / CHARGE_RATE_PER_TICK * 0.5 + 0.5), end)
        return obj - tcost * (self.cum[t] - self.cum[self.now])

    def _charge_ticks(self, hub: int, t: int, short: float) -> int:
        need = math.ceil(short / CHARGE_RATE_PER_TICK - 1e-9)
        hid = self.ids[hub]
        out = self.world.outage.get(hid)
        if not out:
            return need
        c = 0
        while need > 0:
            if self.world.powered(hid, t + c):
                need -= 1
            c += 1
            if c > 240:
                break
        return c

    # ------------------------------------------------------------------ route search
    def _score(self, did, route):
        key = (did, route)
        v = self.memo.get(key)
        if v is None:
            v = self.evaluate(self.drones[did], route)
            self.memo[key] = v
        return v

    def _best_insert(self, did, route, o):
        """Cheapest feasible way to add order `o` to `route`: (gain, new route) or None."""
        key = (did, route, o)
        if key in self.ins_memo:
            return self.ins_memo[key]
        nh = self.nh
        dr = self.drones[did]
        base = self._score(did, route)
        best, best_r = BAD, None
        n = len(route)
        cands = []
        if o in dr[7]:
            for p in range(n + 1):
                cands.append(route[:p] + (o,) + route[p:])
        elif self.W[o] <= dr[6]:
            h = self.HUB[o]
            seen = False
            for p in range(n + 1):
                if seen:
                    cands.append(route[:p] + (o,) + route[p:])
                if p < n and route[p] == h:
                    seen = True
                elif p == n or route[p] < nh or p == 0 or route[p - 1] >= nh:
                    cands.append(route[:p] + (h, o) + route[p:])
            far = math.hypot(self.X[o] - self.X[h], self.Y[o] - self.Y[h]) > 330.0
            if far or n:
                for k in range(nh):
                    if k == h:
                        continue
                    if far:
                        cands.append(route + (h, k, o))
                    if n and route[-1] >= nh:
                        cands.append(route + (k, h, o))
        for r in cands:
            v = self._score(did, r)
            if v > best:
                best, best_r = v, r
        res = None if best <= BAD / 2 else (best - base, best_r)
        self.ins_memo[key] = res
        return res

    def _strip(self, did, route, gone):
        """Remove orders and then any hub visit that no longer earns its place."""
        nh = self.nh
        r = tuple(o for o in route if o not in gone)
        best = self._score(did, r)
        p = 0
        while p < len(r):
            if r[p] < nh:
                q = r[:p] + r[p + 1:]
                v = self._score(did, q)
                if v >= best and v > BAD / 2:
                    r, best = q, v
                    continue
            p += 1
        return r

    def _recreate(self, routes, pool, noise):
        rng = self.rng
        while pool:
            best = None
            for o in pool:
                holder = self.loaded.get(o)
                for did in (routes if holder is None else (holder,)):
                    if did not in routes:
                        continue
                    ins = self._best_insert(did, routes[did], o)
                    if ins is None:
                        continue
                    g = ins[0]
                    if g <= 0.0:
                        continue
                    if noise:
                        g *= 1.0 + noise * (rng.random() - 0.5)
                    if best is None or g > best[0]:
                        best = (g, o, did, ins[1])
            if best is None:
                return
            routes[best[2]] = best[3]
            pool.remove(best[1])

    def _optimise(self) -> None:
        self.evals = 0
        self.memo, self.ins_memo = {}, {}
        nh, rng = self.nh, self.rng
        routes = {}
        for did in self.drones:
            r = tuple(o for o in self.routes.get(did, ()) if o < nh or (
                o in self.live and self.loaded.get(o, did) == did))
            while len(r) and self._score(did, r) <= BAD / 2:
                orders = [o for o in r if o >= nh]
                if not orders:
                    r = ()
                    break
                r = self._strip(did, r, {min(orders, key=lambda o: self.V[o])})
            dr = self.drones[did]
            if not r and not any(self._docked(dr, h) for h in range(nh)):
                # Airborne with no viable plan: take whichever hub (or last drop) survives best.
                r = max([(h,) for h in range(nh)] + [(o,) for o in sorted(dr[7])], key=lambda q: self._score(did, q))
            routes[did] = r
        planned = {o for r in routes.values() for o in r if o >= nh}
        pool = [o for o in sorted(self.live) if o not in planned]
        self._recreate(routes, pool, 0.0)
        cur = sum(self._score(d, r) for d, r in routes.items())
        best, best_routes = cur, dict(routes)
        ids = list(routes)
        guard = 0
        while self.evals < EVALS_PER_TICK and guard < 400:
            guard += 1
            planned = [(d, o) for d, r in routes.items() for o in r if o >= nh]
            if not planned:
                break
            mode = rng.random()
            if mode < 0.35:
                gone = {o for _, o in rng.sample(planned, min(len(planned), rng.randint(1, 3)))}
            elif mode < 0.7:
                _, a = planned[rng.randrange(len(planned))]
                k = rng.randint(2, 5)
                near = sorted(planned, key=lambda q: math.hypot(self.X[q[1]] - self.X[a], self.Y[q[1]] - self.Y[a])
                              + 4.0 * abs(self.DL[q[1]] - self.DL[a]) + 60.0 * rng.random())
                gone = {o for _, o in near[:k]}
            else:
                pick = set(rng.sample(ids, min(len(ids), rng.randint(1, 2))))
                gone = {o for d, o in planned if d in pick}
            trial = dict(routes)
            for d, r in routes.items():
                if any(o in gone for o in r):
                    trial[d] = self._strip(d, r, gone)
            have = {o for r in trial.values() for o in r if o >= nh}
            spare = [o for o in sorted(self.live) if o not in have and o not in gone]
            if len(spare) > 6:
                spare = rng.sample(spare, 6)
            self._recreate(trial, sorted(gone) + spare, 0.5 if rng.random() < 0.7 else 0.0)
            val = sum(self._score(d, r) for d, r in trial.items())
            if val >= cur or rng.random() < math.exp((val - cur) / ANNEAL_T):
                routes, cur = trial, val
                if cur > best + 1e-9:
                    best, best_routes = cur, dict(routes)
        # Reposition drones left without work towards under-covered hubs, one at a time.
        for did, r in best_routes.items():
            if r:
                continue
            dr = self.drones[did]
            here = next((h for h in range(nh) if self._docked(dr, h)), -1)
            if here < 0:
                continue
            self._pull_for(did)
            stay = self.evaluate(dr, ())
            opts = [(self.evaluate(dr, (here, h)), h) for h in range(nh) if h != here]
            if opts:
                v, h = max(opts)
                if v > stay + 0.15:
                    best_routes[did] = (here, h)
                    self.ends[did] = h
        self.routes = best_routes

    # ------------------------------------------------------------------ pilot
    def _simulate(self, dr, path, limit=60):
        """Exact physics roll-out through waypoints: (ticks, energy, nfz hits)."""
        x, y, _, _, vmax, base, _, _, pay, _, _ = dr
        w = self.world
        t = self.now
        energy, hits, ticks = 0.0, 0, 0
        for tx, ty in path:
            while ticks < limit:
                dx, dy = tx - x, ty - y
                if dx * dx + dy * dy < 0.25:
                    break
                sp = vmax
                storms = [s[t] for s in w.storms]
                zones = [z for z in w.nfz if z[3] <= t <= z[4]]
                if any(math.hypot(x - a, y - b) <= r for a, b, r in storms):
                    sp *= STORM_SPEED_MULT
                if any(math.hypot(x - z[0], y - z[1]) <= z[2] for z in zones):
                    sp *= NFZ_SPEED_MULT
                nx, ny = self._advance(x, y, tx, ty, sp, t)
                e = base + DIST_DRAIN_COEFF * math.hypot(nx - x, ny - y) + WEIGHT_DRAIN_COEFF * pay
                if any(segment_intersects_circle(x, y, nx, ny, a, b, r) for a, b, r in storms):
                    e *= STORM_BATTERY_MULT
                if any(segment_intersects_circle(x, y, nx, ny, z[0], z[1], z[2] + 0.5) for z in zones):
                    e += NFZ_EXTRA_DRAIN
                    hits += 1
                energy += e
                x, y = nx, ny
                t += 1
                ticks += 1
        # A drop inside an active zone is itself a violation.
        if any(z[3] <= t <= z[4] and math.hypot(x - z[0], y - z[1]) <= z[2] for z in w.nfz):
            hits += 2
        return ticks, energy, hits

    def _aim(self, x, y, tx, ty, sp, t):
        """Aim point whose engine step plus wind drift travels straight towards (tx, ty)."""
        wx, wy = self.world.wind[t]
        dx, dy = tx - x, ty - y
        ax, ay = dx - wx, dy - wy
        if ax * ax + ay * ay > sp * sp:
            d = math.hypot(dx, dy)
            ux, uy = dx / d, dy / d
            cross = wx * uy - wy * ux
            along = wx * ux + wy * uy
            g = along + math.sqrt(max(0.0, sp * sp - cross * cross))
            ax, ay = ux * g - wx, uy * g - wy
        # Keep the aim point on the map (off-map coordinates are invalid actions).
        f = 1.0
        if x + ax < 0.0:
            f = min(f, x / -ax)
        elif x + ax > 1000.0:
            f = min(f, (1000.0 - x) / ax)
        if y + ay < 0.0:
            f = min(f, y / -ay)
        elif y + ay > 1000.0:
            f = min(f, (1000.0 - y) / ay)
        return x + ax * f, y + ay * f

    def _advance(self, x, y, tx, ty, sp, t):
        ax, ay = self._aim(x, y, tx, ty, sp, t)
        dx, dy = ax - x, ay - y
        d = math.hypot(dx, dy)
        k = min(1.0, sp / d) if d > 1e-6 else 0.0
        wx, wy = self.world.wind[t]
        return (max(0.0, min(1000.0, x + dx * k + wx)), max(0.0, min(1000.0, y + dy * k + wy)))

    def _fly(self, dr, node, rad, after):
        """Pick the best touch-down point and path, return the MOVE target (or None to hold)."""
        x, y, speed = dr[0], dr[1], dr[4]
        cx, cy = self.X[node], self.Y[node]
        w, now = self.world, self.now
        d = math.hypot(cx - x, cy - y)
        wx, wy = w.wind[now]
        ux, uy = (cx - x) / max(d, 1e-9), (cy - y) / max(d, 1e-9)
        g = max(5.0, wx * ux + wy * uy + math.sqrt(speed * speed - (wx * uy - wy * ux) ** 2))
        eta = now + int(d / g)
        zones = [z for z in w.nfz if z[3] <= eta + 2 and z[4] >= eta - 1]
        pts = [(cx, cy)] + [(cx + rad * f * math.cos(a * math.pi / 8), cy + rad * f * math.sin(a * math.pi / 8))
                            for f in (1.0, 0.55) for a in range(16)]
        pts.append((cx - ux * rad, cy - uy * rad))
        best, goal = 1e18, (cx, cy)
        for px, py in pts:
            if not (0.0 <= px <= 1000.0 and 0.0 <= py <= 1000.0):
                continue
            c = math.ceil(math.hypot(px - x, py - y) / g - 1e-6)
            if after is not None:
                c += math.hypot(px - after[0], py - after[1]) / speed
            if any(math.hypot(px - z[0], py - z[1]) <= z[2] + 1.0 for z in zones):
                c += 100.0
            if c < best:
                best, goal = c, (px, py)
        gx, gy = goal
        paths = [((gx, gy),)]
        dd = math.hypot(gx - x, gy - y)
        n_est = int(dd / g) + 2
        obstacles = [(z[0], z[1], z[2], NFZ_PAD) for z in w.nfz if z[3] <= now + n_est and z[4] >= now]
        for s in w.storms:
            m = min(len(s) - 1, now + max(0, int(min(dd, math.hypot(s[now][0] - x, s[now][1] - y)) / g)))
            obstacles.append((s[m][0], s[m][1], s[m][2], STORM_PAD))
        blocked = [q for q in obstacles if segment_intersects_circle(x, y, gx, gy, q[0], q[1], q[2] + q[3])]
        if blocked and dd > 1.0:
            nx, ny = -(gy - y) / dd, (gx - x) / dd
            for ox, oy, r, pad in blocked:
                for side in (-1.0, 1.0):
                    for f in (1.0, 1.12, 1.35, 1.8):
                        q = (r + pad) * f * side
                        qx, qy = ox + nx * q, oy + ny * q
                        if 0.0 <= qx <= 1000.0 and 0.0 <= qy <= 1000.0:
                            paths.append(((qx, qy), (gx, gy)))
        best, pick, clean = 1e18, paths[0], 0
        for path in paths:
            ticks, energy, hits = self._simulate(dr, path)
            c = ticks + 0.12 * energy + 40.0 * hits + 3.0 * max(0.0, energy + 1.0 - dr[2])
            if c < best:
                best, pick, clean = c, path, hits
        self.flight_hits = clean
        sp = speed
        if any(math.hypot(x - s[now][0], y - s[now][1]) <= s[now][2] for s in w.storms):
            sp *= STORM_SPEED_MULT
        if any(z[3] <= now <= z[4] and math.hypot(x - z[0], y - z[1]) <= z[2] for z in w.nfz):
            sp *= NFZ_SPEED_MULT
        for qx, qy in pick:
            if math.hypot(qx - x, qy - y) > 1.0:
                return self._aim(x, y, qx, qy, sp, now)
        return self._aim(x, y, gx, gy, sp, now)

    def _docked(self, dr, h) -> bool:
        return math.hypot(dr[0] - self.X[h], dr[1] - self.Y[h]) <= 24.99

    def _act(self, did, chargers) -> dict:
        dr = self.drones[did]
        nh = self.nh
        route = self.routes.get(did, ())
        while route and route[0] < nh and self._docked(dr, route[0]):
            h = route[0]
            stop = next((i for i in range(1, len(route)) if route[i] < nh), len(route))
            ghosts = [o for o in route[1:stop] if self.SP[o] > self.now]
            if ghosts:
                if len(ghosts) < stop - 1:  # real cargo never waits for anticipated cargo
                    route = tuple(o for o in route[:stop] if o not in ghosts) + route[stop:]
                else:
                    self.routes[did] = route
                    if dr[2] < dr[3] - 0.01:
                        chargers.append((did, h, 0))
                        return {"type": "CHARGE", "drone_id": did, "hub_id": self.ids[h], "debug_label": "standby"}
                    return {"type": "IDLE", "drone_id": did, "debug_label": "standby"}
            self.evaluate(dr, route)
            if self.first_charge > 0:
                self.routes[did] = route
                chargers.append((did, h, 1))
                return {"type": "CHARGE", "drone_id": did, "hub_id": self.ids[h], "debug_label": "charge"}
            picks = []
            for o in route[1:]:
                if o == h:
                    break
                if o >= self.real0 and self.HUB[o] == h and o not in dr[7]:
                    picks.append(o)
            route = route[1:]
            self.routes[did] = route
            if picks:
                return {"type": "LOAD", "drone_id": did, "hub_id": self.ids[h],
                        "order_ids": [self.ids[o] for o in picks], "debug_label": f"load_{len(picks)}"}
        if route:
            node = route[0]
            if node >= nh and node in dr[7]:
                if math.hypot(dr[0] - self.X[node], dr[1] - self.Y[node]) <= 19.99:
                    self.routes[did] = route[1:]
                    return {"type": "DELIVER", "drone_id": did, "order_id": self.ids[node], "debug_label": "deliver"}
            after = (self.X[route[1]], self.Y[route[1]]) if len(route) > 1 else None
            if after is None and node >= nh:
                self.evaluate(dr, route)
                after = (self.X[self.end_hub], self.Y[self.end_hub])
            ax, ay = self._fly(dr, node, DOCK_R if node < nh else DROP_R, after)
            return {"type": "MOVE", "drone_id": did, "x": ax, "y": ay, "debug_label": f"to_{self.ids[node]}"}
        h = min(range(nh), key=lambda q: math.hypot(self.X[q] - dr[0], self.Y[q] - dr[1]))
        if self._docked(dr, h):
            if dr[2] < dr[3] - 0.01:
                chargers.append((did, h, 0))
                return {"type": "CHARGE", "drone_id": did, "hub_id": self.ids[h], "debug_label": "top_up"}
            return {"type": "IDLE", "drone_id": did, "debug_label": "ready"}
        self.evaluate(dr, ())
        h = self.end_hub
        ax, ay = self._fly(dr, h, DOCK_R, None)
        return {"type": "MOVE", "drone_id": did, "x": ax, "y": ay, "debug_label": f"home_{self.ids[h]}"}

    def decide(self, state: dict) -> list[dict]:
        try:
            return self._decide(state)
        except Exception:  # an uncaught error would zero the whole scenario
            self.routes = {}
            return self._failsafe(state)

    def _failsafe(self, state: dict) -> list[dict]:
        """Planner-free tick: drop cargo in reach, otherwise return to the nearest hub and charge."""
        orders = {o["id"]: o for o in state["orders"]}
        acts = []
        for d in state["drones"]:
            if d["crashed"]:
                continue
            x, y = d["x"], d["y"]
            drop = next((c for c in d["cargo"] if c in orders
                         and math.hypot(orders[c]["x"] - x, orders[c]["y"] - y) <= 19.9), None)
            h = min(state["hubs"], key=lambda q: math.hypot(q["x"] - x, q["y"] - y))
            if drop is not None:
                acts.append({"type": "DELIVER", "drone_id": d["id"], "order_id": drop})
            elif math.hypot(h["x"] - x, h["y"] - y) <= 24.9:
                acts.append({"type": "CHARGE", "drone_id": d["id"], "hub_id": h["id"]})
            else:
                acts.append({"type": "MOVE", "drone_id": d["id"], "x": h["x"], "y": h["y"]})
        return acts

    def _decide(self, state: dict) -> list[dict]:
        self._observe(state)
        self._optimise()
        chargers: list = []
        acts = {did: self._act(did, chargers) for did in self.drones}
        # The engine serves the emptiest battery first; idle top-ups must not take a working drone's pad.
        for h in range(self.nh):
            busy = sum(1 for _, q, k in chargers if q == h and k)
            free = max(0, state["hubs"][h]["charge_pads"] - busy)
            idle = sorted((d for d, q, k in chargers if q == h and not k), key=lambda d: -self.drones[d][2])
            for d in idle[free:]:
                acts[d] = {"type": "IDLE", "drone_id": d, "debug_label": "yield_pad"}
        return list(acts.values())
