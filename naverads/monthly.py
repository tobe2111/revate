"""월간 보고서의 '한 달 요약'. 매일 리포트의 요약은 '지금 무엇을 할까'이고, 여기서는 '한 달이 어땠나'를 말함."""
from __future__ import annotations

import datetime as dt

from analyze import eff_tracked, off_keyword_line, won
from calendar_kr import day_off
from setup_plan import WEEKDAY_NAMES, off_weekdays

SAME = 0.05            # 이보다 작은 변화는 '비슷'
PLACE_ID = "-06-"      # 네이버 캠페인 번호의 종류 칸: 06 = 플레이스


def place_only(rep: dict) -> bool:
    """돈을 쓴 캠페인이 모두 플레이스인지 (홈페이지가 없어 추적 코드를 붙일 수 없는 고객)."""
    spent = [c for c in rep.get("campaigns") or [] if c.get("cost")]
    return bool(spent) and all(PLACE_ID in str(c.get("id") or "") for c in spent)


def _run_line(rep: dict) -> tuple[str, bool]:
    """광고가 나간 날 수. (문장, 많이 쉬었는지)"""
    daily = rep.get("daily") or []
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
        line += f". {int(last[5:7])}월 {int(last[8:10])}일이 마지막이고 그 뒤로는 나가지 않았으니, 충전금(비즈머니)과 캠페인이 켜져 있는지 확인해 주세요"
    return line + ".", len(ran) < work * 0.9


def _compare_line(rep: dict, rested: bool) -> str:
    t, pm = rep.get("totals") or {}, rep.get("prevMonth") or {}
    d1, d0 = (rep.get("period") or {}).get("days") or 0, pm.get("days") or 0
    k1, k0, c1, c0 = t.get("clk") or 0, pm.get("clk") or 0, t.get("cost") or 0, pm.get("cost") or 0
    if not (d1 and d0 and k1 and c1) or k0 < 20 or c0 <= 0:       # 전달 클릭이 몇 번뿐이면 비율이 뜻이 없음
        return ""
    dk, dp = (k1 / d1) / (k0 / d0) - 1, (c1 / k1) / (c0 / k0) - 1
    clk = "비슷하고" if abs(dk) < SAME else f"{1 + dk:.1f}배로 늘고" if dk >= 1.2 else f"{abs(dk):.0%} {'늘고' if dk > 0 else '줄고'}"
    cpc = "비슷합니다" if abs(dp) < SAME else f"{abs(dp):.0%} {'올랐습니다' if dp > 0 else '내렸습니다'}"
    line = f"전달과 하루 평균으로 견주면 클릭은 {clk}, 클릭 1번 값은 {won(c0 / k0)}에서 {won(c1 / k1)}으로 {cpc}." if cpc != "비슷합니다" \
        else f"전달과 하루 평균으로 견주면 클릭은 {clk}, 클릭 1번 값은 {won(c1 / k1)}으로 비슷합니다."
    if rested and dk < -SAME:
        line += " 클릭이 준 데에는 광고가 쉰 날의 몫이 있습니다."
    return line


def month_lines(rep: dict, lines: list[str], tracking: dict | None = None) -> list[str]:
    """한 달 요약 문장들. lines = 판정 기준에 맞춰 이미 만든 문장 (이익 · 문의 · 입찰가 추천)."""
    t = rep.get("totals") or {}
    m = int(str(rep.get("month", "0-0")).split("-")[1] or 0)
    if not t.get("cost") and not t.get("clk"):
        pc = (rep.get("prevMonth") or {}).get("cost") or 0
        return [f"{m}월에는 광고가 나가지 않았습니다." + (f" 전달에는 {won(pc)}을 썼습니다." if pc else ""),
                "쉬는 중이면 그대로 두셔도 됩니다. 다시 시작하시려면 담당자에게 말씀해 주세요."]
    run, rested = _run_line(rep)
    mid = [x for x in (run, _compare_line(rep, rested)) if x]
    if rep.get("mode") != "efficiency" or eff_tracked(rep):
        head = lines[:1]
        if rep.get("mode") == "profit" and head and head[0].startswith("광고비 ") and "네이버 표시" in head[0] and t.get("sales") and t.get("cost"):
            head = [f"{m}월에 광고비 {won(t['cost'])}으로 매출 {won(t['sales'])}이 잡혔습니다 (광고비의 {t['sales'] / t['cost']:.1f}배)."]
        return [*head, *mid, *lines[1:]]
    clk = t.get("clk") or 0
    out = [f"{m}월에 광고비 {won(t['cost'])}으로 손님이 {clk:,}번 들어왔습니다" + (f" (클릭 1번에 {won(t['cost'] / clk)})." if clk else "."),
           *off_keyword_line(rep), *mid]
    top = sorted((i for i in rep.get("items") or [] if i.get("level") == "keyword" and (i.get("clk") or 0) >= 5), key=lambda i: -i["clk"])[:3]
    if top:
        out.append("손님이 가장 많이 들어온 키워드는 " + ", ".join(f"{i['name']}({i['clk']:,}번)" for i in top) + "입니다.")
    out += [x for x in lines if x.startswith("입찰가를 낮출")]
    if (tracking or {}).get("status") == "platform" or place_only(rep):
        out.append("플레이스 · 블로그로 바로 연결되는 광고라 전화 · 예약 수는 광고에서 셀 수 없습니다. 스마트플레이스 통계의 전화 · 예약 · 길찾기 수와 함께 보시면 광고가 값을 했는지 알 수 있습니다.")
    else:
        out.append("아직 구매 · 문의가 광고 덕분인지 세지 않고 있습니다. 홈페이지에 전환 추적을 붙이면 다음 달부터는 어떤 키워드가 실제로 팔리는지도 알려드립니다.")
    return out


SETTLE_DAY = 8         # 구매는 광고를 누르고 며칠 뒤에도 잡힘. 1일에 만든 보고서는 월말 며칠이 덜 잡혀 전달(다 잡힌 숫자)보다 나빠 보이므로, 이날 한 번 더 맞춤 (메타와 같은 날)


def settle_note(rep: dict, month: tuple[int, int], today: dt.date) -> dict:
    """보고서에 붙일 {settleOn: 다시 맞출 날} 또는 {settledOn: 다시 맞춘 날}. 전환을 세지 않는 계정은 바뀔 숫자가 없어 빈 것."""
    if not (rep.get("totals") or {}).get("conv"):
        return {}
    on = dt.date(month[0] + month[1] // 12, month[1] % 12 + 1, SETTLE_DAY)
    return {"settledOn": today.isoformat()} if today >= on else {"settleOn": on.isoformat()}


NEXT_N = 4


def next_todos(rep: dict | None, month: tuple[int, int], today: dt.date) -> list[dict]:
    """월간 보고서의 '다음 달에 먼저 할 일': 오늘 리포트의 할 일 앞쪽 몇 개.
    바로 지난달 보고서에만 붙임 (오래된 달을 다시 만들 때 지금 할 일이 섞이지 않게)."""
    if not rep or tuple(month) != ((today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)):
        return []
    return [{k: p[k] for k in ("title", "why", "effect", "how") if p.get(k)} for p in (rep.get("plan") or []) if p.get("title")][:NEXT_N]
