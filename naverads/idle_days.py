"""구글 · 메타 '적용 효과'에서 광고가 통째로 멈춘 날(쉬는 기간 · 충전금 바닥)을 빼는 셈법. 네이버 효과(홈페이지 actionEffect)와 같은 생각.

예전엔 쉰 날의 0원이 섞여, 예산을 늘린 뒤 가게가 쉬면 '나빠짐'(자동 운영이 되돌림), 쉬던 때와 견주면 '좋아짐'(또 늘림)으로 잘못 봤음 (2027-01-02)."""
from __future__ import annotations

import datetime as dt

HALT_RUN = 3        # 이만큼 이어서 0원이면 멈춘 날 (alerts.STOP_DAYS 와 같음). 주말 이틀 쉬는 것은 평소 모습
MIN_RUN = 7         # 앞뒤 모두 광고가 나간 날이 이만큼은 있어야 견줌


def halted_days(costs: dict[str, float], since: str, until: str) -> set[str]:
    """since~until 에서 계정 전체 광고비가 3일 넘게 이어서 0원인 날. 기록에 없는 날은 0원으로 봄 (메타는 안 나간 날을 아예 빼고 줌)."""
    d, end = dt.date.fromisoformat(since), dt.date.fromisoformat(until)
    out: set[str] = set()
    run: list[str] = []
    while d <= end:
        if costs.get(d.isoformat(), 0) > 0:
            if len(run) >= HALT_RUN:
                out.update(run)
            run = []
        else:
            run.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out | set(run) if len(run) >= HALT_RUN else out


def span(windows: list[tuple]) -> tuple[str, str] | None:
    """여러 (전 시작, 전 끝, 후 시작, 후 끝, 날수) 를 모두 담는 기간. 가장자리에서 시작된 쉼도 알아보게 앞으로 이틀 더."""
    if not windows:
        return None
    first = dt.date.fromisoformat(min(w[0] for w in windows)) - dt.timedelta(days=HALT_RUN - 1)
    return first.isoformat(), max(w[3] for w in windows)


def share(halted: set[str], w: tuple) -> tuple[float, int, int] | None:
    """(바꾸기 전 합계에 곱할 비율, 견준 날수, 뺀 날수). 나간 날이 모자라면 None (더 기다림).
    바꾼 뒤 나간 날수에 맞춰 앞 기간을 줄여, 합계끼리 그대로 견줄 수 있게 함."""
    hb = sum(1 for d in halted if w[0] <= d <= w[1])
    ha = sum(1 for d in halted if w[2] <= d <= w[3])
    if not hb and not ha:
        return 1.0, w[4], 0
    rb, ra = w[4] - hb, w[4] - ha
    return (ra / rb, ra, hb + ha) if min(ra, rb) >= MIN_RUN else None


def run_line(daily: list[dict], tail_help: str = "충전금(비즈머니)과 캠페인이 켜져 있는지 확인해 주세요") -> tuple[str, bool]:
    """광고가 나간 날 수. (문장, 많이 쉬었는지)"""
    from calendar_kr import day_off
    from setup_plan import WEEKDAY_NAMES, off_weekdays
    ran = [d for d in daily if d.get("cost")]
    if len(daily) < 28 or not ran or len(daily) - len(ran) < 3:
        return "", False
    # 늘 쉬는 요일 · 주말에 쉬는 가게의 공휴일은 쉬기로 한 날이라 '며칠만 나갔다'고 하지 않음
    off, wd = off_weekdays(daily), lambda d: dt.date.fromisoformat(str(d["date"])).weekday()
    planned = [d for d in daily if not d.get("cost") and (wd(d) in off or ({5, 6} & set(off) and day_off(d["date"])))]
    names = f"늘 쉬는 {' · '.join(WEEKDAY_NAMES[w] for w in off)}요일" + ("과 공휴일" if any(wd(d) not in off for d in planned) else "")
    work = len(daily) - len(planned)
    if planned and work - len(ran) < 3:
        return (f"{names}을 빼고 매일 광고가 나갔습니다 ({len(ran)}일)." if work == len(ran) else ""), False
    last = max(str(d["date"]) for d in ran)
    tail = sum(1 for d in daily if str(d["date"]) > last and d not in planned)
    line = f"{names}을 뺀 {work}일 중 {len(ran)}일만 광고가 나갔습니다" if planned else f"{len(daily)}일 중 {len(ran)}일만 광고가 나갔습니다"
    if tail >= 3:
        line += f". {int(last[5:7])}월 {int(last[8:10])}일이 마지막이고 그 뒤로는 나가지 않았으니, {tail_help}"
    return line + ".", len(ran) < work * 0.9


MEDIA_TAIL = "쉬기로 하신 것이 아니면 캠페인이 켜져 있는지와 결제 수단을 확인해 주세요"


def month_run(costs: dict[str, float], since: dt.date, until: dt.date) -> dict | None:
    """구글 · 메타 월간 보고서: 그 달에 광고가 며칠 나갔는지. 안 나간 날은 자료에 아예 없으므로 0원으로 채움.
    예전엔 쉰 달을 '광고비가 지난달보다 줄었습니다'로만 말해, 광고가 나빠진 것처럼 읽혔음 (2027-01-02)."""
    if not any(v > 0 for v in costs.values()):
        return None
    days = [(since + dt.timedelta(days=i)).isoformat() for i in range((until - since).days + 1)]
    daily = [{"date": d, "cost": max(0, costs.get(d) or 0)} for d in days]
    line, rested = run_line(daily, MEDIA_TAIL)
    return {"days": len(days), "ran": sum(1 for d in daily if d["cost"]), "rested": rested, "line": line}


def fill_days(rows: list[dict], costs: dict[str, float], since: dt.date, until: dt.date, blank: dict) -> list[dict]:
    """일별 그래프에 쉰 날을 0원으로 넣음 (빠진 채면 쉬기 전날과 다시 켠 날이 붙어 그려짐). 광고비가 있는데 줄이 없는 날은 지어내지 않음."""
    have = {r["date"] for r in rows}
    days = ((since + dt.timedelta(days=i)).isoformat() for i in range((until - since).days + 1))
    return sorted([*rows, *({"date": d, **blank} for d in days if d not in have and not costs.get(d))], key=lambda r: r["date"])


def spend_line(cost: float, days: int, run: dict | None, prev: dict, same: float = 0.05) -> str:
    """하루 평균 광고비를 지난달과 견준 문장. 어느 달이든 많이 쉬었으면 나간 날만으로 견줌. prev: {cost, days, run?}."""
    old = prev.get("run")
    rested = bool((run and run["rested"]) or (old and old["rested"]))
    by_ran = bool(rested and run and old and min(run["ran"], old["ran"]) >= HALT_RUN)
    d = (cost / (run["ran"] if by_ran else days)) / (prev["cost"] / (old["ran"] if by_ran else prev["days"])) - 1
    head = "광고가 나간 날만 견주면 하루 평균 광고비는" if by_ran else "하루 평균 광고비는"
    out = f"{head} 지난달과 비슷합니다." if abs(d) < same else f"{head} 지난달보다 {abs(d) * 100:.0f}% {'늘었습니다' if d > 0 else '줄었습니다'}."
    if run and run["rested"] and not by_ran and d <= -same:
        out += " 줄어든 데에는 광고가 쉰 날의 몫이 있습니다."
    return out
