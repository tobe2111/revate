"""시장 달력, 공휴일 · 기념일 · 작년 같은 때의 수요로 '다가오는 2주가 성수기인지 비수기인지'를 가늠.

사람 마케터는 성수기가 온 뒤에야 따라가지만, 매일 보는 AI 는 작년 같은 때의 내 계정 성과를 보고 미리 움직인다.
- 다음 2주 수요: 작년 '오늘 ~ 2주 뒤' 전환(매출 · 건수 · 없으면 클릭) ÷ 작년 그 앞 4주, 내 계정 기준이라 업종 · 지역이 저절로 맞음
- 다가오는 날(10일 안): 공휴일 · 기념일마다 작년 그날(앞뒤 하루) ÷ 작년 그 앞 4주
홈페이지 자동 운영이 이 값으로 '늘리는 한도'를 넓힘(성수기 · 그날 수요가 크게 느는 날 앞). 비수기에 좁히지는 않음, 시뮬레이션에서 손해.
작년 자료가 없으면(신규 계정) 아무것도 하지 않음.
"""

from __future__ import annotations

import datetime as dt

from naver_api import to_num

LUNAR = {  # 음력이라 해마다 다른 날 (설날 · 추석은 당일, 부처님오신날)
    2025: {"설날": "2025-01-29", "부처님오신날": "2025-05-05", "추석": "2025-10-06"},
    2026: {"설날": "2026-02-17", "부처님오신날": "2026-05-24", "추석": "2026-09-25"},
    2027: {"설날": "2027-02-07", "부처님오신날": "2027-05-13", "추석": "2027-09-15"},
    2028: {"설날": "2028-01-27", "부처님오신날": "2028-05-02", "추석": "2028-10-03"},
    2029: {"설날": "2029-02-13", "부처님오신날": "2029-05-20", "추석": "2029-09-22"},
    2030: {"설날": "2030-02-03", "부처님오신날": "2030-05-09", "추석": "2030-09-12"},
}
FIXED = [("신정", 1, 1), ("발렌타인데이", 2, 14), ("삼일절", 3, 1), ("화이트데이", 3, 14), ("어린이날", 5, 5), ("어버이날", 5, 8),
         ("스승의날", 5, 15), ("현충일", 6, 6), ("광복절", 8, 15), ("개천절", 10, 3), ("한글날", 10, 9), ("빼빼로데이", 11, 11),
         ("크리스마스", 12, 25), ("연말", 12, 31)]
MOVE = 0.2            # 다음 2주 수요가 ±20% 넘게 움직일 때
EVENT_MOVE = 0.3      # 그날 수요가 ±30% 넘게 움직이는 날
AHEAD_DAYS = 10
MIN_CLICKS = 100      # 4주 클릭이 이보다 적으면 몇 번만 달라져도 크게 흔들려 말하지 않음
JUMP = 1.5            # 2.5배 넘게 뛴 것은 수요보다 작년에 광고를 새로 켜거나 늘린 영향 (12-24: 한 식당에 '크리스마스 +480%')


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    d = dt.date(year, month, 1)
    d += dt.timedelta(days=(weekday - d.weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


def events_of(year: int) -> list[tuple[str, dt.date]]:
    out = [(n, dt.date(year, m, d)) for n, m, d in FIXED]
    out += [(n, dt.date.fromisoformat(v)) for n, v in LUNAR.get(year, {}).items()]
    out.append(("수능", _nth_weekday(year, 11, 3, 3)))              # 11월 셋째 목요일 (대개)
    out.append(("블랙프라이데이", _nth_weekday(year, 11, 3, 4) + dt.timedelta(days=1)))   # 11월 넷째 목요일 다음 날
    return sorted(out, key=lambda x: x[1])


RED = (("신정", 1, 1), ("삼일절", 3, 1), ("노동절", 5, 1), ("어린이날", 5, 5), ("현충일", 6, 6), ("제헌절", 7, 17),
       ("광복절", 8, 15), ("개천절", 10, 3), ("한글날", 10, 9), ("크리스마스", 12, 25))      # 제헌절은 2026년부터 다시 쉬는 날
NO_SUB = ("신정", "현충일")      # 주말과 겹쳐도 대체공휴일이 없는 날


def _red_days(year: int) -> dict[dt.date, str]:
    """그 해에 많은 가게가 쉬는 날 (대체공휴일 포함). 임시공휴일은 미리 알 수 없어 빠짐."""
    out: dict[dt.date, str] = {}
    one = dt.timedelta(days=1)
    lunar = {n: dt.date.fromisoformat(v) for n, v in LUNAR.get(year, {}).items()}
    spans = [(n, [d - one, d, d + one] if n in ("설날", "추석") else [d]) for n, d in lunar.items()]
    spans += [(n, [dt.date(year, m, d)]) for n, m, d in RED]
    for name, ds in spans:
        for d in ds:
            out.setdefault(d, name)
    for name, ds in sorted(spans, key=lambda x: x[1][0]):
        # 설 · 추석은 일요일과, 나머지는 토 · 일요일과 겹치면 다음 평일에 하루 더 쉼
        if name in NO_SUB or not any(d.weekday() == 6 or (d.weekday() == 5 and len(ds) == 1) for d in ds):
            continue
        d = ds[-1] + one
        while d.weekday() >= 5 or d in out:
            d += one
        out[d] = f"{name} 대체공휴일"
    return out


def day_off(d) -> str:
    """공휴일이면 그 이름, 아니면 ''. 날짜 또는 'YYYY-MM-DD'."""
    try:
        d = d if isinstance(d, dt.date) else dt.date.fromisoformat(str(d)[:10])
    except ValueError:
        return ""
    return _red_days(d.year).get(d, "")


def upcoming(today: dt.date, days: int = AHEAD_DAYS) -> list[tuple[str, dt.date]]:
    return [(n, d) for y in (today.year, today.year + 1) for n, d in events_of(y) if 0 <= (d - today).days <= days]


def last_year_date(name: str, d: dt.date) -> dt.date | None:
    y = d.year - 1
    for n, dd in events_of(y):
        if n == name:
            return dd
    try:
        return d.replace(year=y)
    except ValueError:
        return None


FIELD = {"매출": "convAmt", "전환": "ccnt", "클릭": "clkCnt"}


def _amount(rows: dict, metric: str | None = None) -> tuple[float, str]:
    """기준 기간에서 고른 같은 단위(매출 · 전환 · 클릭)로만 비교, 기간마다 단위를 따로 고르면 매출 ÷ 클릭 같은 엉뚱한 비율이 나옴."""
    if metric:
        return sum(to_num(v.get(FIELD[metric])) for v in rows.values()), metric
    sales = sum(to_num(v.get("convAmt")) for v in rows.values())
    conv = sum(to_num(v.get("ccnt")) for v in rows.values())
    clk = sum(to_num(v.get("clkCnt")) for v in rows.values())
    if sales > 0:
        return sales, "매출"
    if conv > 0:
        return conv, "전환"
    return clk, "클릭"


def season_signal(api, cid: str, camps: list[str], today: dt.date) -> dict | None:
    """작년 같은 때(내 계정)로 다음 2주 수요 · 다가오는 날의 수요 변화를 가늠."""
    if not camps:
        return None
    ly = today - dt.timedelta(days=364)                               # 같은 요일로 맞춤 (52주 전)
    span = lambda a, b: api.stats(cid, camps, a.isoformat(), b.isoformat())
    base, metric = _amount(span(ly - dt.timedelta(days=28), ly - dt.timedelta(days=1)))
    nxt, _ = _amount(span(ly, ly + dt.timedelta(days=13)), metric)
    if base <= 0 or (metric == "클릭" and base < MIN_CLICKS):
        return None                                                    # 작년 자료 없음 (신규 계정)
    next14 = (nxt / 14) / (base / 28) - 1
    if next14 > JUMP:
        return None                                                    # 자동 운영이 이 값으로 광고비 한도를 넓히므로, 못 믿을 값은 쓰지 않음
    out = {"next14": round(next14, 3), "metric": metric, "basis": "작년 같은 때 (이 계정)", "events": []}
    for name, d in upcoming(today)[:3]:
        lyd = last_year_date(name, d)
        if not lyd:
            continue
        pre, m = _amount(span(lyd - dt.timedelta(days=29), lyd - dt.timedelta(days=2)))
        ev, _ = _amount(span(lyd - dt.timedelta(days=1), lyd + dt.timedelta(days=1)), m)
        if pre <= 0 or (m == "클릭" and pre < MIN_CLICKS):
            continue
        lift = (ev / 3) / (pre / 28) - 1
        if m == "클릭" and lift > JUMP:
            continue
        out["events"].append({"name": name, "date": d.isoformat(), "lift": round(lift, 3)})
    big = [e for e in out["events"] if abs(e["lift"]) >= EVENT_MOVE]
    if next14 >= MOVE:
        out["advice"] = f"작년 이맘때 다음 2주 {metric}이 {next14:.0%} 늘었습니다, 성수기 앞이라 잘 되는 키워드에 광고비를 더 실을 여유를 둡니다."
    elif next14 <= -MOVE:
        out["advice"] = f"작년 이맘때 다음 2주 {metric}이 {abs(next14):.0%} 줄었습니다, 비수기라 효율 낮은 키워드는 자동 판단이 알아서 줄입니다."
    for e in big:
        word = "늘었습니다" if e["lift"] > 0 else "줄었습니다"
        out.setdefault("eventAdvice", []).append(f"{e['name']}({e['date'][5:]}): 작년 그날 {metric}이 평소보다 {abs(e['lift']):.0%} {word}")
    return out
