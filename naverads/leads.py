"""우리 문의 추적(홈페이지 코드 한 줄) → 판단.

홈페이지에 붙인 유어팀 코드가 '네이버 광고로 온 손님이 전화 · 카톡 · 톡톡 · 예약 버튼을 누르거나 상담 신청서를 냈는지'를
키워드별로 셉니다 (홈페이지 /ads/api/leads/:id). 이 모듈은 그 숫자를 키워드 성과에 붙입니다.

  - 네이버 전환 추적이 있는 계정: 판단은 네이버 숫자로 하고, 문의 수는 참고로만 붙임
  - 네이버 전환 추적이 없는 계정: 문의를 '전환'으로 씀
      · 문의 1건 가치(원)를 알면  → 매출 = 문의 × 가치 → 이익 · ROAS 로 판단 (mode=profit)
      · 모르면 → 계정 평균 문의당 비용을 손익분기로 놓고 키워드끼리 비교 (mode=leads)
        '계정 평균보다 문의를 싸게 받는 키워드는 키우고, 비싸게 받는 키워드는 줄인다'. 이익 금액은 보여 주지 않음
"""

from __future__ import annotations

from analyze import Item, has_conversion_data

MIN_LEADS = 3        # 계정 전체 광고 문의가 이보다 적으면 판단에 쓰지 않음 (우연에 휘둘림) — 참고로만 붙임
TYPE_NAMES = {"call": "전화", "kakao": "카카오톡", "talk": "톡톡", "book": "네이버 예약", "form": "상담 신청", "done": "완료 페이지", "buy": "결제"}


def _norm(s: str) -> str:
    return (s or "").replace(" ", "").lower()


def match(items: list[Item], data: dict) -> tuple[dict[str, dict], int]:
    """키워드 줄마다 문의 기록을 찾음: 키워드 ID → 없으면 키워드 글자. 못 붙인 광고 문의 수도 돌려줌."""
    by_id = {it.id: it for it in items if it.level == "keyword"}
    by_name: dict[str, list[Item]] = {}
    for it in items:
        if it.level == "keyword":
            by_name.setdefault(_norm(it.name), []).append(it)
    out: dict[str, dict] = {}
    unmatched = 0
    for k in data.get("keywords") or []:
        it = by_id.get(k.get("id") or "")
        if it is None:
            cands = by_name.get(_norm(k.get("name", "")), [])
            if k.get("adgroupId"):
                cands = [c for c in cands if c.adgroup_id == k["adgroupId"]] or cands
            it = cands[0] if len(cands) == 1 else None
        if it is None:
            unmatched += int(k.get("leads") or 0)
            continue
        acc = out.setdefault(it.id, {"visits": 0, "leads": 0, "value": 0})
        acc["visits"] += int(k.get("visits") or 0)
        acc["leads"] += int(k.get("leads") or 0)
        acc["value"] += float(k.get("value") or 0)
    return out, unmatched


def apply_leads(items: list[Item], data: dict | None, lead_value: float = 0, margin: float = 25.0) -> dict | None:
    """items 를 직접 바꿈. 돌려주는 것: 리포트에 실을 요약 (없으면 None)."""
    if not data or not data.get("installed"):
        return None
    total = data.get("total") or {}
    matched, unmatched = match(items, data)
    naver_conv = has_conversion_data(items)
    ad_leads = sum(v["leads"] for v in matched.values())
    cost = sum(it.cost for it in items if it.level == "keyword")    # 문의는 키워드 광고에만 붙음 (쇼핑검색 등은 빼고 셈)
    for it in items:
        m = matched.get(it.id)
        if m:
            it.extra["leads"] = m["leads"]
            it.extra["leadVisits"] = m["visits"]
            if m["leads"] and it.cost:
                it.extra["cpl"] = round(it.cost / m["leads"])
    use = not naver_conv and ad_leads >= MIN_LEADS
    implied = False
    per_lead = float(lead_value or 0)
    if use:
        if per_lead <= 0:
            # 손익분기 = 계정 평균 문의당 비용 → 평균보다 싸게 받는 키워드가 '이익', 비싸게 받는 키워드가 '손해'
            per_lead = (cost / ad_leads) / (margin / 100) if ad_leads else 0
            implied = True
        for it in items:
            m = matched.get(it.id)
            n = m["leads"] if m else 0
            it.conv = n
            # 결제 금액이 잡힌 문의는 그 금액, 나머지는 문의 1건 가치로
            it.sales = n * per_lead if implied else max(m["value"] if m else 0, n * per_lead)
    clean_total = {k: total.get(k, 0) for k in ("visits", "adVisits", "naverVisits", "leads", "adLeads", "naverLeads", "otherLeads", "value")}
    return {
        "installed": True, "lastSeen": data.get("lastSeen", ""), "used": use, "implied": implied,
        "leadValue": round(lead_value or 0), "naverConv": naver_conv,
        "total": clean_total, "matched": ad_leads, "unmatched": unmatched,
        "cpl": round(cost / ad_leads) if ad_leads else 0,
        "byType": {TYPE_NAMES.get(k, k): v for k, v in (total.get("byType") or {}).items()},
        "queries": [q for q in (data.get("queries") or []) if q.get("q")][:15],
        "daily": data.get("daily") or [],
        "note": ("" if use else
                 "네이버 전환 추적이 있어 판단은 네이버 숫자로 하고, 문의 수는 참고로 보여 드립니다." if naver_conv else
                 f"광고로 온 문의가 아직 {ad_leads}건이라 판단에 쓰기엔 적습니다 ({MIN_LEADS}건부터 씀)." if total.get("adVisits") else
                 "아직 키워드가 붙은 광고 방문이 없습니다 — 네이버 '자동 추적 URL 파라미터'가 켜져 있는지 확인해 주세요."),
    }


def leads_campaigns(camp_items: list[Item], items: list[Item]) -> None:
    """캠페인 줄에도 키워드 문의를 합쳐 붙임 (문의를 판단에 쓸 때만)."""
    acc: dict[str, list[float]] = {}
    for it in items:
        a = acc.setdefault(it.campaign_id, [0.0, 0.0])
        a[0] += it.conv
        a[1] += it.sales
    for c in camp_items:
        if c.id in acc:
            c.conv, c.sales = acc[c.id]


def summary_lines(result: dict, info: dict, won, label: str = "키워드") -> list[str]:
    """문의 1건 가치를 모를 때(mode=leads)의 기본 요약."""
    t = result["totals"]
    lines = [f"광고비 {won(t['cost'])}, 클릭 {t['clk']:,}회, 광고로 온 문의 {info['matched']:,}건 (문의 1건에 {won(info['cpl'])}).",
             "홈페이지 문의 추적으로 키워드마다 문의가 몇 건 났는지 보고, 계정 평균보다 문의를 싸게 받는 키워드는 키우고 비싸게 받는 키워드는 줄이도록 판단했습니다.",
             "문의 1건이 평균 얼마의 매출로 이어지는지 알려 주시면 실제 이익까지 계산해 드립니다."]
    items = result["items"]
    for v, msg in (("중단 검토", "문의가 거의 안 나는"), ("감액", "문의를 비싸게 받는"), ("증액", "문의를 싸게 받아 더 키울")):
        group = [it for it in items if it.verdict == v]
        if group:
            lines.append(f"{msg} {label} {len(group)}개 (광고비 {won(sum(i.cost for i in group))}) 예) {', '.join(it.name for it in group[:3])}")
    return lines
