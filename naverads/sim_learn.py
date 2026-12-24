"""업체 간 학습(홈페이지 shadowScore → shadowLearning)이 제대로 배우는지. 가상 계정만, 실제 고객 자료 없음.
1) score: 광고를 바꾸지 않고 둔 계정에서 판단을 기록하고 4주 뒤 채점 → 채점 결과가 진짜 정답(시장이 아는 최적 입찰가)과 맞나
2) adj: 학습이 움직일 수 있는 폭(증액 문턱 −0.05/+0.1 · 감액 문턱 ±0.05)을 실제로 넣으면 이익이 얼마나 달라지나
실행: python3 naverads/sim_learn.py score|adj <시드 시작> <시드 끝>"""
import datetime as dt
import math
import random
import statistics as st
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sim_gate import LT, MARKETS  # noqa: E402

ACCOUNTS = {"보통·관리안됨": {}, "보통·잘관리됨": {"fair_start": True}, "흩어짐·관리안됨": {**LT}, "흩어짐·잘관리됨": {**LT, "fair_start": True}}
BASE = {"upRatio": 1.3, "downRatio": 0.7, "step": 0.2}
ADJ = {"증액 +0.1": {"upRatio": 1.4}, "증액 −0.05": {"upRatio": 1.25}, "감액 −0.05": {"downRatio": 0.65}, "감액 +0.05": {"downRatio": 0.75}}


def shadow_score(op, it):                    # 홈페이지 ads.js shadowScore 와 같은 규칙
    if it is None:
        return None
    if op == "off":
        return it["profit"] <= 0
    if op == "bid_up":
        return it["profit"] > 0
    return it["verdict"] in ("감액", "중단 검토") or it["profit"] <= 0


def score_one(job):
    acc, mk, seed = job
    import collect
    import simulate as S
    from analyze import Settings
    S.MARKET.update(MARKETS[mk])
    S.ABLATE.clear()
    S.ABLATE.update(ACCOUNTS[acc])
    S.GW.clear(), S.HW.clear()
    kws = S.make_market(random.Random(seed))
    if S.ABLATE.get("fair_start"):
        fr = random.Random(seed * 31 + 5)
        for k in kws:
            k.bid = max(70, round((k.best_bid() or 70) * fr.uniform(0.8, 1.25) / 10) * 10)
    r, reps = random.Random(seed * 7 + 1), []
    for i in range(70):
        S.simulate_day(kws, S.START + dt.timedelta(days=i), r)
        if i in (41, 69):
            nxt = S.START + dt.timedelta(days=i + 1)
            reps.append(collect.build_report(S.SimAPI(kws, nxt, random.Random(seed * 13 + i)), {"id": "0", "name": "s"},
                                             Settings.from_dict({"margin": S.MARGIN * 100}), nxt, use_ai=False))
    by, later, out = {k.id: k for k in kws}, {i["id"]: i for i in reps[1]["items"]}, []
    for it in reps[0]["items"]:
        k = by.get(it["id"])
        if not k:
            continue
        best, sb = k.best_bid(), it.get("suggestedBid") or 0
        truth = {"off": best == 0, "bid_up": best > k.bid, "bid_down": best < k.bid}
        op = "off" if it["verdict"] == "중단 검토" else "bid_up" if it["verdict"] == "증액" and sb > k.bid else "bid_down" if it["verdict"] == "감액" and 0 < sb < k.bid else ""
        for o in ("off", "bid_up", "bid_down"):          # 판정한 것(op)과, 견줄 전체 키워드(any)
            got = shadow_score(o, later.get(it["id"]))
            if got is not None:
                out.append((o, op == o, got, truth[o]))
    return acc, out


def adj_one(job):
    acc, mk, seed = job
    import simulate as S
    S.MARKET.update(MARKETS[mk])
    out = []
    for t in ({}, *ADJ.values()):
        S.ABLATE.clear()
        S.ABLATE.update({**ACCOUNTS[acc], "conf": {"tuning": {**BASE, **t}}})
        out.append(S.run(seed, "ours")["profit"] / 1e4)
    return acc, out


if __name__ == "__main__":
    kind, a, b = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    jobs, got, t0 = [(x, m, s) for x in ACCOUNTS for m in MARKETS for s in range(a, b)], {}, time.time()
    with ProcessPoolExecutor(int(sys.argv[4]) if len(sys.argv) > 4 else 4) as ex:
        for acc, o in ex.map(score_one if kind == "score" else adj_one, jobs, chunksize=2):
            got.setdefault(acc, []).append(o)
    print(f"{kind} · {len(jobs)}계정 · {time.time() - t0:.0f}초")
    rate = lambda xs: f"{sum(xs) / len(xs):.0%}({len(xs)})" if xs else "없음"  # noqa: E731
    for acc, R in [*got.items(), ("합계", [o for R in got.values() for o in R])]:
        if kind == "score":
            rows = [r for o in R for r in o]
            print(acc + ": " + " | ".join(
                f"{o} 채점 맞음 {rate([g for x, j, g, _ in rows if x == o and j])} · 진짜 맞음 {rate([t for x, j, _, t in rows if x == o and j])}"
                f" · 판정 안 한 키워드를 같은 채점으로 {rate([g for x, j, g, _ in rows if x == o and not j])}" for o in ("off", "bid_up", "bid_down")), flush=True)
        else:
            line = []
            for i, n in enumerate(ADJ, 1):
                d = [x[i] - x[0] for x in R]
                m, h = st.mean(d), 1.96 * st.stdev(d) / math.sqrt(len(d))
                line.append(f"{n} {m:+.1f} [{m - h:+.1f}, {m + h:+.1f}]{'★' if m - h > 0 else '✗' if m + h < 0 else ''}")
            print(f"{acc} (기준 {st.mean(x[0] for x in R):.0f}만): " + " | ".join(line), flush=True)
