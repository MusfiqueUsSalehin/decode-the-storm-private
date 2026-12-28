"""Compare CFG variants on one shared pool: py dev/sweep.py SPLIT "k=v k=v" "k=v" ...   ("" = defaults)
Prints the 0.7*avg+0.3*min score per split and safety totals."""
import sys, time, json, hashlib
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
sys.path.insert(0, __file__.rsplit("sweep.py", 1)[0])
import evalbot as E

if __name__ == "__main__":
    split, variants = sys.argv[1], [a for a in sys.argv[2:] if a != "-g"]
    bot = str(E.ROOT / "bot.py"); fs = [str(p) for s in split.split("+") for p in E.files(s)]
    t = time.time()
    cf = Path(__file__).with_name(".cache.json"); cache = json.loads(cf.read_text()) if cf.exists() else {}
    h = hashlib.sha256(Path(bot).read_bytes()).hexdigest()[:16]
    ck = lambda v, f: h + "|" + " ".join(sorted(v.split())) + "|" + Path(f).stem + "|" + str(int(Path(f).stat().st_mtime))
    with ProcessPoolExecutor(E.WORKERS) as ex:
        futs = []
        for v in variants:
            cfg = {k: float(x) for k, x in (q.split("=") for q in v.split())}
            futs.append((v, [cache[ck(v, f)] if ck(v, f) in cache else ex.submit(E.one, (bot, f, cfg)) for f in fs]))
        base = None
        for v, fl in futs:
            r = [f if isinstance(f, list) else list(f.result()) for f in fl]
            cache.update({ck(v, f): x for f, x in zip(fs, r)}); cf.write_text(json.dumps(cache))
            sc = [x[1] for x in r]
            bad = [x for x in r if "error" in x[2]]
            ok = [x[2] for x in r if "error" not in x[2]]
            pub = [x[1] for x in r if x[0].startswith("pub")]; oth = [x[1] for x in r if not x[0].startswith("pub")]
            base = base or sc
            d = [a - b for a, b in zip(sc, base)]; m = sum(d) / len(d); sd = (sum((q - m) ** 2 for q in d) / max(1, len(d) - 1) / len(d)) ** .5
            print(f"{v or 'default':<44} agg {E.agg(sc):6.1f} avg {sum(sc)/len(sc):6.1f} min {min(sc):6.1f} | pub {E.agg(pub):6.1f} oth {E.agg(oth):6.1f} | d {m:+5.1f}±{sd:.1f} | cr{sum(i['s']['crashed_drones'] for i in ok)} nfz{sum(i['s']['nfz_violations'] for i in ok)} inv{sum(i['s']['invalid_actions'] for i in ok)} err{sum(i['err'] for i in ok)} fail{len(bad)} cpu{max(i['cpu'] for i in ok):.1f}", flush=True)
            if "-g" in sys.argv:
                g = {}
                for x in r: g.setdefault(x[0].split("_")[1] if not x[0].startswith("pub") else "PUB", []).append(x[1])
                print("      " + "  ".join(f"{k} {sum(q)/len(q):.0f}" for k, q in sorted(g.items())))
            for b in bad[:1]: print(b[0], b[2]["error"][-500:])
    print(f"wall {time.time()-t:.0f}s")
