"""Write extra maps with seeds never used for tuning. py dev/make_fresh.py 201 202 203"""
import sys, json
sys.path.insert(0, __file__.rsplit("make_fresh.py", 1)[0])
import gen_maps as G
for a in G.ARCH:
    for s in map(int, sys.argv[1:]):
        (G.OUT / f"fresh_{a}_{s}.json").write_text(json.dumps(G.make(a, s)), encoding="utf-8")
