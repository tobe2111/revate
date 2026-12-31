"""이상 신호 찾기, 그날 바로 알아야 하는 일.

일별 추이(daily)와 비즈머니 잔액으로 판단합니다. 각 신호는
  {"level": "높음"|"주의", "title": 한 줄 제목, "detail": 설명}
"""

from __future__ import annotations

import datetime as dt
import math

from analyze import won
from calendar_kr import day_off

SPIKE_RATIO = 2.0         # 어제 광고비가 그 전에 나간 최근 7일 평균의 몇 배 이상이면
SPIKE_MIN_COST = 10_000   # 너무 작은 금액은 무시
DRY_DAYS = 3              # 전환이 며칠 연속 0이면
STOP_DAYS = 3             # 광고비 0원이 며칠 이어지면 '멈춰 있음' (주말만 쉬는 가게는 2일이라 안 걸림)
STOP_URGENT_DAYS = 7      # 이만큼 지나면 매일 급한 메일로 보내지 않고 '주의'로만
SURE_ZERO = 4.6           # 평소대로면 이만큼 나왔어야 하는데 0이면 우연이 아님 (포아송: e^-4.6 = 1%)
LOW_BALANCE_DAYS = 3      # 잔액이 평소 며칠치 광고비보다 적으면


def left_label(days: float) -> str:
    """충전금이 며칠치인지. '약 0.0일치' · '약 0.3일치'는 읽어도 뜻이 안 와서 하루가 안 되면 말로."""
    return "거의 없음" if days < 0.1 else "하루치도 안 남음" if days < 1 else f"약 {days:.1f}일치"


def stopped_days(daily: list[dict]) -> int:
    """마지막 날부터 거꾸로 광고비 · 클릭이 모두 0인 날 수."""
    n = 0
    for d in reversed(daily):
        if d.get("cost") or d.get("clk"):
            break
        n += 1
    return n


def _quiet(d: dict) -> bool:
    return not d.get("cost") and not d.get("clk")


def _weekday(d: dict) -> int:
    try:
        return dt.date.fromisoformat(str(d.get("date") or "")[:10]).weekday()
    except ValueError:
        return -1


def weekend_closed(daily: list[dict]) -> bool:
    """토요일이나 일요일마다 광고를 쉬는 가게인지. 이런 곳은 공휴일에도 쉬는 일이 많음."""
    return any(ds and all(_quiet(d) for d in ds) for ds in ([d for d in daily if _weekday(d) == w] for w in (5, 6)))


def resting(daily: list[dict], gap: int) -> bool:
    """마지막 gap 일의 0원이 원래 쉬는 날(공휴일 · 늘 쉬던 요일)뿐인지.
    2027-01-01 은 금요일이라 주말에 쉬는 가게는 사흘을 쉼, '3일째 멈춤'으로 급한 메일이 가지 않게."""
    before, off = daily[:len(daily) - gap], daily[len(daily) - gap:]
    if not gap or not before:
        return False
    for d in off:
        same = [p for p in before if _weekday(p) == _weekday(d) >= 0]
        if not day_off(d.get("date")) and not (same and all(_quiet(p) for p in same)):
            return False
    return True


def planned_rest(daily: list[dict], gap: int) -> bool:
    """마지막 gap 일을 일부러 쉰 것으로 볼지: 늘 쉬던 요일이거나, 주말에 쉬는 가게의 공휴일 (구글 · 메타 멈춤 알림도 같이 씀).
    주말에도 늘 켜는 가게는 공휴일의 0원도 사고일 수 있어 알림."""
    off = daily[len(daily) - gap:]
    return resting(daily, gap) and (weekend_closed(daily[:len(daily) - gap]) or not any(day_off(d.get("date")) for d in off))


def rest_note(daily: list[dict]) -> dict | None:
    """원래 쉬는 날만 이어져 3일 넘게 0원일 때 {days, why}. 홈페이지가 이것을 보고 '멈춰 있습니다' 대신 '쉬는 중'이라고 말함."""
    gap = stopped_days(daily)
    if gap < STOP_DAYS or not planned_rest(daily, gap):
        return None
    off = daily[len(daily) - gap:]
    reds = list(dict.fromkeys(n.replace(" 대체공휴일", "") for n in (day_off(d.get("date")) for d in off) if n))
    usual = any(not day_off(d.get("date")) for d in off)
    return {"days": gap, "why": "과 ".join([*([f"공휴일({' · '.join(reds)})"] if reds else []), *(["늘 쉬던 요일"] if usual else [])])}


def holiday_hint(daily: list[dict]) -> str:
    """최근 7일에 평일 공휴일이 그 전 7일보다 많으면 그 이름. 클릭이 준 것을 광고가 나빠진 것으로 읽지 않게."""
    red = lambda ds: [n for d in ds if _weekday(d) < 5 and (n := day_off(d.get("date")))]
    now, prev = red(daily[-7:]), red(daily[-14:-7])
    return " · ".join(dict.fromkeys(n.replace(" 대체공휴일", "") for n in now)) if len(now) > len(prev) else ""


def expected_clicks(daily: list[dict]) -> float:
    """마지막 날에 평소대로면 났을 클릭 수. 직전 7일 평균과 지난 주들의 같은 요일 평균 중 적은 쪽.
    주말에 쉬는 가게의 토요일 · 하루 몇 번 클릭되는 작은 계정의 0번은 사고가 아님."""
    prev = daily[-8:-1]
    same = daily[-8::-7][:4]
    mean = lambda ds: sum(d.get("clk") or 0 for d in ds) / len(ds) if ds else 0
    return min(mean(prev), mean(same)) if same else mean(prev)


def dry_spell(settled: list[dict]) -> tuple[int, float]:
    """(전환 0건이 이어진 날 수, 그동안 평소대로면 났을 전환 수). 끊기기 전의 클릭당 전환 × 끊긴 동안의 클릭."""
    n = 0
    for d in reversed(settled):
        if d.get("conv") or d["sales"]:
            break
        n += 1
    before, gap = settled[:len(settled) - n], settled[len(settled) - n:]
    # 첫 전환이 잡힌 날의 다음 날부터 셈: 전환 추적을 이번 달에 단 계정은 그 전의 0건이 평소가 아님 (12-26 한 고객)
    first = next((i for i, d in enumerate(before) if d.get("conv") or d["sales"]), len(before))
    before = before[first + 1:]
    clk = sum(d.get("clk") or 0 for d in before)
    if not clk:
        return n, 0.0
    conv = sum(d.get("conv") or (1 if d["sales"] else 0) for d in before)
    return n, conv / clk * sum(d.get("clk") or 0 for d in gap)


def gap_reading(daily: list[dict], others: dict[str, float] | None = None) -> str:
    """0건이 이어질 때 '우연인가 · 추적이 끊겼나 · 결제에서 막히나'를 자료로 좁혀 줌. 모르면 빈 글.
    others: {날짜: 구매가 아닌 전환 수(장바구니 · 회원가입 등)}. 이것이 계속 잡히면 추적 코드는 살아 있는 것.
    예전엔 '0건입니다, 확인해 주세요'까지만 말해 사람이 매번 물어봐야 했음 (12-28 한 고객)."""
    settled = [d for d in daily if not d.get("partial")]
    n, missing = dry_spell(settled)
    if not n or missing <= 0:
        return ""
    out = []
    if missing >= SURE_ZERO:
        out.append(f"평소대로면 {missing:.0f}건쯤 났을 기간이라 우연으로 보기 어렵습니다.")
    elif missing >= 3:
        out.append(f"평소대로면 {missing:.0f}건쯤 났을 기간이라 우연일 가능성이 낮습니다 (약 {math.exp(-missing) * 100:.0f}%).")
    else:
        out.append(f"평소대로면 {missing:.1f}건쯤 났을 기간이라 우연히 0건일 가능성도 약 {math.exp(-missing) * 100:.0f}%입니다. 아직 문제라고 단정하기는 이릅니다.")
    if others is not None:
        before, gap = settled[:-n], settled[-n:]
        got = sum(others.get(d["date"], 0) for d in gap)
        clk = sum(d.get("clk") or 0 for d in before)
        usual = sum(others.get(d["date"], 0) for d in before) / clk * sum(d.get("clk") or 0 for d in gap) if clk else 0
        if got >= 1:
            out.append(f"같은 기간 장바구니 · 회원가입 같은 다른 전환은 {got:.0f}건 잡혀 추적 코드는 살아 있습니다."
                       + (" 볼 곳은 결제 단계와 주문 완료 페이지의 구매 스크립트입니다." if missing >= 3 else ""))
        elif usual >= 3:
            out.append(f"평소 {usual:.0f}건쯤 잡히던 장바구니 · 회원가입 같은 다른 전환도 함께 0건이라, 추적 코드 전체가 끊겼을 가능성이 큽니다.")
    return " ".join(out)


def tracking_note(tracking: dict, daily: list[dict], others: dict[str, float] | None = None) -> str:
    """전환이 잡히던 계정에서 사흘 넘게 0건이면 '정상' 대신 마지막으로 잡힌 날과 코드가 페이지에 있는지를 말함.
    예전엔 28일 안에 한 건만 있어도 '전환 추적이 동작하고 있습니다'라고만 나와, 끊긴 뒤에도 정상으로 보였음 (12-26 한 고객)."""
    hit = next((i for i in range(len(daily) - 1, -1, -1) if daily[i].get("conv") or daily[i].get("sales")), None)
    after = daily[hit + 1:] if hit is not None else []
    ran = sum(1 for d in after if d.get("cost", 1) > 0 or (d.get("clk") or 0) > 0)       # 광고가 멈춘 날의 0건은 이상한 일이 아님
    if tracking.get("status") != "ok" or hit is None or ran < DRY_DAYS:
        return ""
    pages = [p for p in tracking.get("pages") or [] if not p.get("platform") and 0 < (p.get("status") or (200 if p.get("smartstore") else 0)) < 400]
    code = ("" if not pages else "추적 코드는 확인한 페이지에 그대로 있습니다. 실제 주문이 있었다면 주문 완료 페이지의 전환 스크립트를 확인해 주세요." if all(p.get("wcs") for p in pages)
            else "추적 코드가 보이지 않는 페이지가 있습니다. 실제 주문이 있었다면 추적이 빠졌을 수 있습니다.")
    y, m, d = daily[hit]["date"].split("-")
    return f"마지막으로 전환이 잡힌 날은 {int(m)}월 {int(d)}일이고, 그 뒤 {'' if ran == len(after) else '광고가 나간 '}{ran}일은 0건입니다 (최근 이틀은 늦게 잡힐 수 있음). {gap_reading(daily, others)} {code}".replace("  ", " ").strip()


def stop_cause(bizmoney: float | None, day_cost: float, ad_kinds: dict[str, int] | None, cpc: float = 0) -> tuple[str, str]:
    """(까닭 이름, 사장님이 할 일). 확실히 아는 것만 단정하고, 모르면 볼 곳을 순서대로 알려 줌."""
    if balance_out(bizmoney, day_cost):
        return "balance", (f"비즈머니(광고 충전금)가 {won(bizmoney)} 남아 광고가 나가지 못합니다. 네이버 광고시스템 오른쪽 위 '비즈머니'에서 "
                           "충전하면 다시 나갑니다. '자동 충전'을 켜 두면 다시 멈추지 않습니다.")
    if ad_kinds and not any("[" not in k and "(" not in k for k in ad_kinds):
        return "off", ("켜져 있는 광고 소재가 하나도 없습니다 (꺼 두었거나 네이버 검수에서 막힘). 네이버 광고시스템에서 광고 상태를 확인해 주세요. "
                       "일부러 끄신 것이면 그대로 두셔도 됩니다.")
    if bizmoney is not None and cpc > 0 and bizmoney < cpc * 3:      # 단정은 못 하지만 충전금부터 보는 게 맞음
        return "unknown", (f"비즈머니가 {won(bizmoney)} 남아 클릭 {max(1, int(bizmoney // cpc))}번 값 정도입니다 (클릭 1번 평균 {won(cpc)}). 먼저 충전해 보시고, "
                           "그래도 나가지 않으면 캠페인 · 광고그룹이 꺼져 있는지 확인해 주세요. 일부러 끄신 것이면 그대로 두셔도 됩니다.")
    return "unknown", ((f"비즈머니는 {won(bizmoney)} 남아 있습니다. " if bizmoney is not None else "")
                       + "네이버 광고시스템에서 ① 비즈머니 잔액 ② 캠페인 · 광고그룹이 꺼져 있는지 ③ 하루 예산과 노출 기간 순서로 확인해 주세요. "
                         "일부러 끄신 것이면 그대로 두셔도 됩니다.")


def balance_out(bizmoney: float | None, day_cost: float) -> bool:
    """충전금이 하루 광고비의 절반도 안 남아 광고가 나가기 어려운가."""
    return bizmoney is not None and bizmoney < max(1000, day_cost * 0.5)


SPIKE_BASE_DAYS = 3       # 견줄 날이 이보다 적으면 '평소'를 모름, 급증이라고 말하지 않음


def usual_days(daily: list[dict]) -> list[dict]:
    """어제와 견줄 '평소': 어제 전에 광고가 나간 최근 7일."""
    return [d for d in daily[:-1] if d["cost"] > 0][-7:]


def find_alerts(daily: list[dict], *, has_conversion: bool, bizmoney: float | None = None,
                period_cost: float = 0, ad_kinds: dict[str, int] | None = None, period_clk: float = 0,
                dry_level: str = "높음") -> list[dict]:
    alerts: list[dict] = []
    if len(daily) < 2:
        return alerts
    y = daily[-1]
    prev = daily[-8:-1]
    avg_cost = sum(d["cost"] for d in prev) / len(prev) if prev else 0
    active_days = [d for d in prev if d["cost"] > 0]
    # 충전금이 며칠 갈지는 '광고가 나간 날'의 하루 광고비로. 주말에 쉬는 계정은 7일 평균이 실제보다 적어 늦게 알려 주게 됨
    run_cost = sum(d["cost"] for d in active_days) / len(active_days) if active_days else 0

    # 1) 광고비 급증
    # '평소'는 광고가 나간 날끼리. 쉰 날의 0원까지 평균에 넣으면 쉬던 광고가 다시 켜진 날마다 급증으로 울림
    # (12-25 실제 17곳 6주 재생: 급증 23번 → 3번, 일부러 넣은 4배 급증을 잡는 비율은 364/421 → 363/421 로 그대로)
    # 견줄 날은 '광고가 나간 최근 7일' (쉰 날은 건너뛰고 더 앞에서 찾음). 12-31 한 고객: 일주일 쉬었다 켠 뒤 하루치와만 견줘 '평소의 2.7배'라고 울림
    base = usual_days(daily)
    usual = sum(d["cost"] for d in base) / len(base) if len(base) >= SPIKE_BASE_DAYS else 0
    if usual and y["cost"] >= SPIKE_MIN_COST and y["cost"] >= usual * SPIKE_RATIO:
        alerts.append({
            "level": "높음", "title": f"어제 광고비가 평소의 {y['cost'] / usual:.1f}배",
            "detail": f"어제 {won(y['cost'])} (그 전에 광고가 나간 {len(base)}일 평균 {won(usual)}). 입찰가·예산 변경이나 경쟁사 변화가 있었는지 확인해보세요.",
        })

    # 2) 광고가 멈춤. 예전엔 직전 7일만 봐서 멈춘 지 4일째부터 경고가 사라졌음 (12-23: 14곳 중 6곳이 멈췄는데 5곳은 경고 없음)
    gap = stopped_days(daily)
    spent_days = [d["cost"] for d in daily if d["cost"] > 0]
    rest = planned_rest(daily, gap)      # 늘 켜던 가게는 연휴 내내 0원이어도 알림 (설 연휴에 멈춘 것이 사흘째부터 조용해지지 않게)
    stopped = gap >= STOP_DAYS and not rest and bool(spent_days or period_cost > 0)      # 한 달 내내 0원인 계정은 원래 쉬는 곳이라 말하지 않음
    if stopped:
        day_cost = sum(spent_days) / len(spent_days) if spent_days else 0
        reds = list(dict.fromkeys(n.replace(" 대체공휴일", "") for n in (day_off(d.get("date")) for d in daily[len(daily) - gap:]) if n)) if gap <= STOP_URGENT_DAYS else []
        cause, how = stop_cause(bizmoney, day_cost, ad_kinds, period_cost / period_clk if period_clk else 0)
        alerts.append({
            "type": "stopped", "level": "높음" if gap <= STOP_URGENT_DAYS else "주의",
            "title": f"광고가 {gap}일{' 넘게' if gap == len(daily) else '째'} 멈춰 있습니다", "detail": (f"그 사이 공휴일({' · '.join(reds)})이 있었습니다. " if reds and cause != "balance" else "") + how,
            "days": gap, "cause": cause, **({"bizmoney": round(bizmoney)} if bizmoney is not None else {}),
        })
    # 멈춘 지 하루 이틀이어도 충전금이 바닥이면 까닭이 분명함, '오늘 안에 멈출 수 있음'이 아니라 '이미 멈춤'으로 (충전금 몇백 원 · 이틀째 0원)
    out_now = not stopped and gap >= 1 and avg_cost > 0 and balance_out(bizmoney, run_cost)
    if out_now:
        alerts.append({
            "type": "balance", "level": "높음", "title": f"충전금이 바닥나 광고가 {gap}일째 나가지 않고 있습니다",
            "detail": f"비즈머니(광고 충전금)가 {won(bizmoney)} 남았습니다. 충전하면 다시 나갑니다. '자동 충전'을 켜 두면 다시 멈추지 않습니다.",
            "bizmoney": round(bizmoney), "daysLeft": 0, "avgCost": round(run_cost), "stoppedDays": gap,
        })
    elif not stopped and len(active_days) >= 5 and y["cost"] == 0 and y.get("clk", 0) == 0 and expected_clicks(daily) >= SURE_ZERO \
            and not rest:
        red = day_off(y.get("date"))
        alerts.append({
            "level": "높음", "title": "어제 광고가 한 번도 노출·클릭되지 않음",
            "detail": (f"어제는 공휴일({red})이었습니다. 일부러 쉬신 것이면 그대로 두셔도 됩니다. 아니라면 " if red else "") + "비즈머니 소진, 광고 검수 보류, 캠페인 일시중지 중 하나일 가능성이 큽니다. 광고시스템을 확인해보세요.",
        })

    # 3) 전환이 끊김 (전환 추적이 있는 계정만)
    if has_conversion and len([d for d in daily if not d.get("partial")]) >= DRY_DAYS + 3:
        settled = [d for d in daily if not d.get("partial")]   # 전환이 아직 덜 잡힌 최근 날은 빼고 봄
        gap_n, missing = dry_spell(settled)
        if gap_n >= DRY_DAYS and missing >= SURE_ZERO:         # 일주일에 한두 건 팔리는 곳의 사흘 0건은 흔한 일
            spent = sum(d["cost"] for d in settled[-gap_n:])
            alerts.append({
                "level": dry_level, "title": f"최근 {gap_n}일 전환 0건",
                "detail": f"평소대로면 {missing:.0f}건쯤 났을 동안 광고비 {won(spent)}이 나갔지만 구매가 없습니다. 홈페이지·결제 오류나 전환 추적 스크립트가 빠졌는지 확인해보세요.",
            })

    # 4) 비즈머니 잔액 부족
    if not stopped and not out_now and bizmoney is not None and run_cost > 0 and bizmoney < run_cost * LOW_BALANCE_DAYS:
        days = round(bizmoney / run_cost, 2)      # 경고와 할 일이 같은 숫자를 말하게
        alerts.append({
            "level": "높음" if days < 1 else "주의",
            "title": f"충전금(비즈머니)이 바닥남, 잔액 {won(bizmoney)}" if days < 0.1 else f"비즈머니 잔액 {won(bizmoney)} ({left_label(days)})",
            "detail": "광고가 이미 멈췄거나 곧 멈춥니다. 네이버 광고시스템 오른쪽 위 '비즈머니'에서 충전하면 다시 나갑니다." if days < 0.1 else
                      "잔액이 떨어지면 광고가 바로 멈춥니다. 충전이 필요합니다.",
            "type": "balance", "bizmoney": round(bizmoney), "daysLeft": round(days, 2), "avgCost": round(run_cost),
        })
    return alerts
