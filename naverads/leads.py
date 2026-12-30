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

MIN_WINS = 3          # '계약됨' 표시가 이만큼 쌓이면 문의 1건 가치를 그 기록으로 계산
MIN_WIN_LEADS = 10    # … 그리고 '계약됨 · 아님'을 표시한 문의가 이만큼은 있어야 (계약률이 우연이 아니게)
MIN_PRICED = 2        # 금액을 적은 계약이 이만큼은 있어야 평균 계약 금액을 믿음
MIN_GROUP_CLICKS = 30 # 광고그룹 클릭이 이만큼 넘는데
MIN_CAPTURE = 0.2     # 우리 코드가 잡은 방문이 클릭의 20% 도 안 되면 '코드 없는 페이지로 가는 광고'로 봄
WIN_PRIOR = 10        # 키워드별 계약 기록을 평균 쪽으로 당기는 세기 (문의 10건이면 반반)
STALE_HOURS = 72      # 코드 신호가 이만큼 끊기면 경보
CLICKS_FOR_CHECK = 100
LEAD_RATE_MAX = 0.5   # 키워드 광고 문의는 그 키워드 네이버 클릭의 절반까지만 믿음 (가짜 신호 막기)
SUSPECT_RATE = 0.3    # 계정 전체 문의율이 이보다 높으면 가짜 신호 의심, 판단에 쓰지 않음
MIN_LEADS = 3        # 계정 전체 광고 문의가 이보다 적으면 판단에 쓰지 않음 (우연에 휘둘림), 참고로만 붙임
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


def apply_leads(items: list[Item], data: dict | None, lead_value: float = 0, margin: float = 25.0, vat: bool = False) -> dict | None:
    """items 를 직접 바꿈. 돌려주는 것: 리포트에 실을 요약 (없으면 None)."""
    if not data or not data.get("installed"):
        return None
    total = data.get("total") or {}
    matched, unmatched = match(items, data)
    naver_conv = has_conversion_data(items)
    for it in items:
        m = matched.get(it.id)
        if m:
            it.extra["leads"] = m["leads"]
            it.extra["leadVisits"] = m["visits"]
            if m["leads"] and it.cost:
                it.extra["cpl"] = round(it.cost / m["leads"])
    # 광고그룹마다 '광고 클릭 중 우리 코드가 잡은 방문' 비율, 너무 적으면 그 그룹 광고는 코드 없는 페이지로 가는 것.
    # 그 키워드들은 문의 0 이 '안 팔림'이 아니라 '못 셈'이라 판단에서 뺌 (판단 보류)
    grp: dict[str, list[float]] = {}
    for it in items:
        if it.level == "keyword":
            g = grp.setdefault(it.adgroup_id, [0.0, 0.0])
            g[0] += it.clk
            g[1] += (matched.get(it.id) or {}).get("visits", 0)
    blind = {gid for gid, (clk, vis) in grp.items() if clk >= MIN_GROUP_CLICKS and vis < clk * MIN_CAPTURE}
    for it in items:
        if it.level == "keyword" and it.adgroup_id in blind:
            it.extra["untracked"] = True
    # 가짜 신호 막기, 문의 추적 코드는 공개돼 있어 누구나 가짜 문의를 보낼 수 있음. 네이버가 센 클릭은 바깥에서 못 바꾸므로,
    # 키워드의 광고 문의는 그 키워드의 네이버 클릭의 LEAD_RATE_MAX 를 넘게 믿지 않음 (넘는 몫은 버림).
    capped = 0
    for it in items:
        m = matched.get(it.id)
        if m and it.level == "keyword":
            lim = int(it.clk * LEAD_RATE_MAX)
            if m["leads"] > lim:
                capped += m["leads"] - lim
                m["leads"] = lim
                it.extra["leads"] = lim
    tracked = [it for it in items if it.level == "keyword" and not it.extra.get("untracked")]
    ad_leads = sum((matched.get(it.id) or {}).get("leads", 0) for it in tracked)
    t_clk = sum(it.clk for it in tracked)
    t_vis = sum((matched.get(it.id) or {}).get("visits", 0) for it in tracked)
    # 계정 전체로 봐도 문의율이 비정상(광고 클릭의 SUSPECT_RATE 넘게)이거나, 광고 방문이 네이버 클릭의 2배를 넘으면
    # 누가 가짜 신호를 넣고 있을 수 있음 → 판단에 쓰지 않고 운영사에게 알림
    suspect = (capped > 0 and capped >= max(3, ad_leads)) or (t_clk > 0 and ad_leads > t_clk * SUSPECT_RATE) or (t_clk > 20 and t_vis > t_clk * 2)
    cost = sum(it.cost for it in tracked)    # 문의는 코드가 있는 페이지로 가는 키워드 광고에만 붙음
    use = not naver_conv and ad_leads >= MIN_LEADS and not suspect
    implied = False
    per_lead = float(lead_value or 0)
    source = "manual" if per_lead > 0 else ""
    wins = data.get("wins") or {}
    # 사장님이 '계약됨 · 아님'을 표시한 기록이 쌓이면 문의 1건 가치 = 계약 1건 평균 금액 × 계약률(표시한 문의 중)
    # 표시 안 한 문의 · 금액을 안 적은 계약은 평균에 넣지 않음 (넣으면 가치가 실제보다 낮게 나와 멀쩡한 키워드를 끔)
    marked, won, priced = wins.get("marked", 0), wins.get("won", 0), wins.get("priced", 0)
    deal = rate = 0.0
    if marked >= MIN_WIN_LEADS and won >= MIN_WINS and priced >= MIN_PRICED and wins.get("value", 0) > 0:
        deal, rate = wins["value"] / priced, won / marked
        per_lead = deal * rate
        source = "wins"
    kw_wins = wins.get("keywords") or {}
    if use:
        if per_lead <= 0:
            # 손익분기 = 계정 평균 문의당 비용 → 평균보다 싸게 받는 키워드가 '이익', 비싸게 받는 키워드가 '손해'
            # 광고비는 뒤에서 부가세 1.1 을 곱해 판단하므로 문의 가치도 같은 기준으로, 아니면 평균 키워드가 늘 손익분기의 91% 로 '감액'
            per_lead = (cost * (1.1 if vat else 1) / ad_leads) / (margin / 100) if ad_leads else 0
            implied = True
            source = "implied"
        for it in items:
            m = matched.get(it.id)
            n = m["leads"] if m else 0
            it.conv = n
            if implied or source != "wins":
                it.sales = n * per_lead
                continue
            # 키워드마다 계약률을 계정 평균 쪽으로 당겨 씀 (표시한 문의가 10건이면 반반)
            w = kw_wins.get(it.id) or kw_wins.get("name:" + it.name) or {}
            k_rate = (float(w.get("won") or 0) + WIN_PRIOR * rate) / (float(w.get("marked") or 0) + WIN_PRIOR)
            if w:
                it.extra["won"] = int(w.get("won") or 0)
            # 결제 금액(홈페이지가 보낸 숫자)은 판단에 쓰지 않음, 바깥에서 부풀릴 수 있어서. 보여 주기만
            it.sales = n * deal * k_rate
    clean_total = {k: total.get(k, 0) for k in ("visits", "adVisits", "naverVisits", "leads", "adLeads", "naverLeads", "otherLeads", "value")}
    return {
        "installed": True, "lastSeen": data.get("lastSeen", ""), "used": use, "implied": implied,
        "valueSource": source, "perLead": round(per_lead) if source in ("manual", "wins") else 0,
        **({"wins": {"won": int(won), "marked": int(marked), "leads": int(wins.get("leads") or 0), "value": round(wins.get("value") or 0),
                     "rate": round(won / marked, 3) if marked else 0, "deal": round(deal)}} if marked else {}),
        "untrackedGroups": len(blind),
        **({"suspect": True, "capped": int(capped)} if suspect or capped else {}),
        "_queries": [q for q in (data.get("queries") or []) if q.get("q")],
        "byHour": list(data.get("byHour") or []), "byDevice": data.get("byDevice") or {},
        "unmarked": int(data.get("unmarked") or 0), "repeat": data.get("repeat") or {},
        "leadValue": round(lead_value or 0), "naverConv": naver_conv,
        "total": clean_total, "matched": ad_leads, "unmatched": unmatched,
        "cpl": round(cost / ad_leads) if ad_leads else 0,
        "byType": {TYPE_NAMES.get(k, k): v for k, v in (total.get("byType") or {}).items()},
        "queries": [q for q in (data.get("queries") or []) if q.get("q")][:15],
        "daily": data.get("daily") or [],
        "note": ("" if use else
                 "광고 클릭 수에 비해 문의가 비정상적으로 많아(누가 가짜 신호를 보내고 있을 수 있음) 이번엔 판단에 쓰지 않았습니다, 운영사가 확인합니다."
                 if suspect else
                 "네이버 전환 추적이 있어 판단은 네이버 숫자로 하고, 문의 수는 참고로 보여 드립니다." if naver_conv else
                 f"광고로 온 문의가 아직 {ad_leads}건이라 판단에 쓰기엔 적습니다 ({MIN_LEADS}건부터 씀)." if total.get("adVisits") else
                 "아직 키워드가 붙은 광고 방문이 없습니다, 네이버 '자동 추적 URL 파라미터'가 켜져 있는지 확인해 주세요."),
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


REPEAT_ALERT_VISITS = 10   # 반복 클릭 의심 방문이 이만큼 넘고
REPEAT_ALERT_SHARE = 0.05  # 광고 방문의 5% 를 넘으면 경고


def health(info: dict, kw_clicks: float, now=None, kw_cost: float = 0) -> list[dict]:
    """문의 추적이 제대로 도는지, 코드가 빠졌거나, 네이버 '자동 추적 URL 파라미터'가 꺼졌거나, 광고 도착 페이지에 코드가 없는 것."""
    import datetime as dt
    out: list[dict] = []
    if not info:
        return out
    now = now or dt.datetime.now(dt.timezone.utc)
    t = info.get("total") or {}
    try:
        seen = dt.datetime.fromisoformat(str(info.get("lastSeen") or "").replace("Z", "+00:00"))
    except ValueError:
        seen = None
    if seen and (now - seen).total_seconds() > STALE_HOURS * 3600:
        out.append({"level": "높음", "title": f"문의 추적 신호가 {int((now - seen).total_seconds() // 86400)}일째 없음",
                    "detail": "홈페이지에서 유어팀 추적 코드가 빠졌을 수 있습니다 (홈페이지 수정 · 테마 변경 때 자주 생김). "
                              "그동안의 문의는 세지 못했습니다. 운영 콘솔의 '문의 추적'에서 코드를 다시 붙여 주세요."})
        return out
    rep = info.get("repeat") or {}
    rv, ad_v = int(rep.get("visits") or 0), (info.get("total") or {}).get("adVisits", 0)
    if rv >= REPEAT_ALERT_VISITS and ad_v and rv >= ad_v * REPEAT_ALERT_SHARE:
        cpc = kw_cost / kw_clicks if kw_clicks else 0
        out.append({"level": "주의", "title": f"같은 곳에서 반복된 광고 클릭 의심 {rv:,}회",
                    "detail": f"같은 인터넷 주소에서 하루에 광고를 3번 이상 누르고 문의는 한 번도 하지 않은 경우가 {int(rep.get('sources') or 0)}곳 · {rv:,}회 있었습니다"
                              + (f" (광고비 약 {round(rv * cpc):,}원 어림)" if cpc else "")
                              + f". 경쟁 업체나 자동 프로그램일 수 있습니다. 날짜: {', '.join(rep.get('days') or [])}. "
                              "네이버 광고 고객센터에 해당 날짜의 부정클릭 조사를 요청하고, 계속되면 노출 지역 · 시간을 좁혀 보세요."})
    if kw_clicks < CLICKS_FOR_CHECK:
        return out
    ad, naver = t.get("adVisits", 0), t.get("naverVisits", 0)
    if ad == 0 and naver > 0:
        out.append({"level": "주의", "title": "어느 키워드로 왔는지 모르는 방문만 들어옴",
                    "detail": f"광고 클릭은 {round(kw_clicks):,}번인데 키워드 정보가 붙은 방문이 없습니다. "
                              "네이버 광고시스템에서 '자동 추적 URL 파라미터'가 꺼져 있을 가능성이 큽니다. 켜야 키워드별 문의를 셀 수 있습니다."})
    elif ad + naver < kw_clicks * 0.2:
        out.append({"level": "주의", "title": "광고로 온 방문이 너무 적게 잡힘",
                    "detail": f"광고 클릭 {round(kw_clicks):,}번 중 잡힌 방문은 {ad + naver:,}번뿐입니다. "
                              "광고가 도착하는 페이지(스마트스토어 · 다른 홈페이지 등)에 추적 코드가 없을 수 있습니다. 광고 연결 주소를 확인해 주세요."})
    return out


def negative_queries(info: dict, items: list[Item], group_names: dict, existing: set[str]) -> list[dict]:
    """광고로 여러 번 들어왔는데 문의가 한 번도 없는 검색어 → 제외 키워드 후보 (사람이 확인).
    평소 '방문당 문의율'로 보면 문의가 2건은 났어야 하는 검색어만."""
    t = info.get("total") or {}
    visits, leads = t.get("adVisits", 0), t.get("adLeads", 0)
    if not info.get("used") or not visits or not leads:
        return []
    rate = leads / visits
    cpc: dict[str, list[float]] = {}
    for it in items:
        if it.level == "keyword" and it.adgroup_id:
            a = cpc.setdefault(it.adgroup_id, [0.0, 0.0])
            a[0] += it.cost
            a[1] += it.clk
    out = []
    for q in info.get("_queries") or []:
        term, gid = str(q.get("q") or "").strip(), q.get("adgroupId") or ""
        if not term or q.get("leads") or term.replace(" ", "") in existing or gid not in group_names:
            continue
        if q.get("visits", 0) * rate < 2:
            continue
        c, k = cpc.get(gid, [0.0, 0.0])
        camp, gname = group_names[gid]
        out.append({"term": term, "campaign": camp, "adgroup": gname, "adgroupId": gid,
                    "cost": round(q["visits"] * (c / k if k else 0)), "clk": int(q["visits"]), "kind": "lead",
                    "reason": f"광고로 {int(q['visits'])}번 들어왔는데 문의 0건 (평소라면 {q['visits'] * rate:.1f}건), 문의 추적 기준 · 사람이 확인"})
    return sorted(out, key=lambda x: -x["cost"])[:15]


SEG_MIN_LEADS = 10     # 시간대 · 기기를 나눠 말하려면 광고 문의가 이 정도는 있어야 (나누면 칸마다 몇 건 안 됨)
SEG_MIN_SHARE = 0.1    # 광고비의 10% 넘게 쓰는 구간만 말함
DEVICE_KEY = {"PC": "p", "모바일": "m", "P": "p", "M": "m"}


def segment_leads(info: dict, breakdown: dict, off: list[int] | None = None) -> list[dict]:
    """시간대 · 기기별 광고비(네이버)와 문의 수(우리 추적)를 맞대 '돈만 쓰는 구간'을 찾음. breakdown 줄에 leads 도 붙임."""
    out: list[dict] = []
    if not info or not breakdown:
        return out
    hours = info.get("byHour") or []
    rows = breakdown.get("hour") or []
    if len(hours) == 24 and rows:
        for r in rows:
            try:
                r["leads"] = int(hours[int(r["key"]) % 24])
            except (ValueError, TypeError):
                pass
        if off:            # 지금은 안 나가는 시간은 제안에서 뺌 (표의 문의 수는 그대로)
            rows, hours = [r for r in rows if int(r["key"]) not in off], [0 if h in off else n for h, n in enumerate(hours)]
        total_leads, total_cost = sum(hours), sum(r["cost"] for r in rows)
        if total_leads >= SEG_MIN_LEADS and total_cost > 0:
            blocks: dict[int, list[float]] = {}
            for r in rows:
                b = blocks.setdefault(int(r["key"]) // 4, [0.0, 0.0])
                b[0] += r["cost"]
                b[1] += r.get("leads", 0)
            name = lambda b: f"{b * 4}~{b * 4 + 3}시"
            bad = [(b, c, n) for b, (c, n) in sorted(blocks.items())
                   if c / total_cost >= SEG_MIN_SHARE and n == 0 and c / total_cost * total_leads >= 2]
            good = [(b, c, n) for b, (c, n) in sorted(blocks.items())
                    if c / total_cost >= SEG_MIN_SHARE and n >= 3 and (n / total_leads) >= (c / total_cost) * 1.5]
            if bad:
                out.append({"type": "hour", "title": f"시간대: {', '.join(name(b) for b, _, _ in bad)} 은 광고비만 쓰고 문의 0건",
                            "detail": f"이 시간대 광고비 {sum(c for _, c, _ in bad):,.0f}원 (전체의 {round(sum(c for _, c, _ in bad) / total_cost * 100)}%)인데 "
                                      f"광고로 온 문의는 한 건도 없었습니다 (전체 문의 {total_leads}건). 광고 노출 시간에서 빼거나 시간대 입찰 가중치를 50% 정도로 낮추는 것을 추천합니다."})
            if good:
                out.append({"type": "hour", "title": f"시간대: {', '.join(name(b) for b, _, _ in good)} 에 문의가 몰림",
                            "detail": "광고비 비중보다 문의 비중이 1.5배 넘게 큰 시간대입니다. 이 시간대 입찰 가중치를 120% 정도로 올리거나 예산이 이때 떨어지지 않게 하세요. "
                                      + ", ".join(f"{name(b)} 광고비 {round(c / total_cost * 100)}% · 문의 {round(n / total_leads * 100)}%" for b, c, n in good)})
    dev = info.get("byDevice") or {}
    drows = breakdown.get("device") or []
    if dev and drows:
        cost = {}
        for r in drows:
            k = DEVICE_KEY.get(str(r["key"]))
            if k:
                cost[k] = cost.get(k, 0) + r["cost"]
                r["leads"] = int((dev.get(k) or {}).get("leads") or 0)
        leads = {k: int((dev.get(k) or {}).get("leads") or 0) for k in ("m", "p")}
        tc, tl = sum(cost.values()), sum(leads.values())
        label = {"m": "모바일", "p": "PC"}
        if tc > 0 and tl >= SEG_MIN_LEADS and all(cost.get(k, 0) / tc >= SEG_MIN_SHARE for k in ("m", "p")):
            cpl = {k: cost[k] / leads[k] if leads[k] else None for k in ("m", "p")}
            for k, o in (("m", "p"), ("p", "m")):
                if leads[k] == 0 and cost[k] / tc * tl >= 2:
                    out.append({"type": "device", "title": f"기기: {label[k]} 광고비 {cost[k]:,.0f}원인데 문의 0건",
                                "detail": f"{label[o]}에서는 문의 {leads[o]}건이 났습니다. 네이버 광고그룹의 {label[k]} 입찰 가중치를 50% 정도로 낮추는 것을 추천합니다."})
                    break
                if cpl[k] and cpl[o] and cpl[k] >= cpl[o] * 1.5:
                    w = round(max(50, min(100, cpl[o] / cpl[k] * 100)) / 10) * 10
                    out.append({"type": "device", "title": f"기기: {label[k]} 문의가 {round(cpl[k] / cpl[o], 1)}배 비쌈",
                                "detail": f"문의 1건에 {label[k]} {cpl[k]:,.0f}원 · {label[o]} {cpl[o]:,.0f}원. "
                                          f"{label[k]} 입찰 가중치를 {w}% 정도로 낮추면 같은 광고비로 문의를 더 받을 수 있습니다."})
                    break
    return out


def lead_positive_queries(info: dict, items: list[Item], group_names: dict, existing: set[str]) -> list[dict]:
    """문의로 이어진 검색어 중 아직 키워드로 등록하지 않은 것 → 새 키워드 후보 (그 광고그룹에, 사람이 확인 후 등록).
    등록하면 그 말에 입찰가를 따로 걸 수 있어 문의를 더 받을 수 있음."""
    registered = {it.name.replace(" ", "") for it in items if it.level == "keyword"} | existing
    out = []
    for q in info.get("_queries") or []:
        term, gid = str(q.get("q") or "").strip(), q.get("adgroupId") or ""
        if not term or len(term) > 40 or int(q.get("leads") or 0) < 2 or gid not in group_names or term.replace(" ", "") in registered:
            continue
        camp, gname = group_names[gid]
        out.append({"term": term, "campaign": camp, "adgroup": gname, "adgroupId": gid, "clk": int(q.get("visits") or 0),
                    "cost": 0, "ctr": 0, "leads": int(q["leads"]), "kind": "lead",   # 사람이 확인 후 등록 (자동 운영의 새 키워드 시험에서 뺌, 바깥 신호라서)
                    "reason": f"광고로 {int(q.get('visits') or 0)}번 들어와 문의 {int(q['leads'])}건, 키워드로 등록하면 입찰가를 따로 걸 수 있음"})
    return sorted(out, key=lambda x: (-x["leads"], -x["clk"]))[:10]
