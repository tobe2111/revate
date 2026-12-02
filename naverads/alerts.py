"""이상 신호 찾기 — 그날 바로 알아야 하는 일.

일별 추이(daily)와 비즈머니 잔액으로 판단합니다. 각 신호는
  {"level": "높음"|"주의", "title": 한 줄 제목, "detail": 설명}
"""

from __future__ import annotations

from analyze import won

SPIKE_RATIO = 2.0         # 어제 광고비가 직전 7일 평균의 몇 배 이상이면
SPIKE_MIN_COST = 10_000   # 너무 작은 금액은 무시
DRY_DAYS = 3              # 전환이 며칠 연속 0이면
LOW_BALANCE_DAYS = 3      # 잔액이 평소 며칠치 광고비보다 적으면


def find_alerts(daily: list[dict], *, has_conversion: bool, bizmoney: float | None = None) -> list[dict]:
    alerts: list[dict] = []
    if len(daily) < 2:
        return alerts
    y = daily[-1]
    prev = daily[-8:-1]
    avg_cost = sum(d["cost"] for d in prev) / len(prev) if prev else 0
    active_days = [d for d in prev if d["cost"] > 0]

    # 1) 광고비 급증
    if avg_cost and y["cost"] >= SPIKE_MIN_COST and y["cost"] >= avg_cost * SPIKE_RATIO:
        alerts.append({
            "level": "높음", "title": f"어제 광고비가 평소의 {y['cost'] / avg_cost:.1f}배",
            "detail": f"어제 {won(y['cost'])} (직전 7일 평균 {won(avg_cost)}). 입찰가·예산 변경이나 경쟁사 변화가 있었는지 확인해보세요.",
        })

    # 2) 광고가 멈춤 (평소엔 돌았는데 어제 0원)
    if len(active_days) >= 5 and y["cost"] == 0 and y.get("clk", 0) == 0:
        alerts.append({
            "level": "높음", "title": "어제 광고가 한 번도 노출·클릭되지 않음",
            "detail": "비즈머니 소진, 광고 검수 보류, 캠페인 일시중지 중 하나일 가능성이 큽니다. 광고시스템을 확인해보세요.",
        })

    # 3) 전환이 끊김 (전환 추적이 있는 계정만)
    if has_conversion and len([d for d in daily if not d.get("partial")]) >= DRY_DAYS + 3:
        settled = [d for d in daily if not d.get("partial")]   # 전환이 아직 덜 잡힌 최근 날은 빼고 봄
        recent = settled[-DRY_DAYS:]
        before = settled[:-DRY_DAYS]
        if (all(d.get("conv", 0) == 0 and d["sales"] == 0 for d in recent)
                and sum(d["cost"] for d in recent) > 0
                and any(d.get("conv", 0) > 0 or d["sales"] > 0 for d in before)):
            spent = sum(d["cost"] for d in recent)
            alerts.append({
                "level": "높음", "title": f"최근 {DRY_DAYS}일 전환 0건",
                "detail": f"그동안 광고비 {won(spent)}이 나갔지만 구매가 없습니다. 홈페이지·결제 오류나 전환 추적 스크립트가 빠졌는지 확인해보세요.",
            })

    # 4) 비즈머니 잔액 부족
    if bizmoney is not None and avg_cost > 0 and bizmoney < avg_cost * LOW_BALANCE_DAYS:
        days = bizmoney / avg_cost
        alerts.append({
            "level": "높음" if days < 1 else "주의",
            "title": f"비즈머니 잔액 {won(bizmoney)} (약 {days:.1f}일치)",
            "detail": "잔액이 떨어지면 광고가 바로 멈춥니다. 충전이 필요합니다.",
            "type": "balance", "bizmoney": round(bizmoney), "daysLeft": round(days, 2), "avgCost": round(avg_cost),
        })
    return alerts
