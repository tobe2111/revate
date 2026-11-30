"""한 광고주 계정의 최근 성과를 모아 보고서(dict)를 만듭니다."""

from __future__ import annotations

import datetime as dt

from alerts import find_alerts
from ai import suggest_ad_copy
from analyze import Item, Settings, analyze, evaluate, judge_efficiency, won
from insights import (breakdown_rows, low_ctr_ads, negative_candidates, parse_search_terms,
                      segment_insights, weekday_rows)
from naver_api import NaverAds, NaverAdsError, to_num
from tracking import assess

KEYWORD_CAMPAIGN_TYPES = {"WEB_SITE", "POWER_CONTENTS", "BRAND_SEARCH", "PLACE"}
PERIOD_DAYS = 14          # 판정에 쓰는 기간 (어제까지 14일)
TABLE_LIMIT = 300         # 보고서에 담을 최대 줄 수 (광고비 큰 순)


def _active(obj: dict) -> bool:
    return str(obj.get("status", "")).upper() not in {"DELETED"} and not obj.get("delFlag")


def _fill(item: Item, st: dict | None) -> Item:
    st = st or {}
    item.imp = to_num(st.get("impCnt"))
    item.clk = to_num(st.get("clkCnt"))
    item.cost = to_num(st.get("salesAmt"))
    item.conv = to_num(st.get("ccnt"))
    item.sales = to_num(st.get("convAmt"))
    item.rank = to_num(st.get("avgRnk"))
    return item


def _has_activity(it: Item) -> bool:
    return it.cost > 0 or it.imp > 0


def daily_profit(cost: float, sales: float, s: Settings) -> float:
    cost = cost * (1.1 if s.vat else 1)
    return sales * (1 - s.organic / 100) * (s.margin / 100) - cost


def period_sum(rows: list[dict]) -> dict:
    keys = ("cost", "sales", "clk", "conv", "profit")
    return {k: round(sum(r.get(k, 0) for r in rows), 1 if k == "conv" else None) for k in keys}


def month_range(year: int, month: int) -> tuple[dt.date, dt.date]:
    first = dt.date(year, month, 1)
    nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
    return first, nxt - dt.timedelta(days=1)


def previous_month(today: dt.date) -> tuple[int, int]:
    last = today.replace(day=1) - dt.timedelta(days=1)
    return last.year, last.month


def add_baseline(api: NaverAds, report: dict, started_at: str, s: Settings) -> None:
    """성과 증명: 서비스 시작 전 30일 하루 평균 vs 최근 기간 하루 평균."""
    try:
        start = dt.date.fromisoformat(str(started_at)[:10])
    except ValueError:
        return
    ids = report.get("_campaign_ids") or []
    p = report["period"]
    t = report["totals"]
    days = max(1, p["days"])
    report["recentPerDay"] = {k: round(t[k] / days) for k in ("cost", "sales", "clk")}
    report["recentPerDay"]["profit"] = 0 if report.get("mode") == "efficiency" else round(t["profit"] / days)
    if not ids or start > dt.date.fromisoformat(p["since"]):
        # 시작한 지 아직 14일이 안 됐으면 비교하지 않음 (같은 기간이 섞임)
        return
    until = start - dt.timedelta(days=1)
    since = until - dt.timedelta(days=29)
    st = api.stats(report["client"]["id"], ids, since.isoformat(), until.isoformat())
    cost = sum(to_num(v.get("salesAmt")) for v in st.values())
    sales = sum(to_num(v.get("convAmt")) for v in st.values())
    clk = sum(to_num(v.get("clkCnt")) for v in st.values())
    report["baseline"] = {
        "since": since.isoformat(), "until": until.isoformat(), "days": 30,
        "perDay": {"cost": round(cost * (1.1 if s.vat else 1) / 30), "sales": round(sales / 30), "clk": round(clk / 30),
                   "profit": 0 if report.get("mode") == "efficiency" else round(daily_profit(cost, sales, s) / 30)},
    }


def build_monthly(api: NaverAds, client: dict, s: Settings, year: int, month: int) -> dict:
    """지난달 한 달 보고서 (월말 보고서용). 전달과 비교 숫자도 담습니다."""
    since, until = month_range(year, month)
    rep = build_report(api, client, s, until + dt.timedelta(days=1), since=since, until=until, kind="monthly")
    py, pm = (year - 1, 12) if month == 1 else (year, month - 1)
    ps, pu = month_range(py, pm)
    ids = rep.pop("_campaign_ids")
    pst = api.stats(client["id"], ids, ps.isoformat(), pu.isoformat()) if ids else {}
    cost = sum(to_num(v.get("salesAmt")) for v in pst.values())
    sales = sum(to_num(v.get("convAmt")) for v in pst.values())
    rep["prevMonth"] = {
        "month": f"{py}-{pm:02d}",
        "cost": round(cost * (1.1 if s.vat else 1)), "sales": round(sales),
        "clk": round(sum(to_num(v.get("clkCnt")) for v in pst.values())),
        "conv": round(sum(to_num(v.get("ccnt")) for v in pst.values()), 1),
        "profit": 0 if rep["mode"] == "efficiency" else round(daily_profit(cost, sales, s)),
    }
    rep["month"] = f"{year}-{month:02d}"
    return rep


def _round10(v: float) -> float:
    return max(70.0, round(v / 10) * 10)          # 네이버 최소 입찰가 70원, 10원 단위


def suggest_bids(api: NaverAds, cid: str, items: list[Item], s: Settings) -> None:
    """감액·증액 키워드에 구체적인 추천 입찰가를 붙입니다 (한 번에 ±30% 를 넘지 않음).
    1~2위인데 감액 → 3위에 필요한 예상 입찰가, 4위 아래인데 증액 → 2칸 위 순위의 예상 입찰가.
    예상치를 못 받으면 지금 입찰가 ± 조정폭."""
    cands = [it for it in items if it.level == "keyword" and it.bid > 0 and it.verdict in ("감액", "증액")]
    targets = {}
    for it in cands:
        if it.verdict == "감액" and it.rank and it.rank <= 2:
            targets[it.id] = 3
        elif it.verdict == "증액" and it.rank and it.rank > 3:
            targets[it.id] = max(1, round(it.rank) - 2)
    est = {}
    if targets:
        try:
            est = api.position_bids(cid, targets)
        except NaverAdsError:
            est = {}
    for it in cands:
        lo, hi = it.bid * 0.7, it.bid * 1.3
        if it.id in est:
            target = est[it.id]
            if it.verdict == "감액" and target < it.bid:
                it.suggested_bid = _round10(max(lo, target))
                it.note = (it.note + " · " if it.note else "") + f"3위 예상 입찰가 {round(target):,}원 (지금 {round(it.bid):,}원)"
                continue
            if it.verdict == "증액" and target > it.bid:
                it.suggested_bid = _round10(min(hi, target))
                it.note = (it.note + " · " if it.note else "") + f"{targets[it.id]}위 예상 입찰가 {round(target):,}원"
                continue
        step = s.step if it.verdict == "증액" else -s.step
        it.suggested_bid = _round10(it.bid * (1 + step))
    for it in cands:
        if it.suggested_bid:
            it.action = f"입찰가 {round(it.bid):,}원 → {round(it.suggested_bid):,}원"


def _extras(api, cid, s, result, daily, camp_name, group_names, product_items, text_ads,
            since: str, until: str, until_date: dt.date, use_ai: bool, diagnostics: list[str]) -> dict:
    """요일·시간대·기기 / 쇼핑 상품 / 광고 문구 / 제외 키워드. 하나가 실패해도 나머지는 계속."""
    profit_mode = result["mode"] == "profit"
    insights: list[dict] = []
    out: dict = {"insights": insights}

    def soft(label, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 — 부가 분석은 실패해도 리포트는 나가야 함
            diagnostics.append(f"{label} 실패: {type(e).__name__}")
            return None

    # 요일(일별 추이로) · 시간대 · 기기
    breakdown = {"weekday": weekday_rows(daily, s)}
    if camp_name:
        hour = soft("시간대 분석", lambda: api.stats_breakdown(cid, list(camp_name), since, until, "hh24"))
        if hour:
            breakdown["hour"] = breakdown_rows(hour, s, "hour")
        dev = soft("기기 분석", lambda: api.stats_breakdown(cid, list(camp_name), since, until, "pcMblTp"))
        if dev:
            breakdown["device"] = breakdown_rows(dev, s, "device")
    out["breakdown"] = breakdown
    if profit_mode:
        for k in ("device", "weekday", "hour"):
            if breakdown.get(k):
                insights += segment_insights(breakdown[k], k, s)

    # 추천 입찰가: 감액·증액 키워드마다 구체적인 금액
    soft("추천 입찰가", lambda: suggest_bids(api, cid, result["items"], s))

    # 쇼핑 상품별
    if product_items:
        def products():
            pst = api.stats(cid, [p.id for p in product_items], since, until)
            items = [it for it in (_fill(p, pst.get(p.id)) for p in product_items) if _has_activity(it)]
            for it in items:
                evaluate(it, s)
            if not profit_mode:
                judge_efficiency(items, s)
            items.sort(key=lambda it: it.cost, reverse=True)
            return items
        prods = soft("쇼핑 상품 분석", products) or []
        out["shoppingProducts"] = [p.to_dict() for p in prods[:200]]
        losers = [p for p in prods if p.verdict == "중단 검토"]
        if losers:
            insights.append({"type": "shopping", "title": f"손해 보는 쇼핑 상품 {len(losers)}개",
                             "detail": f"광고비 {won(sum(p.cost for p in losers))} · 예) "
                                       + ", ".join(p.name for p in losers[:3])})

    # 광고 문구
    if text_ads:
        def copy():
            ast = api.stats(cid, [a["adId"] for a in text_ads], since, until)
            for a in text_ads:
                a["imp"] = to_num((ast.get(a["adId"]) or {}).get("impCnt"))
                a["clk"] = to_num((ast.get(a["adId"]) or {}).get("clkCnt"))
            cands = low_ctr_ads(text_ads)
            sugg = suggest_ad_copy(cands) if use_ai else {}
            return [{k: c[k] for k in ("adId", "campaign", "adgroup", "headline", "description", "ctr", "groupCtr")}
                    | {"suggestions": sugg.get(c["adId"], [])} for c in cands]
        ad_copy = soft("광고 문구 분석", copy) or []
        if ad_copy:
            out["adCopy"] = ad_copy
            insights.append({"type": "adcopy", "title": f"클릭률이 낮은 광고 문구 {len(ad_copy)}개",
                             "detail": "같은 광고그룹 평균보다 30% 이상 덜 눌립니다. 새 문구 제안을 확인해보세요."})

    # 검색어 → 제외 키워드 후보 (어제·그제 검색어 보고서)
    def negatives():
        terms = []
        for back in (0, 1):
            day = (until_date - dt.timedelta(days=back)).isoformat()
            terms += parse_search_terms(api.stat_report(cid, "EXPKEYWORD", day))
        if not terms:
            diagnostics.append("검색어 보고서가 비었거나 형식을 읽지 못함")
        items = [it.to_dict() for it in result["items"]]
        return negative_candidates(terms, items, group_names, s)
    neg = soft("검색어 분석", negatives) or []
    if neg:
        out["negativeKeywords"] = neg
        insights.append({"type": "negative", "title": f"제외 키워드 후보 {len(neg)}개",
                         "detail": f"살 사람이 아닐 가능성이 큰 검색어로 {won(sum(n['cost'] for n in neg))}가 나갔습니다. "
                                   f"예) {', '.join(n['term'] for n in neg[:3])}"})
    return out


def build_report(api: NaverAds, client: dict, s: Settings, today: dt.date, *,
                 since: dt.date | None = None, until: dt.date | None = None, kind: str = "daily",
                 use_ai: bool = True) -> dict:
    """kind=daily: 어제까지 14일 (매일 리포트) / kind=monthly: since~until 기간 (월말 보고서)."""
    cid = client["id"]
    until = until or today - dt.timedelta(days=1)
    since = since or until - dt.timedelta(days=PERIOD_DAYS - 1)
    days = (until - since).days + 1
    d = lambda x: x.isoformat()

    campaigns = [c for c in api.campaigns(cid) if _active(c)]
    camp_name = {c["nccCampaignId"]: c.get("name", "") for c in campaigns}

    # 광고그룹·키워드 구조
    kw_items: list[Item] = []
    group_items: list[Item] = []
    existing_kw: set[str] = set()
    group_names: dict[str, tuple[str, str]] = {}
    product_items: list[Item] = []
    text_ads: list[dict] = []
    landing_urls: list[str] = []
    ads_failed = False
    diagnostics: list[str] = []
    for c in campaigns:
        keyword_type = c.get("campaignTp") in KEYWORD_CAMPAIGN_TYPES
        for g in api.adgroups(cid, c["nccCampaignId"]):
            if not _active(g):
                continue
            gname = g.get("name", "")
            group_names[g["nccAdgroupId"]] = (camp_name[c["nccCampaignId"]], gname)
            if kind == "daily":
                try:
                    for a in api.ads(cid, g["nccAdgroupId"]):
                        if not _active(a):
                            continue
                        ad, ref = a.get("ad") or {}, a.get("referenceData") or {}
                        for dev in ("pc", "mobile"):          # 광고가 연결된 페이지 (전환 추적 점검용)
                            if isinstance(ad.get(dev), dict) and ad[dev].get("final"):
                                landing_urls.append(ad[dev]["final"])
                        if "SHOPPING" in str(a.get("type", "")).upper():
                            product_items.append(Item(
                                id=a["nccAdId"], name=ref.get("productName") or ad.get("productName") or a["nccAdId"],
                                level="product", campaign=camp_name[c["nccCampaignId"]], adgroup=gname,
                                campaign_id=c["nccCampaignId"], adgroup_id=g["nccAdgroupId"]))
                        elif ad.get("headline"):
                            text_ads.append({"adId": a["nccAdId"], "campaign": camp_name[c["nccCampaignId"]],
                                             "adgroup": gname, "headline": ad.get("headline", ""),
                                             "description": ad.get("description", "")})
                except NaverAdsError:
                    ads_failed = True
            kws = [k for k in api.keywords(cid, g["nccAdgroupId"]) if _active(k)] if keyword_type else []
            if kws:
                for k in kws:
                    existing_kw.add(k.get("keyword", "").replace(" ", ""))
                    kw_items.append(Item(
                        id=k["nccKeywordId"], name=k.get("keyword", ""), level="keyword",
                        campaign=camp_name[c["nccCampaignId"]], adgroup=gname,
                        bid=to_num(g.get("bidAmt") if k.get("useGroupBidAmt") else k.get("bidAmt")),
                        campaign_id=c["nccCampaignId"], adgroup_id=g["nccAdgroupId"],
                        use_group_bid=bool(k.get("useGroupBidAmt")),
                    ))
            else:   # 쇼핑검색 등 키워드가 없는 광고그룹은 그룹 단위로 판단
                group_items.append(Item(id=g["nccAdgroupId"], name=gname, level="adgroup",
                                        campaign=camp_name[c["nccCampaignId"]], adgroup=gname,
                                        bid=to_num(g.get("bidAmt")), campaign_id=c["nccCampaignId"],
                                        adgroup_id=g["nccAdgroupId"]))

    # 기간 성과
    targets = kw_items + group_items
    st = api.stats(cid, [i.id for i in targets], d(since), d(until)) if targets else {}
    items = [it for it in (_fill(i, st.get(i.id)) for i in targets) if _has_activity(it)]
    result = analyze(items, s)

    # 캠페인별
    cst = api.stats(cid, list(camp_name), d(since), d(until)) if camp_name else {}
    camp_items = [evaluate(_fill(Item(id=k, name=v, level="campaign", campaign=v), cst.get(k)), s)
                  for k, v in camp_name.items()]
    camp_items = sorted([c for c in camp_items if _has_activity(c)], key=lambda c: c.cost, reverse=True)

    # 일별 추이 (캠페인 합계)
    daily = []
    for i in range(days):
        day = since + dt.timedelta(days=i)
        ds = api.stats(cid, list(camp_name), d(day), d(day)) if camp_name else {}
        cost = sum(to_num(v.get("salesAmt")) for v in ds.values())
        sales = sum(to_num(v.get("convAmt")) for v in ds.values())
        clk = sum(to_num(v.get("clkCnt")) for v in ds.values())
        conv = sum(to_num(v.get("ccnt")) for v in ds.values())
        daily.append({"date": d(day), "cost": round(cost * (1.1 if s.vat else 1)), "sales": round(sales),
                      "clk": round(clk), "conv": round(conv, 1), "profit": round(daily_profit(cost, sales, s))})
    yesterday = daily[-1] if daily else {"cost": 0, "sales": 0, "clk": 0, "profit": 0}

    # 새 키워드 추천: 잘 되는 키워드를 힌트로 연관 키워드 조회
    suggestions = []
    hints = [it.name for it in sorted(result["items"], key=lambda x: x.real, reverse=True)
             if it.level == "keyword" and it.verdict in ("증액", "유지")][:3] if kind == "daily" else []
    if hints:
        try:
            for r in api.related_keywords(cid, hints):
                kw = r.get("relKeyword", "")
                if not kw or kw.replace(" ", "") in existing_kw:
                    continue
                vol = to_num(r.get("monthlyPcQcCnt")) + to_num(r.get("monthlyMobileQcCnt"))
                suggestions.append({"keyword": kw, "monthly": round(vol), "comp": r.get("compIdx", "")})
        except Exception:     # 추천은 실패해도 보고서는 보냄
            suggestions = []
        suggestions.sort(key=lambda x: x["monthly"], reverse=True)
        suggestions = suggestions[:10]

    alerts = (find_alerts(daily, has_conversion=result["mode"] == "profit", bizmoney=api.bizmoney(cid))
              if kind == "daily" else [])
    if result["mode"] == "efficiency":   # 이익을 모르는 계정은 일별 이익도 표시하지 않음
        for row in daily:
            row["profit"] = 0
    # 주간 비교: 최근 7일 vs 그 전 7일
    weekly = ({"this": period_sum(daily[-7:]), "prev": period_sum(daily[-14:-7])}
              if kind == "daily" and len(daily) >= 14 else None)

    extra = {}
    if kind == "daily":
        if ads_failed:
            diagnostics.append("소재 목록 일부를 못 가져옴")
        extra = _extras(api, cid, s, result, daily, camp_name, group_names, product_items, text_ads,
                        d(since), d(until), until, use_ai, diagnostics)
        try:
            extra["tracking"] = assess(landing_urls, result["mode"] == "profit")
        except Exception as e:  # noqa: BLE001
            diagnostics.append(f"전환 추적 점검 실패: {type(e).__name__}")
        tr = extra.get("tracking") or {}
        if tr.get("status") in ("missing", "broken"):
            extra.setdefault("insights", []).insert(0, {
                "type": "tracking", "title": "전환 추적 " + ("미설치" if tr["status"] == "missing" else "점검 필요"),
                "detail": tr["summary"]})

    if getattr(api, "no_conv_amt", False):
        diagnostics.append("네이버가 전환매출(convAmt)을 주지 않아 매출 기준 판단이 제한됨 — API 필드 확인 필요")
    all_items: list[Item] = result.pop("items")
    return {
        **extra,
        "diagnostics": diagnostics,
        "client": {"id": cid, "name": client.get("name", "")},
        "generatedAt": dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(timespec="minutes"),
        "kind": kind,
        "period": {"since": d(since), "until": d(until), "days": days},
        "settings": {"margin": s.margin, "organic": s.organic, "minClicks": s.min_clicks, "vat": s.vat,
                     "upRatio": s.up_ratio, "downRatio": s.down_ratio, "step": s.step},
        **result,
        "itemCount": len(all_items),
        "items": [it.to_dict() for it in all_items[:TABLE_LIMIT]],
        "campaigns": [c.to_dict() for c in camp_items],
        "daily": daily,
        "yesterday": yesterday,
        "suggestions": suggestions,
        "alerts": alerts,
        "hints": hints,
        "weekly": weekly,
        "_campaign_ids": list(camp_name),      # 내부용 (업로드 전에 뺌)
    }
