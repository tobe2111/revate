import sys, json
sys.path.insert(0, __import__("os").path.dirname(__file__))
import simulate as S
# 인자: 공통설정json A설정json B설정json fair(0/1) 시드시작 시드끝 출력파일
base, a, b = (json.loads(x) for x in sys.argv[1:4])
base["fair_start"] = sys.argv[4] == "1"
seeds = range(int(sys.argv[5]), int(sys.argv[6]))
out = {}
for name, mk in (("m1", {"elasticity": 0.8, "visible_ranks": 10}), ("m2", {"elasticity": 1.6, "visible_ranks": 5})):
    S.MARKET.update(mk)
    d = []
    for sd in seeds:
        r = []
        for cfg in (a, b):
            S.ABLATE.clear(); S.ABLATE.update({**base, **cfg})
            r.append(S.run(sd, "ours")["profit"])
        d.append(r[1] - r[0])
    out[name] = d
json.dump(out, open(sys.argv[7], "w"))
