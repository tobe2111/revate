"""판단 품질 지킴이: 코드를 바꿀 때마다 같은 가상 계정들로 8주 운영을 돌려, 저장해 둔 성적보다 확실히 나빠졌으면 실패.

- 계정 8종: 전환 추적 있음/없음 × 보통/키워드 흩어짐 × 관리 안 됨/잘 관리됨, 시장 2가지, 시드 고정.
- 같은 시드끼리 이익 차이를 내고 95% 범위를 봄. 범위 위끝이 0 보다 작으면(확실히 나빠짐) 실패.
- 일부러 판단을 바꿨으면(시뮬레이션으로 확인한 뒤) `python naverads/sim_gate.py --update` 로 기준을 새로 저장해 함께 커밋.
고객 계정 · 네트워크를 쓰지 않음 (가상 계정만).
"""
from __future__ import annotations

import json
import math
import os
import statistics as st
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASELINE = HERE / "sim_baseline.json"
SEEDS = int(os.environ.get("SIM_GATE_SEEDS", "12"))
LT = {"kw_lo": 15, "kw_hi": 30, "groups": 5, "vol_lo": 10, "vol_hi": 400}
NC = {"no_conv": True, "intent_noise": 25}
BL = {"marginUnknown": True, "marginConfirmed": False, "baselineRoas": 300}
EF = {"intent_noise": 25, "patch": {"analyze.PROFIT_MIN_CONV": 10**9, "analyze.PROFIT_MIN_KEYWORDS": 0}}
SCENARIOS = {
    "추적있음·보통·관리안됨": {},
    "추적있음·보통·잘관리됨": {"fair_start": True},
    "추적있음·흩어짐·관리안됨": {**LT},
    "추적있음·흩어짐·잘관리됨": {**LT, "fair_start": True},
    "추적없음·보통·관리안됨": {**NC},
    "추적없음·보통·잘관리됨": {**NC, "fair_start": True},
    "추적없음·흩어짐·관리안됨": {**NC, **LT},
    "추적없음·흩어짐·잘관리됨": {**NC, **LT, "fair_start": True},
    # 마진율을 모르는 사장님('마진율을 몰라요'): 시작 전 매출 효율(ROAS 300%)을 손익분기 대신 씀 (투모로우 같은 계정)
    "마진모름·보통·관리안됨": {"conf": BL},
    "마진모름·흩어짐·관리안됨": {**LT, "conf": BL},
    # 매출 성장 목표(손익분기까지 키움): 이익이 아니라 매출로 잼
    "매출성장목표·보통·관리안됨": {"conf": {"goal": "growth"}},
    # 매출은 잡히지만 효율 기준으로 판단 (전환이 적거나 마진율 · 기준선이 없는 계정, 12-22 투모로우): 값을 하는 키워드 지키기(SOLD_KEEP)
    "매출있는효율·보통·잘관리됨": {**EF, "fair_start": True},
    "매출있는효율·흩어짐·관리안됨": {**EF, **LT},
}
METRIC = {"매출성장목표·보통·관리안됨": "sales"}     # 적힌 것 말고는 8주 실제 이익
MATERIAL = 2.0   # 만 원, 8주 이익 차이가 이보다 작으면 같은 것으로
MARKETS = {"시장1": {"elasticity": 0.8, "visible_ranks": 10}, "시장2": {"elasticity": 1.6, "visible_ranks": 5}}


def _one(job):
    scen, market, seed = job[:3]
    over = job[3] if len(job) > 3 else {}
    sys.path.insert(0, str(HERE))
    import simulate as S
    import analyze as A
    # 바꿔 볼 값: 판단 엔진의 기준값(analyze 이름) · 설정값('s_' + 이름), 실행이 끝나면 되돌림
    saved = {k: getattr(A, k) for k in over if not k.startswith("s_") and hasattr(A, k)}
    sover = {k[2:]: v for k, v in over.items() if k.startswith("s_")}
    fd = A.Settings.from_dict.__func__
    try:
        for k, v in over.items():
            if k in saved:
                setattr(A, k, v)
        if sover:
            def _fd(cls, d, _fd=fd):
                x = _fd(cls, d)
                for k, v in sover.items():
                    setattr(x, k, v)
                return x
            A.Settings.from_dict = classmethod(_fd)
        S.MARKET.update(MARKETS[market])
        S.ABLATE.clear()
        S.ABLATE.update(SCENARIOS[scen])
        return scen, market, seed, round(S.run(seed, "ours")[METRIC.get(scen, "profit")])
    finally:
        for k, v in saved.items():
            setattr(A, k, v)
        A.Settings.from_dict = classmethod(fd)


def run_all(seeds: int = SEEDS, over: dict | None = None, first: int = 1) -> dict:
    jobs = [(s, m, sd, over or {}) for s in SCENARIOS for m in MARKETS for sd in range(first, first + seeds)]
    out: dict = {}
    with ProcessPoolExecutor(max_workers=os.cpu_count() or 2) as ex:
        for scen, market, seed, p in ex.map(_one, jobs):
            out.setdefault(scen, {}).setdefault(market, {})[str(seed)] = p
    return out


def compare(base: dict, now: dict) -> tuple[list[str], list[str]]:
    """(표 줄, 확실히 나빠진 칸). 차이 = 지금 − 기준, 만 원."""
    lines, worse = ["| 계정 (재는 것) | 시장 | 차이(만 원) | 95% 범위 | 판정 |", "|---|---|---:|---|---|"], []
    for scen in SCENARIOS:
        for m in MARKETS:
            b, n = base.get(scen, {}).get(m, {}), now.get(scen, {}).get(m, {})
            seeds = [s for s in n if s in b]
            if len(seeds) < 3:
                lines.append(f"| {scen} | {m} | - | - | 기준 없음 |")
                continue
            d = [(n[s] - b[s]) / 1e4 for s in seeds]
            mu = st.mean(d)
            se = st.stdev(d) / math.sqrt(len(d)) if len(d) > 1 else 0.0
            lo, hi = mu - 1.96 * se, mu + 1.96 * se
            # 8주에 몇만 원 안 되는 차이는 반올림 · 순서 차이일 수 있어 판정에서 뺌
            verdict = ("확실히 나빠짐" if hi < 0 and mu <= -MATERIAL else "확실히 좋아짐" if lo > 0 and mu >= MATERIAL else "같음")
            if verdict == "확실히 나빠짐":
                worse.append(f"{scen} {m}")
            lines.append(f"| {scen} ({'매출' if METRIC.get(scen) == 'sales' else '이익'}) | {m} | {mu:+.1f} | {lo:+.1f} ~ {hi:+.1f} | {verdict} |")
    return lines, worse


def main(argv: list[str]) -> int:
    now = run_all()
    if "--update" in argv or not BASELINE.exists():
        BASELINE.write_text(json.dumps(now, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
        print(f"기준 저장: {BASELINE.name} (계정 {len(SCENARIOS)}종 × 시장 {len(MARKETS)} × 시드 {SEEDS})")
        return 0
    lines, worse = compare(json.loads(BASELINE.read_text()), now)
    report = "\n".join(["## 판단 품질 지킴이 (가상 계정 8주 운영, 저장한 기준 대비)", "", *lines, ""])
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(report + "\n")
    if worse:
        print("확실히 나빠진 곳: " + ", ".join(worse))
        print("판단을 일부러 바꾼 것이고 시뮬레이션으로 확인했다면 `python naverads/sim_gate.py --update` 로 기준을 갱신해 함께 커밋하세요.")
        return 1
    if any("확실히 좋아짐" in ln for ln in lines):
        print("좋아진 곳이 있음, 기준을 갱신하려면 `python naverads/sim_gate.py --update`")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
