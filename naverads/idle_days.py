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
