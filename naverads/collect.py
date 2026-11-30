"""한 광고주 계정의 최근 성과를 모아 보고서(dict)를 만듭니다."""

from __future__ import annotations

import datetime as dt

from alerts import find_alerts
from analyze import Item, Settings, analyze, evaluate
from naver_api import NaverAds, to_num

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


def build_report(api: NaverAds, client: dict, s: Settings, today: dt.date, *,
                 since: dt.date | None = None, until: dt.date | None = None, kind: str = "daily") -> dict:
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
    for c in campaigns:
        keyword_type = c.get("campaignTp") in KEYWORD_CAMPAIGN_TYPES
        for g in api.adgroups(cid, c["nccCampaignId"]):
            if not _active(g):
                continue
            gname = g.get("name", "")
            kws = [k for k in api.keywords(cid, g["nccAdgroupId"]) if _active(k)] if keyword_type else []
            if kws:
                for k in kws:
                    existing_kw.add(k.get("keyword", "").replace(" ", ""))
                    kw_items.append(Item(
                        id=k["nccKeywordId"], name=k.get("keyword", ""), level="keyword",
                        campaign=camp_name[c["nccCampaignId"]], adgroup=gname,
                        bid=to_num(g.get("bidAmt") if k.get("useGroupBidAmt") else k.get("bidAmt")),
                    ))
            else:   # 쇼핑검색 등 키워드가 없는 광고그룹은 그룹 단위로 판단
                group_items.append(Item(id=g["nccAdgroupId"], name=gname, level="adgroup",
                                        campaign=camp_name[c["nccCampaignId"]], adgroup=gname,
                                        bid=to_num(g.get("bidAmt"))))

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

    all_items: list[Item] = result.pop("items")
    return {
        "client": {"id": cid, "name": client.get("name", "")},
        "generatedAt": dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(timespec="minutes"),
        "kind": kind,
        "period": {"since": d(since), "until": d(until), "days": days},
        "settings": {"margin": s.margin, "organic": s.organic, "minClicks": s.min_clicks, "vat": s.vat},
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
        **({"_campaign_ids": list(camp_name)} if kind == "monthly" else {}),
    }
