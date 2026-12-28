import cProfile, pstats, sys
sys.path.insert(0, __file__.rsplit("prof.py", 1)[0])
import evalbot as E
p = cProfile.Profile(); p.enable()
E.one((str(E.ROOT / "bot.py"), str(E.files("pub")[1]), {"evals": 300.0}))
p.disable(); pstats.Stats(p).sort_stats("tottime").print_stats(16)
