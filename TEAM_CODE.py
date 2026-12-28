"""Decode the Storm controller.

Pipeline, once per tick:
  1. World    - forecast wind, storms, no-fly zones and blackouts with the engine's own rules.
  2. Planner  - every drone holds a list of stops; orders are inserted where they add the most
                expected score, then improved by ruin-and-recreate search (fixed work per tick).
  3. Executor - simulates travel with the visible forecast, checks energy for service and
                recovery, then chooses a legal first step and a viable approach to the next stop.

Only the public config and observations are used. Forecasts beyond the warning
horizons assume the last visible wind and hazard information persists.

Stops: ("L", hub, (orders...)) load | ("C", hub) charge | ("D", order) deliver | ("S", zone) scan
"""

from __future__ import annotations

import math
import random

from skyfleet.helpers import DRONE_SPECS

CFG = {
    "mu": 0.10,          # score value of one drone-tick
    "mus": 1.0, "mur": 1.0, "muh": 1.0,   # per-class multipliers (scarce classes are worth more)
    "ecost": 0.018,      # score value of one battery unit (charging time + efficiency)
    "work": 0.00028,     # score value of one unit of useful work
    "margin": 3.0,       # battery reserve on every leg
    "margin_pct": 0.05,
    "scan": 1.6,         # value per hidden order when scanning a recon zone
    "evals": 200.0,      # plan evaluations per tick (deterministic CPU cap)
    "ruin": 3.0,
    "phi": 0.8,          # pull of idle drones toward under-served hubs
    "lowb": 0.0,         # penalty for ending a plan with a nearly flat battery
    "fade": 40.0,        # length of the endgame ramp where future value goes to zero
    "idle": 0.0,         # how strongly idle same-class drones lower the price of time
    "retry": 3.0,        # ticks between re-checks of an unplaceable order
    "batch_window": 4,   # maximum age for deferring a flexible single pickup
    "debug": 0.0,
    "fs": -1.0, "fr": -1.0, "fh": -1.0,   # fleet override for tuning
}
PW = {"STANDARD": 1.0, "URGENT": 2.0, "CRITICAL": 4.0}
INF = float("inf")
HZ = 160      # wind forecast length
SH = 70       # storm forecast length
R_DROP = 19.4
R_HUB = 24.2
hypot = math.hypot
DIRECTIONS = tuple((math.cos(i * math.pi / 8), math.sin(i * math.pi / 8)) for i in range(16))


def seg_hits(x1, y1, x2, y2, cx, cy, r):
    dx = x2 - x1
    dy = y2 - y1
    q = dx * dx + dy * dy
    if q <= 1e-12:
        return hypot(cx - x1, cy - y1) <= r
    u = ((cx - x1) * dx + (cy - y1) * dy) / q
    u = 0.0 if u < 0.0 else (1.0 if u > 1.0 else u)
    return hypot(cx - x1 - u * dx, cy - y1 - u * dy) <= r


class World:
    """Everything known about the next ticks, indexed by offset k from the current tick."""

    def __init__(self, mem, state):
        self.t = t = state["tick"]
        self.tmax = state["max_ticks"]
        sched = [(t, state["wind"]["vx"], state["wind"]["vy"])]
        sched += [(w["tick"], w["vx"], w["vy"]) for w in state["wind_forecast"]]
        sched.sort()
        self.wx, self.wy, self.cx, self.cy = [], [], [0.0], [0.0]
        raw = []
        i = 0
        for k in range(HZ + 1):
            while i + 1 < len(sched) and sched[i + 1][0] <= t + k:
                i += 1
            raw.append((sched[i][1], sched[i][2]))
            self.wx.append(0.35 * sched[i][1])
            self.wy.append(0.35 * sched[i][2])
            self.cx.append(self.cx[-1] + self.wx[-1])
            self.cy.append(self.cy[-1] + self.wy[-1])
        # Storm tracks
        tracks = []
        for s in state["storms"]:
            sid, base, sr = s["id"], s["base_radius"], s["target_radius"]
            m = mem["surge"].get(sid)
            if s["surge_status"] == "CALM":
                mem["surge"].pop(sid, None)
                m = None
            else:
                if m is None:
                    m = mem["surge"][sid] = {"start": t + 10 if s["surge_status"] == "WARNING" else t, "end": None, "last": s["radius"]}
                if s["surge_status"] == "SURGE" and s["radius"] < m["last"] - 1e-6 and sr > base:
                    m["end"] = t + 5.0 * (s["radius"] - base) / (sr - base)
                m["last"] = s["radius"]
            x, y, vx, vy = s["x"], s["y"], s["vx"], s["vy"]
            tr = [(x, y, s["radius"])]
            for k in range(1, SH + 1):
                x += vx + 0.15 * raw[k][0]
                y += vy + 0.15 * raw[k][1]
                if x < 0.0:
                    x, vx = -x, abs(vx)
                elif x > 1000.0:
                    x, vx = 2000.0 - x, -abs(vx)
                if y < 0.0:
                    y, vy = -y, abs(vy)
                elif y > 1000.0:
                    y, vy = 2000.0 - y, -abs(vy)
                rad = base
                if m is not None and t + k >= m["start"]:
                    up = min(1.0, (t + k - m["start"]) / 5.0)
                    if m["end"] is not None:
                        up = min(up, max(0.0, (m["end"] - t - k) / 5.0))
                    rad = base + (sr - base) * up
                tr.append((x, y, rad))
            tracks.append(tr)
        self.storms = [[tr[k] for tr in tracks] for k in range(SH + 1)]
        self.nfz = [(z["x"], z["y"], z["radius"], z["start_tick"], z["end_tick"]) for z in state["no_fly_zones"]]
        self.out = {h["id"]: [] for h in state["hubs"]}
        for b in state["hub_blackouts"]:
            self.out[b["hub_id"]].append((b["start_tick"], b["end_tick"]))
        self.sig = (tuple(w["tick"] for w in state["wind_forecast"]), tuple(z["id"] for z in state["no_fly_zones"]),
                    tuple(s["surge_status"] for s in state["storms"]))

    def powered(self, hub, tick):
        for a, b in self.out[hub]:
            if a <= tick <= b:
                return False
        return True


class Drone:
    __slots__ = ("id", "cls", "x", "y", "b", "pay", "cargo", "hub", "s", "base", "cap", "bmax", "sensor", "mu")


class SkyFleetController:
    def __init__(self, config: dict) -> None:
        self.hubs = {h["id"]: (float(h["x"]), float(h["y"])) for h in config["hubs"]}
        self.pads = {h["id"]: int(h["charge_pads"]) for h in config["hubs"]}
        self.hub_ids = [h["id"] for h in config["hubs"]]
        self.mem = {"surge": {}}
        self.plans = {d["id"]: [] for d in config["drones"]}
        self.rng = random.Random(20261228)
        self.orders = {}
        self.seen = {}
        self.demand = {h: 1.0 for h in self.hub_ids}
        self.ban = {}
        self.retry = {}
        self.cleared = {}
        self.lc = {}
        self.sig = None
        self.errors = 0
        self.last_error = ""
        self.t = 0

    # ------------------------------------------------------------------ fleet draft
    def select_fleet(self, config: dict) -> list[dict] | None:
        budget = int(config["fleet_budget"])
        cost = {c: int(config["drone_specs"][c]["cost"]) for c in ("SCOUT", "RUNNER", "HEAVY")}
        if CFG["fh"] >= 0:
            want = (int(CFG["fs"]), int(CFG["fr"]), int(CFG["fh"]))
        else:
            want = self.pick_fleet(budget, cost)
        s, r, h = want
        while s * cost["SCOUT"] + r * cost["RUNNER"] + h * cost["HEAVY"] > budget or s + r + h > int(config["max_fleet_size"]):
            if s > 1:
                s -= 1
            elif r > 0:
                r -= 1
            elif h > 0:
                h -= 1
            else:
                break
        while (s + 1) * cost["SCOUT"] + r * cost["RUNNER"] + h * cost["HEAVY"] <= budget and s + r + h < int(config["max_fleet_size"]):
            s += 1
        hubs = sorted(config["hubs"], key=lambda q: (-q["charge_pads"], q["id"]))
        ids = [q["id"] for q in hubs]
        out = []
        for n, c in ((h, "HEAVY"), (r, "RUNNER"), (s, "SCOUT")):
            for _ in range(n):
                out.append({"drone_class": c, "home_hub": ids[len(out) % len(ids)]})
        return out if out else None

    @staticmethod
    def pick_fleet(budget, cost):
        if budget >= 1040:
            return 5, 3, 2
        if budget >= 940:
            return 4, 3, 2
        return 3, 2, 2

    # ------------------------------------------------------------------ entry point
    def decide(self, state: dict) -> list[dict]:
        if CFG["debug"]:
            return self.run_tick(state)
        try:
            return self.run_tick(state)
        except Exception as exc:  # never lose a whole map to one bad tick
            self.errors += 1
            self.last_error = repr(exc)
            return self.fallback(state)

    def fallback(self, state):
        acts = []
        for d in state["drones"]:
            if d["crashed"]:
                continue
            hid = min(self.hub_ids, key=lambda h: (hypot(self.hubs[h][0] - d["x"], self.hubs[h][1] - d["y"]), h))
            hx, hy = self.hubs[hid]
            if hypot(hx - d["x"], hy - d["y"]) <= 25.0:
                acts.append({"type": "CHARGE", "drone_id": d["id"], "hub_id": hid, "debug_label": "safe_mode"})
            else:
                acts.append({"type": "MOVE", "drone_id": d["id"], "x": hx, "y": hy, "debug_label": "safe_mode"})
        return acts

    # ------------------------------------------------------------------ fast leg model (planning)
    def leg(self, s, ax, ay, bx, by, r, k):
        key = (s, ax, ay, bx, by, r, (self.t + k) >> 1)
        c = self.lc.get(key)
        if c is not None:
            return c
        dx = bx - ax
        dy = by - ay
        L = hypot(dx, dy)
        if L <= r:
            c = (0, 0.0, 0.0, 0.0)
            self.lc[key] = c
            return c
        W = self.W
        CX, CY = W.cx, W.cy
        k0 = min(k, HZ - 1)
        n = max(1, int((L - r) / (s + 7.5)))
        while n < 90:
            e = min(HZ, k0 + n)
            if hypot(dx - CX[e] + CX[k0], dy - CY[e] + CY[k0]) <= n * s + r:
                break
            n += 1
        T = self.t + k
        xt = 0.0
        xb = 0.0
        pen = 0.0     # score lost to no-fly hits that cannot be avoided on this leg
        dist = L - r
        LL = L * L
        for cx, cy, R, s0, e0 in W.nfz:
            if T + n < s0 or T > e0:
                continue
            u = ((cx - ax) * dx + (cy - ay) * dy) / LL
            u = 0.0 if u < 0.0 else (1.0 if u > 1.0 else u)
            hh = hypot(cx - ax - u * dx, cy - ay - u * dy)
            if hh >= R + 2.0:
                continue
            tu = T + u * n
            hc = math.sqrt(max(0.0, R * R - hh * hh)) / s
            if tu + hc < s0 or tu - hc > e0:
                continue
            db = hypot(cx - bx, cy - by)
            da = hypot(cx - ax, cy - ay)
            if db < R:
                if db + r > R + 2.0:
                    xt += 0.3 * R / s
                elif T + n <= e0:
                    w = e0 + 1 - (T + n)
                    xt += w
                    xb += 0.6 * w
            elif da < R:
                w = 1 + int((R - da) / (0.5 * s))
                if T < s0:
                    w = 0 if T + (R - da) / s < s0 else 1
                xt += 0.5 * w
                xb += 6.0 * w
                pen += 6.25 * w
            else:
                x = self.arc(da, db, L, R + 3.0, (ax - cx) * (bx - cx) + (ay - cy) * (by - cy))
                xt += x / s
                dist += x
        for cx, cy, R in W.storms[min(SH, k + (n >> 1))]:
            u = ((cx - ax) * dx + (cy - ay) * dy) / LL
            u = 0.0 if u < 0.0 else (1.0 if u > 1.0 else u)
            hh = hypot(cx - ax - u * dx, cy - ay - u * dy)
            if hh >= R:
                continue
            half = math.sqrt(R * R - hh * hh)
            chord = min(L, u * L + half) - max(0.0, u * L - half)
            thr_t = chord / s * 0.8
            thr_b = 1.4 * (chord / s + 1.0) * 1.8 * (1.3 + 0.02 * s)
            da = hypot(cx - ax, cy - ay)
            db = hypot(cx - bx, cy - by)
            if da > R + 3.0 and db > R + 3.0:
                x = self.arc(da, db, L, R + 4.0, (ax - cx) * (bx - cx) + (ay - cy) * (by - cy))
                if x / s * 0.15 + x * 0.002 < thr_t * 0.15 + thr_b * 0.02:
                    xt += x / s
                    dist += x
                    continue
            xt += thr_t
            xb += thr_b
        c = (n + int(xt + 0.6), dist, xb, pen)
        self.lc[key] = c
        return c

    @staticmethod
    def arc(da, db, L, R, dot):
        """Extra path length needed to go around a circle instead of through it."""
        if da <= R or db <= R:
            return max(0.0, 0.5 * R)
        ang = math.acos(max(-1.0, min(1.0, dot / (da * db))))
        a = ang - math.acos(R / da) - math.acos(R / db)
        if a <= 0.0:
            return 0.0
        return max(0.0, math.sqrt(da * da - R * R) + math.sqrt(db * db - R * R) + a * R - L)

    # ------------------------------------------------------------------ exact flight simulation
    def fly(self, d, x, y, pay, bx, by, r, k, avoid, side):
        """Forecast a flight using the engine movement rules. Returns (ticks, energy, nfz_hits, x, y, first_cmd, saw_obstacle)."""
        W = self.W
        s = d.s
        fixed = d.base + 0.12 * pay
        nfz = W.nfz
        first = None
        en = 0.0
        hits = 0
        saw = False
        j = 0
        # A drop just inside a zone can be served from outside its edge.
        T0 = self.t + k
        eta = hypot(bx - x, by - y) / s
        for z in nfz:
            db = hypot(bx - z[0], by - z[1])
            if db < z[2] and z[3] <= T0 + eta + 1 and T0 + eta <= z[4] and db + r > z[2] + 2.0 and db > 1e-6:
                q = (z[2] + 1.6) / db
                gap = z[2] + 1.6 - db
                bx, by = z[0] + (bx - z[0]) * q, z[1] + (by - z[1]) * q
                r = max(0.8, min(1.4, r - gap))
                saw = True
                break
        while j < 80:
            dx = bx - x
            dy = by - y
            L = hypot(dx, dy)
            if L <= r:
                break
            kk = min(k + j, HZ - 1)
            T = self.t + k + j
            wx = W.wx[kk]
            wy = W.wy[kk]
            storms = W.storms[min(kk, SH)]
            sp = s
            for c in storms:
                if hypot(x - c[0], y - c[1]) <= c[2]:
                    sp *= 0.55
                    break
            inside = None
            for z in nfz:
                if z[3] <= T <= z[4] and hypot(x - z[0], y - z[1]) <= z[2]:
                    sp *= 0.5
                    inside = z
                    break
            # nearest circle blocking the straight line
            blk = None
            bd = INF
            for z in nfz:
                if T > z[4]:
                    continue
                R = z[2] + 2.5
                u = ((z[0] - x) * dx + (z[1] - y) * dy) / L
                if u <= 0.0:
                    continue
                u = min(u, L)
                hh = hypot(z[0] - x - u * dx / L, z[1] - y - u * dy / L)
                if hh >= R:
                    continue
                hc = math.sqrt(R * R - hh * hh)
                if T + (u + hc) / s + 1 < z[3] or T + (u - hc) / s - 1 > z[4]:
                    continue
                if hypot(bx - z[0], by - z[1]) < R:
                    continue
                if u - hc < bd:
                    bd = u - hc
                    blk = (z[0], z[1], R)
            if avoid:
                for i, c0 in enumerate(storms):
                    near = min(SH, kk + int(hypot(c0[0] - x, c0[1] - y) / s))
                    c = W.storms[near][i]
                    R = c[2] + 5.0
                    if hypot(bx - c[0], by - c[1]) < R or hypot(x - c[0], y - c[1]) < c[2] * 0.8:
                        continue
                    u = ((c[0] - x) * dx + (c[1] - y) * dy) / L
                    if u <= 0.0:
                        continue
                    u = min(u, L)
                    hh = hypot(c[0] - x - u * dx / L, c[1] - y - u * dy / L)
                    if hh >= R:
                        continue
                    a = u - math.sqrt(R * R - hh * hh)
                    if a < bd:
                        bd = a
                        blk = (c[0], c[1], R)
            if inside is not None:
                saw = True
                dc = hypot(x - inside[0], y - inside[1])
                if dc > 1e-6:
                    gx, gy = (x - inside[0]) / dc, (y - inside[1]) / dc
                else:
                    gx, gy = dx / L, dy / L
                if (inside[2] - dc) > sp and hypot(bx - inside[0], by - inside[1]) > inside[2]:
                    gx, gy = gx + dx / L, gy + dy / L
                    q = hypot(gx, gy)
                    if q > 1e-6:
                        gx, gy = gx / q, gy / q
                    else:
                        gx, gy = dx / L, dy / L
                mx, my = gx * sp, gy * sp
            elif blk is not None:
                saw = True
                ex, ey = blk[0] - x, blk[1] - y
                dc = hypot(ex, ey)
                if dc <= blk[2] + 0.01:
                    q = max(dc, 1e-6)
                    gx = -ey / q * side - 0.25 * ex / q
                    gy = ex / q * side - 0.25 * ey / q
                    q = hypot(gx, gy)
                    gx, gy = gx / q, gy / q
                else:
                    a = side * (math.asin(blk[2] / dc) + 0.01)
                    ca, sa = math.cos(a), math.sin(a)
                    gx = (ex * ca - ey * sa) / dc
                    gy = (ex * sa + ey * ca) / dc
                wp = wx * gx + wy * gy
                px, py = wx - wp * gx, wy - wp * gy
                al = math.sqrt(max(1.0, sp * sp - px * px - py * py))
                mx, my = gx * al - px, gy * al - py
            else:
                q = 1.0 - (r - 0.4) / L if r > 0.8 else 1.0
                ex, ey = dx * q, dy * q
                n = max(1, int(hypot(ex, ey) / (s + 7.5)))
                while n < 90:
                    e = min(HZ, kk + n)
                    mx = ex - W.cx[e] + W.cx[kk]
                    my = ey - W.cy[e] + W.cy[kk]
                    if hypot(mx, my) <= (n - 1) * s + sp:
                        break
                    n += 1
            nx, ny, tx, ty = self.advance(x, y, mx, my, sp, wx, wy)
            if inside is None and nfz and self.bad(x, y, nx, ny, T):
                saw = True
                base_ang = math.atan2(my, mx)
                ok = False
                for deg in (20, -20, 40, -40, 60, -60, 85, -85, 110, -110, 140, -140, 180):
                    a = base_ang + side * math.radians(deg)
                    nx, ny, tx, ty = self.advance(x, y, math.cos(a) * sp, math.sin(a) * sp, sp, wx, wy)
                    if not self.bad(x, y, nx, ny, T):
                        ok = True
                        break
                if not ok:
                    nx, ny, tx, ty = x, y, None, None
            if tx is None:
                mult = 1.0
                for c in storms:
                    if hypot(x - c[0], y - c[1]) <= c[2]:
                        mult = 2.4
                en += 0.6 * mult
            else:
                mult = 1.0
                for c in storms:
                    if seg_hits(x, y, nx, ny, c[0], c[1], c[2]):
                        mult = 2.4
                        saw = True
                        break
                en += (fixed + 0.035 * hypot(nx - x, ny - y)) * mult
                for z in nfz:
                    if z[3] <= T <= z[4] and seg_hits(x, y, nx, ny, z[0], z[1], z[2]):
                        en += 6.0
                        hits += 1
                        break
            if j == 0:
                first = (tx, ty)
            x, y = nx, ny
            j += 1
        return j, en, hits, x, y, first, saw

    @staticmethod
    def advance(x, y, mx, my, sp, wx, wy):
        tx = min(1000.0, max(0.0, x + mx))
        ty = min(1000.0, max(0.0, y + my))
        vx, vy = tx - x, ty - y
        q = hypot(vx, vy)
        if q > 1e-6:
            f = min(q, sp) / q
            vx, vy = vx * f, vy * f
        else:
            vx = vy = 0.0
        return min(1000.0, max(0.0, x + vx + wx)), min(1000.0, max(0.0, y + vy + wy)), tx, ty

    def bad(self, x, y, nx, ny, T):
        for z in self.W.nfz:
            if z[3] <= T <= z[4]:
                if seg_hits(x, y, nx, ny, z[0], z[1], z[2] + 0.05):
                    return True
            elif z[3] == T + 1 and hypot(nx - z[0], ny - z[1]) <= z[2] + 0.05:
                return True
        return False

    def best_fly(self, d, x, y, pay, bx, by, r, k):
        a = self.fly(d, x, y, pay, bx, by, r, k, True, 1)
        if not a[6]:
            return a
        best = a
        bc = a[0] * 0.13 + a[1] * 0.025 + a[2] * 7.0
        for av, sd in ((True, -1), (False, 1), (False, -1)):
            c = self.fly(d, x, y, pay, bx, by, r, k, av, sd)
            q = c[0] * 0.13 + c[1] * 0.025 + c[2] * 7.0
            if q < bc - 1e-9:
                best, bc = c, q
        return best

    def chain(self, d, x, y, pay, run, hub, k, terminal=False):
        """Forecast energy of a run of D/S stops followed by a hub. Returns (energy, ticks, hits, first_cmd)."""
        en = 0.0
        hits = 0
        k0 = k
        first = None
        for st in run:
            if st[0] == "D":
                o = self.orders[st[1]]
                f = self.best_fly(d, x, y, pay, o["x"], o["y"], R_DROP, k)
            else:
                z = self.zones[st[1]]
                f = self.best_fly(d, x, y, pay, z["x"], z["y"], d.sensor - 3.0, k)
            if first is None and f[5] is not None:
                first = f[5]
            k += f[0]
            en += f[1]
            hits += f[2]
            x, y = f[3], f[4]
            if st[0] == "D":
                if any(hypot(x-cx, y-cy) <= r+0.01 for cx, cy, r in self.W.storms[min(k, SH)]):
                    en += 0.72
                else:
                    en += 0.3
                k += 1
                pay = max(0.0, pay - o["weight"])
        left = self.W.tmax - self.t - k
        if left <= 0:
            return en, k - k0, hits, first
        hx, hy = self.hubs[hub]
        f = self.best_fly(d, x, y, pay, hx, hy, R_HUB, k)
        # Hovering only replaces an optional final return. Never cancel
        # an intermediate trip to collect cargo or recharge.
        if terminal and left <= 45:
            e, h = self.hover(x, y, k)
            if h == 0 and (f[0] > left or e < f[1]):
                return en + e, k - k0 + left, hits, (first if first is not None else (None, None))
        if first is None:
            first = f[5]
        return en + f[1], k - k0 + f[0], hits + f[2], first

    def hover(self, x, y, k):
        """Exact battery cost and no-fly hits of hovering at (x, y) until the last tick."""
        en = 0.0
        hits = 0
        for j in range(k, self.W.tmax - self.t):
            m = 1.0
            for c in self.W.storms[min(j, SH)]:
                if hypot(x - c[0], y - c[1]) <= c[2] + 2.0:
                    m = 2.4
                    break
            en += 0.6 * m
            for z in self.W.nfz:
                if z[3] <= self.t + j <= z[4] and hypot(x - z[0], y - z[1]) <= z[2]:
                    en += 6.0
                    hits += 1
        return en + 0.1, hits

    # ------------------------------------------------------------------ plan evaluation
    def value(self, o, tdel, tload):
        if tdel > o["expire_tick"] or tdel >= self.W.tmax:
            return -INF
        v = o["v"]
        if o["perishable"]:
            v *= max(0.35, 1.0 - o["decay_rate"] * max(0, tdel - tload))
        if tdel <= o["deadline_tick"]:
            p = v * 700.0
            if o["pw"] > 1.0:
                p += v * 60.0 * (o["deadline_tick"] - tdel) / o["span"]
        else:
            p = v * 225.0
        return p + o["wk"]

    def charge_time(self, hub, tick, need, k):
        c = math.ceil(need / 9.0 - 1e-9)
        if k <= 2:
            c += self.wait.get(hub, 0)
        for a, b in self.W.out[hub]:
            if a <= tick <= b:
                return b + 1 - tick + c
            if tick < a < tick + c:
                return c + b - a + 1
        return c

    def final_hub(self, d, x, y, k):
        key = (d.cls, x, y, k >> 1)
        c = self.fh.get(key)
        if c is None:
            c = self.fh[key] = self._final_hub(d, x, y, k)
        return c

    def _final_hub(self, d, x, y, k):
        s = d.s
        best = None
        bc = INF
        T = self.t + k
        for h in self.hub_ids:
            hx, hy = self.hubs[h]
            m, dist, xb, pen = self.leg(s, x, y, hx, hy, R_HUB, k)
            c = m * d.mu + (m * d.base + 0.035 * dist + xb) * self.ec - self.phi[h] + pen
            for a, b in self.W.out[h]:
                if a <= T + m <= b:
                    c += 0.5 * d.mu * (b + 1 - T - m)
            if c < bc:
                bc = c
                best = (h, m, dist, xb, pen)
        return best, bc

    def evaluate(self, d, stops):
        self.nev += 1
        key = (d.id, tuple(stops))
        v = self.memo.get(key)
        if v is None:
            v = self.memo[key] = self._evaluate(d, stops)
        return v

    def _evaluate(self, d, stops):
        k = 0
        x, y, b, pay = d.x, d.y, d.b, d.pay
        cur = d.hub
        s, base = d.s, d.base
        orders = self.orders
        n = len(stops)
        idx = 0
        pts = 0.0
        used = 0.0
        tload = {}
        t0 = self.t
        tmax = self.W.tmax
        mg, mp = CFG["margin"], CFG["margin_pct"]
        while True:
            kk = k
            loads = ()
            if idx < n and cur is not None:
                st = stops[idx]
                if (st[0] == "L" or st[0] == "C") and st[1] == cur:
                    idx += 1
                    if st[0] == "L":
                        loads = st[2]
                        for oid in loads:
                            pay += orders[oid]["weight"]
                        if pay > d.cap + 1e-6:
                            return -INF
                        kk += 1
            en = 0.0
            drops = []
            j = idx
            pp = pay
            while j < n:
                st = stops[j]
                typ = st[0]
                if typ == "D":
                    o = orders[st[1]]
                    ox, oy = o["x"], o["y"]
                    m, dist, xb, pen = self.leg(s, x, y, ox, oy, R_DROP, kk)
                    pts -= pen
                    en += m * (base + 0.12 * pp) + 0.035 * dist + xb + 0.3
                    kk += m
                    drops.append((o, kk))
                    kk += 1
                    pp -= o["weight"]
                    # Continue from the near edge of the service disk, not its center.
                    if m:
                        factor = min(1.0, (R_DROP - 0.4) / max(1.0, hypot(x - ox, y - oy)))
                        x, y = ox + factor * (x - ox), oy + factor * (y - oy)
                elif typ == "S":
                    z = self.zones[st[1]]
                    m, dist, xb, pen = self.leg(s, x, y, z["x"], z["y"], d.sensor - 3.0, kk)
                    pts -= pen
                    en += m * (base + 0.12 * pp) + 0.035 * dist + xb
                    kk += m
                    drops.append((None, kk, z))
                    if m:
                        f = 1.0 - (d.sensor - 3.0) / max(1.0, hypot(z["x"] - x, z["y"] - y))
                        x, y = x + (z["x"] - x) * f, y + (z["y"] - y) * f
                else:
                    break
                j += 1
            if j < n:
                hub = stops[j][1]
                hx, hy = self.hubs[hub]
                m, dist, xb, pen = self.leg(s, x, y, hx, hy, R_HUB, kk)
            else:
                (hub, m, dist, xb, pen), _ = self.final_hub(d, x, y, kk)
                hx, hy = self.hubs[hub]
            pts -= pen
            e = m * (base + 0.12 * pp) + 0.035 * dist + xb
            left = tmax - t0 - kk
            if j >= n and left <= 45:
                e = min(e, max(0.0, 0.62 * left + 0.2))
            en += e
            need = en * (1.0 + mp) + mg if en > 0.0 else 0.0
            c = 0
            if b < need:
                if cur is None:
                    if b < en + 0.5:
                        return -INF
                elif need > d.bmax:
                    if en + 1.5 > d.bmax:
                        return -INF
                    c = self.charge_time(cur, t0 + k, d.bmax - b, k)
                    b = d.bmax
                else:
                    c = self.charge_time(cur, t0 + k, need - b, k)
                    b = min(d.bmax, b + 9.0 * math.ceil((need - b) / 9.0))
            for oid in loads:
                w = orders[oid]["spawn_tick"] - t0 - k
                if w > c:
                    c = w       # wait at the hub until the order exists
            tl = t0 + k + c
            for oid in loads:
                tload[oid] = tl
            for q in drops:
                o = q[0]
                if o is None:
                    ts = t0 + q[1] + c
                    z = q[2]
                    if ts > z["expire_tick"] or ts > 215 or ts < z["active_tick"]:
                        return -INF
                    pts += z["val"] * min(1.0, (225 - ts) / 60.0)
                    continue
                tx = o["first_loaded_tick"]
                if tx is None:
                    tx = tload.get(o["id"], tl)
                v = self.value(o, t0 + q[1] + c, tx)
                if v == -INF:
                    return -INF
                pts += v
            b -= en
            used += en
            k = kk + c + m
            # The next load begins at the docking point reached on this leg.
            if m:
                factor = min(1.0, (R_HUB - 0.4) / max(1.0, hypot(x - hx, y - hy)))
                x, y = hx + factor * (x - hx), hy + factor * (y - hy)
            cur = hub
            pay = pp
            idx = j
            if j >= n:
                break
        kend = min(k, tmax - t0)
        low = 0.55 - b / d.bmax
        if low > 0.0:
            pts -= self.lowb * low * low
        return pts - d.mu * kend - self.ec * used + self.phi[cur]

    # ------------------------------------------------------------------ plan edits
    def insertions(self, d, stops, o):
        """Yield candidate plans that add order o to this plan."""
        oid, h = o["id"], o["hub_id"]
        n = len(stops)
        drop = ("D", oid)
        if d.hub == h and n and stops[0][0] == "D":
            j = 0
            while j < n and stops[j][0] in "DS":
                j += 1
            for q in range(j + 1):
                yield [("L", h, (oid,))] + stops[:q] + [drop] + stops[q:]
        for i in range(n):
            st = stops[i]
            if st[0] == "L" and st[1] == h and len(st[2]) < 6:
                w = o["weight"]
                for a in st[2]:
                    w += self.orders[a]["weight"]
                if w > d.cap + 1e-6:
                    continue
                head = stops[:i] + [("L", h, st[2] + (oid,))]
                q = i + 1
                while True:
                    yield head + stops[i + 1:q] + [drop] + stops[q:]
                    if q >= n or stops[q][0] == "L":
                        break
                    q += 1
        far = hypot(self.hubs[h][0] - o["x"], self.hubs[h][1] - o["y"]) > 420.0
        for p in range(n + 1):
            if p == n or stops[p][0] in "LC":
                yield stops[:p] + [("L", h, (oid,)), drop] + stops[p:]
                if far:
                    for m in self.hub_ids:
                        if m != h and self.via_ok(h, m, o):
                            yield stops[:p] + [("L", h, (oid,)), ("C", m), drop] + stops[p:]

    def via_ok(self, h, m, o):
        a, b = self.hubs[h], self.hubs[m]
        d0 = hypot(a[0] - o["x"], a[1] - o["y"])
        d1 = hypot(a[0] - b[0], a[1] - b[1])
        d2 = hypot(b[0] - o["x"], b[1] - o["y"])
        return d1 + d2 < 1.3 * d0 and d1 > 100.0 and d2 > 60.0

    def best_insert(self, d, stops, base, o):
        if o["weight"] > d.cap + 1e-6 or self.ban.get((d.id, o["id"]), -1) > self.t:
            return -INF, None
        bs, bp = -INF, None
        for p in self.insertions(d, stops, o):
            v = self.evaluate(d, p)
            if v > bs:
                bs, bp = v, p
        return bs - base, bp

    @staticmethod
    def without(stops, gone):
        out = []
        for st in stops:
            if st[0] == "D":
                if st[1] in gone:
                    continue
            elif st[0] == "L":
                keep = tuple(a for a in st[2] if a not in gone)
                if not keep:
                    continue
                if len(keep) != len(st[2]):
                    st = ("L", st[1], keep)
            out.append(st)
        while out and out[-1][0] == "C":
            out.pop()
        return out

    def clean(self, d, stops):
        """Drop stops that no longer make sense and make sure all cargo has a delivery stop."""
        cargo = set(d.cargo)
        out = []
        loaded = set(cargo)
        for st in stops:
            if st[0] == "L":
                keep = tuple(a for a in st[2] if a in self.orders and self.orders[a]["status"] == "AVAILABLE"
                             and self.orders[a]["hub_id"] == st[1] and a not in loaded)
                if keep:
                    out.append(("L", st[1], keep))
                    loaded.update(keep)
            elif st[0] == "D":
                if st[1] in loaded and st[1] in self.orders:
                    out.append(st)
                    loaded.discard(st[1])
            elif st[0] == "S":
                if st[1] in self.zones:
                    out.append(st)
            else:
                out.append(st)
        while out and out[-1][0] == "C":
            out.pop()
        have = {st[1] for st in out if st[0] == "D"}
        for oid in d.cargo:
            if oid not in have and oid in self.orders:
                best, bv = None, -INF
                for q in range(len(out) + 1):
                    p = out[:q] + [("D", oid)] + out[q:]
                    v = self.evaluate(d, p)
                    if v > bv:
                        best, bv = p, v
                out = best if best is not None else [("D", oid)] + out
        return out

    # ------------------------------------------------------------------ planner
    def recreate(self, plans, score, pool, noise):
        """Greedy best-insertion of the pool into the plans (updates in place)."""
        table = {}
        for o in pool:
            row = {}
            for d in self.active:
                g, p = self.best_insert(d, plans[d.id], score[d.id], o)
                if p is not None and g > 1e-6:
                    row[d.id] = (g, p)
            if row:
                table[o["id"]] = row
        while table:
            bk = None
            for oid, row in table.items():
                top = INF
                second = 0.0
                bd = None
                for did, (g, _) in row.items():
                    if bd is None or g > top:
                        if bd is not None:
                            second = max(second, top)
                        top, bd = g, did
                    elif g > second:
                        second = g
                key = top + 0.35 * (top - second)
                if noise:
                    key *= 1.0 + noise * self.rng.random()
                if bk is None or key > bk[0]:
                    bk = (key, oid, bd)
            _, oid, did = bk
            g, p = table.pop(oid)[did]
            plans[did] = p
            score[did] += g
            d = self.byid[did]
            for a in list(table):
                g, p = self.best_insert(d, plans[did], score[did], self.orders[a])
                if p is not None and g > 1e-6:
                    table[a][did] = (g, p)
                else:
                    table[a].pop(did, None)
                    if not table[a]:
                        del table[a]

    def optimise(self):
        plans, score = {}, {}
        for d in self.active:
            p = self.clean(d, self.plans.get(d.id, []))
            v = self.evaluate(d, p)
            if v == -INF:
                p = self.repair(d, p)
                v = self.evaluate(d, p)
                if v == -INF:
                    v = -50.0
            plans[d.id], score[d.id] = p, v
        assigned = {a for p in plans.values() for st in p if st[0] == "D" for a in (st[1],)}
        free = [o for oid, o in self.orders.items() if oid not in assigned and o["status"] == "AVAILABLE"
                and o["expire_tick"] > self.t + 3]
        free.sort(key=lambda o: (-o["v"], o["id"]))
        self.nev = 0
        # Orders nobody could use a moment ago are re-checked every few ticks, not every tick.
        pool = [o for o in free if self.retry.get(o["id"], 0) <= self.t][:40]
        self.recreate(plans, score, pool, 0.0)
        used = {st[1] for p in plans.values() for st in p if st[0] == "D"}
        gap = int(CFG["retry"])
        for o in pool:
            if o["id"] not in used:
                self.retry[o["id"]] = self.t + (1 if o["pw"] > 3.0 else gap)
        self.add_scans(plans, score)
        cap = CFG["evals"]
        rng = self.rng
        guard = 0
        while self.nev < cap and guard < 60:
            guard += 1
            where = {}
            for did, p in plans.items():
                for st in p:
                    if st[0] == "L":
                        for a in st[2]:
                            where[a] = did
            if not where:
                break
            ids = sorted(where)
            seed = self.orders[ids[rng.randrange(len(ids))]]
            kq = 1 + rng.randrange(int(CFG["ruin"]) + 1)
            ids.sort(key=lambda a: (hypot(self.orders[a]["x"] - seed["x"], self.orders[a]["y"] - seed["y"])
                                    + (0.0 if self.orders[a]["hub_id"] == seed["hub_id"] else 150.0) + 120.0 * rng.random(), a))
            gone = set(ids[:kq])
            np, ns = dict(plans), dict(score)
            for did in sorted({where[a] for a in gone}):
                np[did] = self.without(plans[did], gone)
                v = self.evaluate(self.byid[did], np[did])
                ns[did] = v if v > -INF else -50.0
            assigned = {st[1] for p in np.values() for st in p if st[0] == "D"}
            pool = [self.orders[a] for a in sorted(gone)]
            rest = [o for o in free if o["id"] not in assigned and o["id"] not in gone]
            if rest:
                pool += [rest[rng.randrange(len(rest))] for _ in range(1)]
            self.recreate(np, ns, pool, 0.25)
            if sum(ns.values()) > sum(score.values()) + 1e-7:
                plans, score = np, ns
        self.plans = plans
        self.score = score

    def add_scans(self, plans, score):
        planned = {st[1] for p in plans.values() for st in p if st[0] == "S"}
        for zid in sorted(self.zones):
            if zid in planned:
                continue
            best = (1e-6, None, None)
            for d in self.active:
                p = plans[d.id]
                for q in range(len(p) + 1):
                    if q and p[q - 1][0] == "L" and q < len(p) and p[q][0] == "C":
                        continue
                    np = p[:q] + [("S", zid)] + p[q:]
                    v = self.evaluate(d, np)
                    if v - score[d.id] > best[0]:
                        best = (v - score[d.id], d.id, np)
            if best[1] is not None:
                plans[best[1]] = best[2]
                score[best[1]] += best[0]

    def repair(self, d, p):
        """Plan became infeasible: shed not-yet-loaded work, then scans, then insert a charging stop."""
        cargo = set(d.cargo)
        q = [st for st in p if st[0] == "D" and st[1] in cargo]
        if self.evaluate(d, q) > -INF:
            return q
        # The coarse leg estimate can incorrectly divert an aircraft carrying
        # a heavy parcel. Check the lighter return trip before giving up.
        if q and d.hub is None:
            option = self.safe_delivery(d, q)
            if option:
                self.rescue.add(d.id)
                return q
        best, bv = None, -INF
        for i in range(len(q) + 1):
            for h in self.hub_ids:
                c = q[:i] + [("C", h)] + q[i:]
                v = self.evaluate(d, c)
                if v > bv:
                    best, bv = c, v
        if best is not None:
            return best
        # some cargo can no longer make it: keep the orders that still can
        for drop in q:
            c = [st for st in q if st != drop]
            if self.evaluate(d, c) > -INF:
                return c
        return []

    # ------------------------------------------------------------------ per tick
    def run_tick(self, state):
        self.t = t = state["tick"]
        self.W = W = World(self.mem, state)
        if W.sig != self.sig or len(self.lc) > 60000:
            self.lc = {}
            self.sig = W.sig
        # order book
        for o in state["orders"]:
            if o["id"] not in self.seen:
                self.seen[o["id"]] = o["base_reward"] * PW.get(o["priority"], 1.0)
                self.demand[o["origin_hub_id"]] += 1.0
        frac = min(1.0, max(0.05, (t + 10) / 214.0))
        w = min(1.0, t / 90.0)
        total = w * max(20000.0, sum(self.seen.values()) / frac) + (1.0 - w) * 46000.0
        self.orders = {}
        for o in state["orders"]:
            o["pw"] = PW.get(o["priority"], 1.0)
            o["v"] = o["base_reward"] * o["pw"] / total
            o["span"] = max(1, o["deadline_tick"] - o["spawn_tick"])
            hx, hy = self.hubs[o["origin_hub_id"]]
            o["wk"] = CFG["work"] * (o["weight"] + 2.0) * hypot(hx - o["x"], hy - o["y"])
            self.orders[o["id"]] = o
        self.zones = {}
        for z in state["recon_zones"]:
            z["val"] = CFG["scan"] * z["hidden_order_count"]
            self.zones[z["id"]] = z
        # drones
        self.active, self.byid = [], {}
        for q in state["drones"]:
            if q["crashed"]:
                self.plans.pop(q["id"], None)
                continue
            d = Drone()
            d.id, d.cls, d.x, d.y, d.b = q["id"], q["drone_class"], q["x"], q["y"], q["battery"]
            d.cargo = [a for a in q["cargo"] if a in self.orders]
            d.pay = q["payload_weight"]
            d.s, d.cap, d.bmax, d.sensor = q["max_speed"], q["max_payload"], q["max_battery"], q["sensor_radius"]
            d.base = DRONE_SPECS[d.cls]["base_drain"]
            d.hub = None
            for h in self.hub_ids:
                if hypot(self.hubs[h][0] - d.x, self.hubs[h][1] - d.y) <= 24.99:
                    d.hub = h
                    break
            self.active.append(d)
            self.byid[d.id] = d
        if not self.active:
            return []
        fade = min(1.0, max(0.0, (W.tmax - 12 - t) / CFG["fade"]))
        spare = {}
        for d in self.active:
            if d.hub is not None and not self.plans.get(d.id):
                spare[d.cls] = spare.get(d.cls, 0) + 1
        for d in self.active:
            d.mu = CFG["mu"] * fade * CFG[{"SCOUT": "mus", "RUNNER": "mur", "HEAVY": "muh"}[d.cls]]
            d.mu /= 1.0 + CFG["idle"] * spare.get(d.cls, 0)
        self.lowb = CFG["lowb"] * fade
        self.ec = CFG["ecost"] * (0.45 + 0.55 * fade)
        # hub attraction: demand share minus drones already there or heading there
        tot = sum(self.demand.values())
        cnt = {h: 0.0 for h in self.hub_ids}
        for d in self.active:
            p = self.plans.get(d.id) or []
            tgt = d.hub
            for st in p:
                if st[0] in "LC":
                    tgt = st[1]
            if tgt is not None:
                cnt[tgt] += 1.0
        nd = float(len(self.active))
        self.phi = {h: CFG["phi"] * fade * max(-1.0, min(1.0, 2.0 * (self.demand[h] / tot - cnt[h] / nd))) for h in self.hub_ids}
        self.wait = {}
        for h in self.hub_ids:
            lows = sum(1 for d in self.active if d.hub == h and d.b < 0.6 * d.bmax)
            self.wait[h] = max(0, lows - self.pads[h])
        self.nev = 0
        self.rescue = set()
        self.memo = {}
        self.fh = {}
        self.optimise()
        return self.execute()

    # ------------------------------------------------------------------ executor
    def segment(self, stops):
        """Split off the leading D/S run and return (run, next_hub_or_None)."""
        run = []
        for st in stops:
            if st[0] in "LC":
                return run, st[1]
            run.append(st)
        return run, None

    def end_point(self, d, run):
        x, y = d.x, d.y
        for st in run:
            if st[0] == "D":
                x, y = self.orders[st[1]]["x"], self.orders[st[1]]["y"]
            else:
                x, y = self.zones[st[1]]["x"], self.zones[st[1]]["y"]
        return x, y

    def execute(self):
        acts = []
        want = {h: [] for h in self.hub_ids}
        for d in self.active:
            a = self.act(d, want)
            if a is not None:
                acts.append(a)
        # Pads go to drones that need power for a planned trip first, then to idle top-ups.
        for h, req in want.items():
            req.sort(key=lambda q: (q[0], q[1], q[2].id))
            on = self.W.powered(h, self.t)
            for i, (pr, _, d, label) in enumerate(req):
                if on and i < self.pads[h]:
                    acts.append({"type": "CHARGE", "drone_id": d.id, "hub_id": h, "debug_label": label})
                else:
                    acts.append({"type": "IDLE", "drone_id": d.id, "debug_label": "wait_pad" if on else "no_power"})
        for a in acts:
            if a["type"] == "MOVE":
                self.align_arrival(self.byid[a["drone_id"]], a)
        if self.W.nfz:
            for i, action in enumerate(acts):
                d = self.byid[action["drone_id"]]
                if d.hub is None or action["type"] == "MOVE":
                    acts[i] = self.escape_warning(d, action)
        return acts

    def align_arrival(self, d, action):
        """Choose a reachable service point with a shorter next leg, at the same arrival tick."""
        stops = self.plans[d.id]
        if len(stops) < 2 or d.b < 15.0:
            return
        st, nxt = stops[:2]
        if st[0] == "D":
            o = self.orders[st[1]]
            x, y, r = o["x"], o["y"], R_DROP
            off = 2
        elif st[0] == "L":
            x, y = self.hubs[st[1]]
            r = R_HUB
            off = 2
        else:
            return
        if nxt[0] == "D":
            o = self.orders[nxt[1]]
            bx, by, rad = o["x"], o["y"], R_DROP
        elif nxt[0] in "LC":
            bx, by = self.hubs[nxt[1]]
            rad = R_HUB
            off = 1 if nxt[0] == "C" else off
        else:
            return
        if hypot(x-d.x, y-d.y) > r + d.s + 14:
            return
        W = self.W
        wx, wy = W.wx[0], W.wy[0]
        if any(hypot(d.x-cx,d.y-cy) <= cr + 1.0 for cx,cy,cr in W.storms[0]):
            return
        if any(a <= self.t+1 <= b+1 and hypot(x-cx,y-cy) <= cr+r+d.s+14
               for cx,cy,cr,a,b in W.nfz):
            return
        px, py, _, _ = self.advance(d.x, d.y, action["x"]-d.x, action["y"]-d.y, d.s, wx, wy)
        if hypot(x-px,y-py) > r:
            return
        def cost(ax, ay):
            # Ticks dominate, with distance breaking ties at the same ETA.
            dist = hypot(bx-ax,by-ay)
            n = 0
            while n < 65 and hypot(bx-ax-W.cx[off+n]+W.cx[off],by-ay-W.cy[off+n]+W.cy[off]) > d.s*n+rad:
                n += 1
            return n * 90.0 + dist + 0.85*hypot(ax-d.x,ay-d.y)
        best = cost(px,py)
        for dx, dy in DIRECTIONS:
            ax, ay = x + dx*r, y + dy*r
            if not (0 <= ax <= 1000 and 0 <= ay <= 1000 and 0 <= ax-wx <= 1000 and 0 <= ay-wy <= 1000):
                continue
            if hypot(ax-d.x-wx, ay-d.y-wy) > d.s - .005:
                continue
            val = cost(ax,ay)
            if val + 0.5 < best and not any(seg_hits(d.x,d.y,ax,ay,cx,cy,cr+1) for cx,cy,cr in W.storms[0]):
                if any(hypot(ax-cx,ay-cy) <= cr+3 for cx,cy,cr in W.storms[1]):
                    continue
                action["x"], action["y"] = ax - wx, ay - wy
                best = val

    def escape_warning(self, d, action):
        """Do not spend the last escape tick servicing cargo inside a warning circle."""
        W = self.W
        for cx, cy, radius, start, end in W.nfz:
            remaining = start - self.t - 1
            if remaining < 0 or remaining > 10:
                continue
            wx, wy = W.wx[0], W.wy[0]
            sp = d.s
            if any(hypot(d.x-x, d.y-y) <= r for x,y,r in W.storms[0]):
                sp *= 0.55
            if action["type"] == "MOVE":
                px, py, _, _ = self.advance(d.x,d.y,action["x"]-d.x,action["y"]-d.y,sp,wx,wy)
            else:
                px, py = d.x, d.y
            if hypot(px-cx,py-cy) > radius+0.1:
                continue
            # Integrate drift and projected escape speed. Keep a buffer for
            # a delivery tick or a moving storm before activation.
            ax, ay = px-cx + W.cx[remaining+1]-wx, py-cy + W.cy[remaining+1]-wy
            if hypot(ax,ay) + remaining * sp > radius + 0.1 + 0.35*sp:
                continue
            if any(hypot(px-x,py-y) <= 24.9 for x,y in self.hubs.values()):
                continue
            theta = math.atan2(d.y-cy + W.cy[remaining+1], d.x-cx + W.cx[remaining+1])
            best = None
            for offset in (0, 0.4, -0.4, 0.8, -0.8, 1.5, -1.5, 2.2, -2.2, math.pi):
                a = theta + offset
                x, y, tx, ty = self.advance(d.x,d.y,sp*math.cos(a),sp*math.sin(a),sp,wx,wy)
                if self.bad(d.x,d.y,x,y,self.t):
                    continue
                clear = hypot(x-cx+W.cx[remaining+1]-wx,y-cy+W.cy[remaining+1]-wy)
                if best is None or clear > best[0]:
                    best = clear, tx, ty
            if best and best[0] > hypot(ax,ay) + 0.1:
                self.cleared.pop(d.id,None)
                return {"type": "MOVE", "drone_id": d.id, "x": best[1], "y": best[2],
                        "debug_label": "clear warning"}
        return action

    def act(self, d, want):
        stops = self.plans[d.id]
        # Route repair can remove a stop that was just reached. Drop the
        # cargo before carrying its weight all the way back through a storm.
        if d.cargo and (not stops or stops[0][0] != "D"):
            nearby = [self.orders[a] for a in d.cargo
                      if hypot(self.orders[a]["x"]-d.x, self.orders[a]["y"]-d.y) <= 19.99]
            if nearby:
                o = min(nearby, key=lambda a: (a["deadline_tick"], -a["v"], a["id"]))
                return {"type": "DELIVER", "drone_id": d.id, "order_id": o["id"],
                        "debug_label": "drop on recovery"}
        while stops and stops[0][0] == "C" and d.hub == stops[0][1]:
            run, nxt = self.segment(stops[1:])
            need = self.need(d, d.pay, run, nxt, 0)
            if d.b < need and d.b < d.bmax - 0.01:
                want[d.hub].append((0, self.urgency(run), d, f"charge {int(d.b)}/{int(min(need, d.bmax))}"))
                return None
            stops = self.plans[d.id] = stops[1:]
        if stops and stops[0][0] == "D":
            o = self.orders[stops[0][1]]
            if hypot(o["x"] - d.x, o["y"] - d.y) <= 19.99:
                return {"type": "DELIVER", "drone_id": d.id, "order_id": o["id"], "debug_label": f"deliver {o['priority'][:4]} {o['id']}"}
        if d.hub is not None:
            if stops and self.grounded(d, stops):
                want[d.hub].append((1, d.b / d.bmax, d, "grounded by NFZ"))
                return None
            if not stops:
                if d.b < d.bmax - 0.01:
                    want[d.hub].append((1, d.b / d.bmax, d, "top_up"))
                    return None
                return {"type": "IDLE", "drone_id": d.id, "debug_label": "ready"}
            st = stops[0]
            if st[0] == "L" and st[1] == d.hub:
                if any(self.orders[a]["spawn_tick"] > self.t for a in st[2]):
                    want[d.hub].append((1, d.b / d.bmax, d, "await"))
                    return None
                pay = d.pay + sum(self.orders[a]["weight"] for a in st[2])
                run, nxt = self.segment(stops[1:])
                need = self.need(d, pay, run, nxt, 1)
                if d.b >= need:
                    # An uncommitted aircraft can take a better batch on the next tick.
                    if (not d.cargo and len(st[2]) == 1 and len(stops) == 2
                            and run and run[0][0] == "D" and self.t < self.W.tmax - 40):
                        o = self.orders[st[2][0]]
                        if (o["pw"] < 4 and self.t - o["spawn_tick"] < CFG["batch_window"]
                                and o["deadline_tick"] - self.t > 8 + hypot(o["x"] - d.x, o["y"] - d.y) / d.s):
                            if d.b >= d.bmax - 0.01:
                                return {"type": "IDLE", "drone_id": d.id, "debug_label": "batch window"}
                            want[d.hub].append((1, d.b / d.bmax, d, "batch window"))
                            return None
                    return {"type": "LOAD", "drone_id": d.id, "hub_id": d.hub, "order_ids": list(st[2]), "debug_label": f"load {len(st[2])}: {st[2][0]}"}
                if d.b >= d.bmax - 0.01:
                    for a in st[2]:
                        self.ban[(d.id, a)] = self.t + 12
                    self.plans[d.id] = self.without(stops, set(st[2]))
                    return {"type": "IDLE", "drone_id": d.id, "debug_label": "too_far"}
                want[d.hub].append((0, self.urgency(run), d, f"charge {int(d.b)}/{int(min(need, d.bmax))}"))
                return None
            run, nxt = self.segment(stops)
            need = self.need(d, d.pay, run, nxt, 0)
            if d.b < need and d.b < d.bmax - 0.01:
                want[d.hub].append((0, self.urgency(run), d, f"charge {int(d.b)}/{int(min(need, d.bmax))}"))
                return None
        return self.move(d, stops)

    def grounded(self, d, stops):
        """True when the hub sits inside an active no-fly zone and leaving costs more than the plan earns."""
        pen = 0.0
        for z in self.W.nfz:
            gap = z[2] - hypot(d.x - z[0], d.y - z[1])
            if gap >= 0.0 and z[3] <= self.t <= z[4]:
                slow = 0.5 * d.s - 0.7 * hypot(self.W.wx[0], self.W.wy[0])
                pen = max(pen, 6.25 * (1 + int(gap / max(3.0, slow))))
        if pen == 0.0:
            return False
        gain = 0.0
        for st in stops:
            if st[0] == "D":
                o = self.orders[st[1]]
                gain += o["v"] * (700.0 if self.t + 8 < o["deadline_tick"] else 225.0)
        return gain < pen

    def urgency(self, run):
        v = 0.0
        for st in run:
            if st[0] == "D":
                o = self.orders[st[1]]
                v -= o["v"] / max(3.0, o["deadline_tick"] - self.t)
        return v

    def need(self, d, pay, run, nxt, k):
        terminal = nxt is None
        if terminal:
            x, y = self.end_point(d, run)
            nxt = self.final_hub(d, x, y, k)[0][0]
        en = self.chain(d, d.x, d.y, pay, run, nxt, k, terminal)[0]
        return min(d.bmax if en + 1.5 <= d.bmax else INF, en * (1.0 + CFG["margin_pct"]) + CFG["margin"])

    def safe_delivery(self, d, run):
        """Check unloading in flight followed by any safe dock or terminal hover."""
        if not run or any(st[0] != "D" for st in run):
            return None
        x, y, k, pay, energy = d.x, d.y, 0, d.pay, 0.0
        first = None
        for _, oid in run:
            o = self.orders[oid]
            m, e, hits, x, y, cmd, _ = self.best_fly(d, x, y, pay, o["x"], o["y"], R_DROP, k)
            k += m
            if hits or self.t + k > o["expire_tick"] or self.t + k >= self.W.tmax:
                return None
            if hypot(o["x"]-x, o["y"]-y) > 19.99:
                return None
            if any(a <= self.t + k <= b and hypot(x - cx, y - cy) <= r + 0.1
                   for cx, cy, r, a, b in self.W.nfz):
                return None
            energy += e + 0.72
            if energy + 1.0 > d.b:
                return None
            if first is None:
                first = cmd
            k += 1
            pay -= o["weight"]
        if first is None or first[0] is None:
            return None
        if self.W.tmax - self.t - k <= 35:
            e, hits = self.hover(x, y, k)
            if not hits and e + energy + 1.5 <= d.b:
                return first
        for hx, hy in self.hubs.values():
            m, e, hits, fx, fy, _, _ = self.best_fly(d, x, y, pay, hx, hy, R_HUB, k)
            if not hits and e + energy + 1.5 <= d.b and hypot(fx-hx, fy-hy) < 24.99:
                return first
        return None

    def move(self, d, stops):
        run, nxt = self.segment(stops)
        if d.id in self.rescue and run and run[0][0] == "D":
            cmd = self.safe_delivery(d, run)
            if cmd:
                return {"type": "MOVE", "drone_id": d.id, "x": cmd[0], "y": cmd[1], "debug_label": "light return"}
        last = self.cleared.get(d.id)
        if last is not None and last[0] == run and last[1] == nxt and last[2] == self.W.sig and run and last[3] == self.t - 1:
            # Reuse a clearance only if both route and visible forecast agree.
            tgt = self.orders[run[0][1]] if run[0][0] == "D" else self.zones[run[0][1]]
            r = R_DROP if run[0][0] == "D" else d.sensor - 3.0
            cmd = self.best_fly(d, d.x, d.y, d.pay, tgt["x"], tgt["y"], r, 0)[5]
            if cmd is not None and cmd[0] is not None:
                self.cleared[d.id] = (run, nxt, self.W.sig, self.t)
                return {"type": "MOVE", "drone_id": d.id, "x": cmd[0], "y": cmd[1], "debug_label": f"{'to' if run[0][0] == 'D' else 'scan'} {run[0][1]}"}
        self.cleared.pop(d.id, None)
        asked = nxt
        if nxt is None:
            x, y = self.end_point(d, run)
            nxt = self.final_hub(d, x, y, 0)[0][0]
        en, _, hits, cmd = self.chain(d, d.x, d.y, d.pay, run, nxt, 0, asked is None)
        if d.b >= en + 1.5:
            self.cleared[d.id] = (run, asked, self.W.sig, self.t)
        label = f"to {run[0][1]}" if run else f"to {nxt}"
        if run and run[0][0] == "S":
            label = f"scan {run[0][1]}"
        if d.hub is None and d.b < en + 0.4:
            if run and d.cargo:
                alternative = self.safe_delivery(d, run)
                if alternative:
                    return {"type": "MOVE", "drone_id": d.id, "x": alternative[0],
                            "y": alternative[1], "debug_label": "light return"}
            # cannot finish the segment: divert to the hub that leaves the most battery
            best = None
            for h in self.hub_ids:
                e, _, _, c = self.chain(d, d.x, d.y, d.pay, [], h, 0)
                if best is None or e < best[0]:
                    best = (e, h, c)
            if best[0] < en:
                self.plans[d.id] = [("C", best[1])] + [st for st in stops if st[0] != "C"]
                cmd, label = best[2], f"divert {best[1]}"
        if cmd is None or cmd[0] is None:
            return {"type": "IDLE", "drone_id": d.id, "debug_label": "hold"}
        return {"type": "MOVE", "drone_id": d.id, "x": cmd[0], "y": cmd[1], "debug_label": label}
