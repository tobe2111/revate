"""이익 브레이크(홈페이지 ads.js autoBrake)가 이익을 지키는지 깎는지. 가상 계정만, 실제 고객 자료 없음.
실행: python3 naverads/sim_brake.py <시드 시작> <시드 끝> [기준 규칙,견줄 규칙,…] (규칙은 simulate.brake_on, 없음 = 브레이크 없음)"""
import math
import statistics as st
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sim_gate import EF, LT, MARKETS  # noqa: E402

ACCOUNTS = {"보통·관리안됨": {}, "보통·잘관리됨": {"fair_start": True}, "흩어짐·잘관리됨": {**LT, "fair_start": True}, "효율기준·잘관리됨": {**EF, "fair_start": True}}
EVENTS = {"평소": {}, "출렁임": {"wobble": 0.35}, "구매급감 2주": {"wobble": 0.2, "shock": (42, 56, 0.35)}, "추적고장 2주": {"wobble": 0.2, "blind": (42, 56)}}


def one(job):
    acc, ev, mk, seed, rules = job
    import simulate as S
    S.MARKET.update(MARKETS[mk])
    out = []
    for r in rules:
        S.ABLATE.clear()
        S.ABLATE.update({**ACCOUNTS[acc], **EVENTS[ev], **({"brake": r} if r != "없음" else {})})
        x = S.run(seed, "ours")
        out.append((x["profit"], x["braked"]))
    return acc, ev, out


if __name__ == "__main__":
    a, b = int(sys.argv[1]), int(sys.argv[2])
    rules = sys.argv[3].split(",") if len(sys.argv) > 3 else ["경고&지금", "경고&지금+증액만"]
    jobs = [(x, e, m, s, rules) for x in ACCOUNTS for e in EVENTS for m in MARKETS for s in range(a, b)]
    got, t0 = {}, time.time()
    with ProcessPoolExecutor(4) as ex:
        for acc, ev, o in ex.map(one, jobs, chunksize=2):
            got.setdefault((acc, ev), []).append(o)
    print(f"'{rules[0]}' 대비 8주 실제 이익, 만 원 [95% 범위] (선 날 평균) · {time.time() - t0:.0f}초")
    for (acc, ev), R in got.items():
        line = f"{acc} · {ev} (기준 {st.mean(x[0][0] for x in R) / 1e4:.0f}): "
        for i, r in enumerate(rules[1:], 1):
            d = [(x[i][0] - x[0][0]) / 1e4 for x in R]
            m, h = st.mean(d), 1.96 * st.stdev(d) / math.sqrt(len(d))
            line += f"{r} {m:+.0f} [{m - h:+.0f}, {m + h:+.0f}]{'★' if m - h > 0 else '✗' if m + h < 0 else ''} ({st.mean(x[i][1] for x in R):.1f}일) | "
        print(line, flush=True)
    for i, r in enumerate(rules[1:], 1):          # 모든 칸을 합쳐서
        d = [(x[i][0] - x[0][0]) / 1e4 for R in got.values() for x in R]
        m, h = st.mean(d), 1.96 * st.stdev(d) / math.sqrt(len(d))
        print(f"합계 {r}: {m:+.1f} [{m - h:+.1f}, {m + h:+.1f}] 만 원 · 표본 {len(d)} · 기준이 선 날 {st.mean(x[0][1] for R in got.values() for x in R):.1f}일")
