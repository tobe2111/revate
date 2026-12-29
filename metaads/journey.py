"""누른 뒤의 일: 손님이 어느 단계에서 빠지는지 · 새 소재를 키울지 끌지 더 기다릴지.

1. 손님 흐름   누름 → 페이지 도착 → 장바구니 → 결제 시작 → 구매. 광고를 고칠 일인지 홈페이지를 고칠 일인지 가름.
               업종 평균과 견주지 않고 이 계정의 지난 3주와 견줌. 도착률만 예외 (누른 사람 대부분은 도착해야 맞음).
2. 새 소재 시험 최근에 돌기 시작한 소재를 같은 광고세트의 다른 소재와 '같은 날끼리' 견줌.
               메타가 소재마다 돈을 고르게 주지 않으므로 광고비 몫에 견줘 결과가 많았는지로 봄. 숫자가 모자라면 '더 보기'.

사람이 보고 정하는 자료일 뿐, 자동 적용 목록(plan)에는 들어가지 않음.
"""

from __future__ import annotations

import datetime as dt
import math

RECENT_DAYS = 7
MIN_CLICKS = 300          # 누름이 이보다 적으면 도착률을 말하지 않음
LOW_ARRIVE = 0.6          # 누른 사람 중 이만큼도 도착하지 않으면 페이지 문제를 의심
MIN_BASE = 50             # 단계 비교: 두 기간 모두 앞 단계가 이만큼은 있어야
DROP = 0.7                # 지난 3주의 70% 아래로 떨어지고
Z = 2.0                   # 우연으로 보기 어려울 때만

STEPS = (("link_clk", "광고 누름"), ("landing", "페이지 도착"), ("cart", "장바구니"), ("checkout", "결제 시작"), ("conv_click", "구매"))
FIX = {
    "landing": ("페이지가 뜨기 전에 나가는 사람이 늘었습니다", "휴대폰 데이터로 광고를 직접 눌러 몇 초 만에 뜨는지 보고, 큰 사진 · 영상 · 팝업부터 줄이세요."),
    "cart": ("페이지에 와서 장바구니에 담지 않는 사람이 늘었습니다", "광고에서 보여 준 상품 · 가격이 첫 화면에 그대로 보이는지, 품절이나 가격이 바뀐 것은 없는지 확인하세요."),
    "checkout": ("장바구니에서 결제로 넘어가지 않는 사람이 늘었습니다", "배송비가 뒤늦게 붙는지, 꼭 회원가입을 해야 하는지, 쿠폰이 끝나지 않았는지 확인하세요."),
    "conv_click": ("결제를 시작하고 끝내지 못하는 사람이 늘었습니다", "휴대폰으로 직접 끝까지 결제해 보세요. 결제 수단 오류나 앱 안에서 결제창이 막히는 일이 흔합니다."),
}

NEW_MIN_AGE = 7           # 기간 시작부터 이만큼 지나 처음 보인 소재만 '새로 돌기 시작한 것'
TRIAL_MIN = 20            # 견주는 두 쪽 결과를 합쳐 이만큼은 있어야 판정
TRIAL_Z = 1.96
WAIT_RESULTS = 10         # '더 보기'의 기준: 평소 비용으로 결과 10건이 나올 만큼 써 봄
MAX_TRIALS = 6


def _sum(rows: list[dict], k: str) -> float:
    return sum(r.get(k) or 0 for r in rows)


def funnel(daily: list[dict]) -> dict:
    """{steps:[{name,n,rate}], todo}. daily: 구매 광고의 하루별 행. 도착 기록이 없으면 빈 dict."""
    if not _sum(daily, "landing") or _sum(daily, "link_clk") < MIN_CLICKS:
        return {}
    keys = [(k, n) for k, n in STEPS if _sum(daily, k)]          # 기록되지 않는 단계는 건너뜀 (없는 것을 0명이라고 하지 않음)
    steps, before = [], None
    for k, name in keys:
        n = _sum(daily, k)
        steps.append({"key": k, "name": name, "n": round(n), "rate": round(min(n / before, 1), 4) if before else None})
        before = n
    out = {"steps": steps, "todo": None}
    arrive = next(s["rate"] for s in steps if s["key"] == "landing")
    if arrive < LOW_ARRIVE:
        out["todo"] = {"type": "funnel", "title": f"광고를 누른 사람 중 {arrive * 100:.0f}%만 페이지에 도착합니다",
                       "why": "누름마다 광고비가 나가는데 상당수가 페이지를 보기 전에 나갑니다. 페이지가 늦게 뜨거나, 도착을 세는 픽셀이 늦게 실행되는 경우입니다.",
                       "how": FIX["landing"][1] + " 빨리 뜨는데도 숫자가 낮으면 픽셀 위치를 확인하세요."}
        return out
    days = sorted({r["date"] for r in daily})
    if len(days) < RECENT_DAYS * 3:
        return out
    cut = days[-RECENT_DAYS]
    new, old = [r for r in daily if r["date"] >= cut], [r for r in daily if r["date"] < cut]
    both = {r["ad_id"] for r in new if r["link_clk"]} & {r["ad_id"] for r in old if r["link_clk"]}      # 새 광고가 섞여 비율이 바뀐 것을 홈페이지 탓으로 돌리지 않게
    new, old = [r for r in new if r["ad_id"] in both], [r for r in old if r["ad_id"] in both]
    worst = None
    for (a, _), (b, _) in zip(keys, keys[1:]):
        na, nb, oa, ob = _sum(new, a), _sum(new, b), _sum(old, a), _sum(old, b)
        if min(na, oa) < MIN_BASE or not ob:
            continue
        p, q = min(nb / na, 1), min(ob / oa, 1)
        mid = min((nb + ob) / (na + oa), 1)
        sd = math.sqrt(mid * (1 - mid) * (1 / na + 1 / oa))
        if p < q * DROP and sd and (q - p) / sd >= Z and (worst is None or p / q < worst[0]):
            worst = (p / q, b, p, q)
    if worst:
        title, how = FIX[worst[1]]
        out["todo"] = {"type": "funnel", "title": title, "how": how,
                       "why": f"바로 앞 단계에서 넘어온 비율이 지난 3주 {worst[3] * 100:.1f}%에서 최근 {RECENT_DAYS}일 {worst[2] * 100:.1f}%로 떨어졌습니다. 광고보다 홈페이지 쪽을 먼저 볼 때입니다."}
    return out


def agree(tests: list[dict], ads: list[dict]) -> list[dict]:
    """소재 판정과 엇갈리는 말은 뺌: '중단 검토'인 소재를 더 보라거나, '증액'인 소재를 끄라고 하지 않음."""
    v = {a["id"]: a.get("verdict") for a in ads}
    return [t for t in tests if not (v.get(t["id"]) in ("감액", "중단 검토") and t["state"] != "lose") and not (v.get(t["id"]) == "증액" and t["state"] == "lose")]


def trials(daily: list[dict], since: str, lead_ids: set, basis: str = "click", vat: float = 1.1) -> list[dict]:
    """새 소재 성적표 [{name, adset, days, cost, results, cpr, otherCpr, state, note}]. state: win · lose · wait."""
    def n(rows, lead):
        return _sum(rows, "lead_click" if lead else "conv_click") + (_sum(rows, "lead_view" if lead else "conv_view") if basis == "all" else 0)
    by: dict[str, list[dict]] = {}
    for r in daily:
        if r["spend"] > 0:
            by.setdefault(r["ad_id"], []).append(r)
    if not by:
        return []
    line = (dt.date.fromisoformat(since) + dt.timedelta(days=NEW_MIN_AGE)).isoformat()
    last = max(r["date"] for r in daily)
    fresh = {k for k, v in by.items() if min(r["date"] for r in v) >= line and max(r["date"] for r in v) >= (dt.date.fromisoformat(last) - dt.timedelta(days=2)).isoformat()}
    out = []
    for k in fresh:
        mine, lead = by[k], k in lead_ids
        dates = {r["date"] for r in mine}
        rest = [r for a, v in by.items() if a not in fresh and (a in lead_ids) == lead for r in v if r["adset_id"] == mine[0]["adset_id"] and r["date"] in dates]
        c1, c2, n1, n2 = _sum(mine, "spend"), _sum(rest, "spend"), n(mine, lead), n(rest, lead)
        if not c2 or not n2:          # 견줄 소재가 없으면 말하지 않음
            continue
        base, total, share = c2 / n2, n1 + n2, c1 / (c1 + c2)
        z = (n1 - total * share) / math.sqrt(total * share * (1 - share))
        word = "신청" if lead else "구매"
        need = max(base * WAIT_RESULTS - c1, 0) * vat
        if total >= TRIAL_MIN and z >= TRIAL_Z and n1 >= 5:
            state, note = "win", "기존 소재보다 확실히 낫습니다. 같은 메시지로 모양이 다른 소재를 2개쯤 더 만들어 보세요."
        elif total >= TRIAL_MIN and z <= -TRIAL_Z and not need:
            state, note = "lose", "충분히 써 봤는데 기존 소재보다 못합니다. 끄고 다른 각도의 소재로 바꾸는 것을 권합니다."
        elif need:
            state, note = "wait", f"아직 판단하기 이릅니다. 약 {round(need, -3):,.0f}원 더 쓴 뒤에 보세요. 지금 끄거나 늘리지 마세요."
        else:
            state, note = "wait", "기존 소재와 뚜렷한 차이가 없습니다. 함께 돌려 두면 소재가 지치는 것을 늦춥니다."
        out.append({"id": k, "name": mine[0]["ad"], "adset": mine[0]["adset"], "days": len(dates), "cost": round(c1 * vat), "word": word,
                    "results": round(n1), "cpr": round(c1 * vat / n1) if n1 >= 1 else None, "otherCpr": round(base * vat), "state": state, "note": note})
    order = {"win": 0, "lose": 1, "wait": 2}
    return sorted(out, key=lambda x: (order[x["state"]], -x["cost"]))[:MAX_TRIALS]
