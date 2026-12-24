"""조치 결과로 기준을 다듬는 학습(calibrate.py)이 이익을 늘리는지. 가상 계정만, 실제 고객 자료 없음.
실행: python3 naverads/sim_tune.py <시드 시작> <시드 끝> [운영 날수, 기본 168]"""
import math
import statistics as st
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sim_gate import LT, MARKETS  # noqa: E402

ACCOUNTS = {"보통·관리안됨": {}, "보통·잘관리됨": {"fair_start": True}, "흩어짐·관리안됨": {**LT},
            "흩어짐·잘관리됨": {**LT, "fair_start": True}}       # 효율기준 계정은 이 기준을 안 써서 차이가 늘 0 (따로 확인함)


def one(job):
    acc, mk, seed, days = job
    import simulate as S
    S.DAYS = days
    S.MARKET.update(MARKETS[mk])
    out = []
    for on in (False, True):
        S.ABLATE.clear()
        S.ABLATE.update({**ACCOUNTS[acc], **({"tune": True} if on else {})})
        out.append(S.run(seed, "ours"))
    return acc, out


if __name__ == "__main__":
    a, b = int(sys.argv[1]), int(sys.argv[2])
    days = int(sys.argv[3]) if len(sys.argv) > 3 else 168
    jobs = [(x, m, s, days) for x in ACCOUNTS for m in MARKETS for s in range(a, b)]
    got, t0 = {}, time.time()
    with ProcessPoolExecutor(4) as ex:
        for acc, o in ex.map(one, jobs, chunksize=2):
            got.setdefault(acc, []).append(o)
    print(f"기준 다듬기 켬 − 끔, {days}일 운영의 이익 차이, 만 원 [95% 범위] · {time.time() - t0:.0f}초")

    def ci(d):
        m, h = st.mean(d), 1.96 * st.stdev(d) / math.sqrt(len(d))
        return f"{m:+.1f} [{m - h:+.1f}, {m + h:+.1f}]{' ★' if m - h > 0 else ' ✗' if m + h < 0 else ''}"
    for acc, R in got.items():
        T = [x[1]["tuning"] for x in R if x[1]["tuning"]]
        avg = {k: round(st.mean(t[k] for t in T), 2) for k in ("upRatio", "downRatio", "step")} if T else {}
        rate = {k: round(st.mean(t["basis"][k] for t in T), 2) for k in ("cutSuccess", "upSuccess")} if T else {}
        print(f"{acc} (끔 {st.mean(x[0]['profit'] for x in R) / 1e4:.0f}): {ci([(x[1]['profit'] - x[0]['profit']) / 1e4 for x in R])}"
              f" · 다듬은 횟수 {st.mean(x[1]['tuned'] for x in R):.1f} · 마지막 기준 {avg} · 성공률 {rate}", flush=True)
    d = [(x[1]["profit"] - x[0]["profit"]) / 1e4 for R in got.values() for x in R]
    print(f"합계 {ci(d)} · 표본 {len(d)}")
