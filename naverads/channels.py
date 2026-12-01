"""네이버 외 매체 — 메타(인스타·페이스북)·구글 광고, 스마트스토어 실제 매출.

키가 없거나 고객사에 계정 번호가 연결되지 않았으면 아무것도 하지 않습니다(None).
모두 표준 라이브러리 HTTP 로 부르고, 실패하면 예외를 던집니다(부르는 쪽에서 감쌈).

필요한 값 (GitHub Secrets)
  메타    META_ACCESS_TOKEN               비즈니스 관리자 → 시스템 사용자 토큰 (ads_read 권한)
  구글    GOOGLE_ADS_DEVELOPER_TOKEN, GOOGLE_ADS_CLIENT_ID, GOOGLE_ADS_CLIENT_SECRET,
          GOOGLE_ADS_REFRESH_TOKEN, GOOGLE_ADS_LOGIN_CUSTOMER_ID(관리자 계정 번호, 숫자만)
  스토어  SMARTSTORE_APPS                 {"네이버고객번호": {"clientId": "...", "clientSecret": "..."}} (JSON)
고객사별 계정 번호(메타 광고 계정 ID·구글 고객 ID)는 홈페이지 광고 자동화 화면에서 넣습니다.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import time
import urllib.parse
import urllib.request

from analyze import Item, Settings, evaluate, judge_efficiency, pct, won

META_VERSION = os.environ.get("META_API_VERSION", "").strip() or "v26.0"   # v21.0 은 2027-01-21 에 메타가 없앰
GOOGLE_VERSION = os.environ.get("GOOGLE_ADS_API_VERSION", "").strip() or "v21"
PURCHASE_TYPES = ("omni_purchase", "purchase", "offsite_conversion.fb_pixel_purchase")
KST = dt.timezone(dt.timedelta(hours=9))


def _http(url: str, *, data: bytes | None = None, headers: dict | None = None, method: str | None = None,
          opener=None, timeout: int = 60):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8")
        return json.loads(raw) if raw else None


def summarize(rows: list[dict], s: Settings) -> dict:
    """[{date, campaign, cost, clk, imp, conv, sales}] → {totals, campaigns, daily} (+판정)."""
    camps: dict[str, Item] = {}
    daily: dict[str, dict] = {}
    for r in rows:
        it = camps.setdefault(r["campaign"], Item(id=r["campaign"], name=r["campaign"], level="campaign",
                                                  campaign=r["campaign"]))
        it.cost += r["cost"]; it.clk += r["clk"]; it.imp += r["imp"]; it.conv += r["conv"]; it.sales += r["sales"]
        d = daily.setdefault(r["date"], {"date": r["date"], "cost": 0.0, "sales": 0.0})
        d["cost"] += r["cost"]; d["sales"] += r["sales"]
    items = list(camps.values())
    has_conv = any(i.conv > 0 or i.sales > 0 for i in items)
    for it in items:
        evaluate(it, s)
    if not has_conv:
        judge_efficiency(items, s)
    items.sort(key=lambda i: i.cost, reverse=True)
    cost = sum(i.cost for i in items)
    sales = sum(i.sales for i in items)
    m = s.margin / 100
    return {
        "mode": "profit" if has_conv else "efficiency",
        "totals": {"cost": round(cost), "clk": round(sum(i.clk for i in items)), "imp": round(sum(i.imp for i in items)),
                   "conv": round(sum(i.conv for i in items), 1), "sales": round(sales),
                   "roas": round(sales / cost, 3) if cost else 0,
                   "profit": round(sum(i.profit for i in items)) if has_conv else 0},
        "campaigns": [{"name": i.name, "cost": round(i.cost), "clk": round(i.clk), "conv": round(i.conv, 1),
                       "sales": round(i.sales), "roas": round(i.sales / i.cost, 3) if i.cost else 0,
                       "profit": round(i.profit), "verdict": i.verdict, "action": i.action} for i in items[:50]],
        "daily": [{"date": k, "cost": round(v["cost"]), "sales": round(v["sales"]),
                   "profit": round(v["sales"] * (1 - s.organic / 100) * (1 - s.refund / 100) * m
                                   - v["cost"] * (1.1 if s.vat else 1)) if has_conv else 0}
                  for k, v in sorted(daily.items())],
    }


# ───────── 메타 ─────────
def _pick(actions: list[dict] | None) -> float:
    vals = {a.get("action_type"): float(a.get("value", 0) or 0) for a in actions or []}
    for t in PURCHASE_TYPES:          # 같은 구매가 여러 이름으로 잡히므로 하나만
        if t in vals:
            return vals[t]
    return 0.0


def meta_rows(account_id: str, since: str, until: str, token: str, opener=None) -> list[dict]:
    acct = account_id if account_id.startswith("act_") else f"act_{account_id}"
    params = {"level": "campaign", "time_increment": 1, "limit": 500,
              "fields": "campaign_name,spend,clicks,impressions,actions,action_values",
              "time_range": json.dumps({"since": since, "until": until}), "access_token": token}
    url = f"https://graph.facebook.com/{META_VERSION}/{acct}/insights?" + urllib.parse.urlencode(params)
    rows = []
    for _ in range(50):              # 쪽 넘기기
        res = _http(url, opener=opener) or {}
        for r in res.get("data", []):
            rows.append({"date": r.get("date_start", ""), "campaign": r.get("campaign_name", ""),
                         "cost": float(r.get("spend", 0) or 0), "clk": float(r.get("clicks", 0) or 0),
                         "imp": float(r.get("impressions", 0) or 0),
                         "conv": _pick(r.get("actions")), "sales": _pick(r.get("action_values"))})
        url = (res.get("paging") or {}).get("next")
        if not url:
            break
    return rows


# ───────── 구글 ─────────
def google_access_token(opener=None) -> str:
    data = urllib.parse.urlencode({
        "client_id": os.environ["GOOGLE_ADS_CLIENT_ID"], "client_secret": os.environ["GOOGLE_ADS_CLIENT_SECRET"],
        "refresh_token": os.environ["GOOGLE_ADS_REFRESH_TOKEN"], "grant_type": "refresh_token"}).encode()
    res = _http("https://oauth2.googleapis.com/token", data=data, method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded"}, opener=opener)
    return res["access_token"]


def google_rows(customer_id: str, since: str, until: str, access_token: str, opener=None) -> list[dict]:
    cid = "".join(ch for ch in customer_id if ch.isdigit())
    query = ("SELECT campaign.name, segments.date, metrics.cost_micros, metrics.clicks, metrics.impressions, "
             "metrics.conversions, metrics.conversions_value FROM campaign "
             f"WHERE segments.date BETWEEN '{since}' AND '{until}'")
    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json",
               "developer-token": os.environ["GOOGLE_ADS_DEVELOPER_TOKEN"]}
    login = "".join(ch for ch in os.environ.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID", "") if ch.isdigit())
    if login:
        headers["login-customer-id"] = login
    res = _http(f"https://googleads.googleapis.com/{GOOGLE_VERSION}/customers/{cid}/googleAds:searchStream",
                data=json.dumps({"query": query}).encode(), headers=headers, method="POST", opener=opener) or []
    rows = []
    for batch in res if isinstance(res, list) else [res]:
        for r in batch.get("results", []):
            m = r.get("metrics", {})
            rows.append({"date": r.get("segments", {}).get("date", ""), "campaign": r.get("campaign", {}).get("name", ""),
                         "cost": float(m.get("costMicros", 0) or 0) / 1e6, "clk": float(m.get("clicks", 0) or 0),
                         "imp": float(m.get("impressions", 0) or 0), "conv": float(m.get("conversions", 0) or 0),
                         "sales": float(m.get("conversionsValue", 0) or 0)})
    return rows


# ───────── 스마트스토어 (네이버 커머스 API) ─────────
COMMERCE = "https://api.commerce.naver.com/external"
CANCEL_STATUSES = {"CANCELED", "RETURNED", "CANCELED_BY_NOPAYMENT", "EXCHANGED"}


def commerce_token(client_id: str, client_secret: str, opener=None) -> str:
    import bcrypt   # 커머스 API 서명 규칙(bcrypt)
    ts = str(int(time.time() * 1000))
    sign = base64.b64encode(bcrypt.hashpw(f"{client_id}_{ts}".encode(), client_secret.encode())).decode()
    data = urllib.parse.urlencode({"client_id": client_id, "timestamp": ts, "client_secret_sign": sign,
                                   "grant_type": "client_credentials", "type": "SELF"}).encode()
    res = _http(f"{COMMERCE}/v1/oauth2/token", data=data, method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded"}, opener=opener)
    return res["access_token"]


def store_sales(since: dt.date, until: dt.date, token: str, opener=None) -> dict:
    """결제 완료 주문을 날짜별로 합칩니다. 하루 단위로 '결제됨'으로 바뀐 주문을 모아 금액을 조회."""
    h = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    ids: list[str] = []
    day = since
    while day <= until:
        frm = dt.datetime.combine(day, dt.time(0, 0), KST)
        to = frm + dt.timedelta(days=1) - dt.timedelta(milliseconds=1)
        params = {"lastChangedFrom": frm.isoformat(timespec="milliseconds"),
                  "lastChangedTo": to.isoformat(timespec="milliseconds"), "lastChangedType": "PAYED"}
        for _ in range(50):
            res = _http(f"{COMMERCE}/v1/pay-order/seller/product-orders/last-changed-statuses?"
                        + urllib.parse.urlencode(params), headers=h, opener=opener) or {}
            data = res.get("data") or {}
            ids += [x["productOrderId"] for x in data.get("lastChangeStatuses", []) if x.get("productOrderId")]
            more = data.get("more")
            if not more:
                break
            params["lastChangedFrom"] = more.get("moreFrom")
            params["moreSequence"] = more.get("moreSequence")
        day += dt.timedelta(days=1)
    daily: dict[str, dict] = {}
    for i in range(0, len(ids), 300):
        res = _http(f"{COMMERCE}/v1/pay-order/seller/product-orders/query",
                    data=json.dumps({"productOrderIds": ids[i:i + 300]}).encode(), headers=h, method="POST",
                    opener=opener) or {}
        for row in res.get("data", []):
            po, order = row.get("productOrder", {}), row.get("order", {})
            date = str(order.get("paymentDate", ""))[:10]
            if not date:
                continue
            d = daily.setdefault(date, {"date": date, "orders": 0, "sales": 0.0, "canceled": 0.0})
            amt = float(po.get("totalPaymentAmount", 0) or 0)
            d["orders"] += 1
            d["sales"] += amt
            if str(po.get("productOrderStatus", "")).upper() in CANCEL_STATUSES:
                d["canceled"] += amt
    rows = [{"date": k, "orders": v["orders"], "sales": round(v["sales"]), "canceled": round(v["canceled"])}
            for k, v in sorted(daily.items())]
    sales = sum(r["sales"] for r in rows)
    canceled = sum(r["canceled"] for r in rows)
    return {"daily": rows, "totals": {"orders": sum(r["orders"] for r in rows), "sales": sales, "canceled": canceled},
            "cancelRate": round(canceled / sales, 4) if sales else 0}


def fetch_store(client_id: str, since: dt.date, until: dt.date, diags: list[str], opener=None) -> dict | None:
    """SMARTSTORE_APPS 에 이 고객사가 있으면 스토어 실제 결제·취소를 가져옵니다."""
    try:
        apps = json.loads(os.environ.get("SMARTSTORE_APPS", "") or "{}")
    except ValueError:
        diags.append("SMARTSTORE_APPS 형식 오류")
        return None
    app = apps.get(client_id)
    if not app:
        return None
    try:
        return store_sales(since, until, commerce_token(app["clientId"], app["clientSecret"], opener), opener)
    except Exception as e:  # noqa: BLE001
        diags.append(f"스마트스토어 수집 실패: {type(e).__name__}")
        return None


# ───────── 리포트에 붙이기 ─────────
def attach(report: dict, conf: dict, s: Settings, opener=None, store: dict | None = None,
           store_fetched: bool = False) -> None:
    """설정된 매체만 report["channels"] · report["store"] 에 붙이고, 인사이트를 더합니다."""
    since, until = report["period"]["since"], report["period"]["until"]
    diags = report.setdefault("diagnostics", [])
    insights = report.setdefault("insights", [])
    channels = {}
    be = 1 / (s.margin / 100)

    def channel(label, key, fn):
        try:
            summ = summarize(fn(), s)
        except Exception as e:  # noqa: BLE001
            diags.append(f"{label} 수집 실패: {type(e).__name__}")
            return
        channels[key] = summ
        t = summ["totals"]
        if summ["mode"] == "profit" and t["cost"] > 0 and t["roas"] * (1 - s.organic / 100) < be * 0.7:
            insights.append({"type": "channel", "title": f"{label} 광고가 손해 구간",
                             "detail": f"광고비 {won(t['cost'])}, 전환매출 ROAS {pct(t['roas'])} (손익분기 {pct(be)}). "
                                       "캠페인별 판정을 확인해보세요."})

    meta_id = str(conf.get("metaAccountId", "")).strip()
    if meta_id and os.environ.get("META_ACCESS_TOKEN"):
        channel("메타", "meta", lambda: meta_rows(meta_id, since, until, os.environ["META_ACCESS_TOKEN"], opener))
    g_id = str(conf.get("googleCustomerId", "")).strip()
    if g_id and all(os.environ.get(k) for k in ("GOOGLE_ADS_DEVELOPER_TOKEN", "GOOGLE_ADS_CLIENT_ID",
                                                  "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN")):
        channel("구글", "google", lambda: google_rows(g_id, since, until, google_access_token(opener), opener))
    if channels:
        report["channels"] = channels

    st = store if store_fetched else fetch_store(report["client"]["id"], dt.date.fromisoformat(since),
                                                  dt.date.fromisoformat(until), diags, opener)
    if st:
        total_cost = report["totals"]["cost"] + sum(c["totals"]["cost"] for c in channels.values())
        st["adShare"] = round(total_cost / st["totals"]["sales"], 3) if st["totals"]["sales"] else 0
        report["store"] = st
        naver_sales = report["totals"]["sales"]
        if st["totals"]["sales"] and naver_sales > st["totals"]["sales"]:
            insights.append({"type": "store", "title": "네이버 광고 전환매출이 실제 스토어 매출보다 큼",
                             "detail": f"광고 전환매출 {won(naver_sales)} > 스토어 실제 결제 {won(st['totals']['sales'])}. "
                                       "광고 전환에 허수(중복·다른 경로 구매)가 섞여 있다는 뜻입니다."})
        if st.get("cancelRate", 0) >= 0.03:
            insights.append({"type": "store", "title": f"취소·반품 {pct(st['cancelRate'])}",
                             "detail": f"같은 기간 결제 {won(st['totals']['sales'])} 중 {won(st['totals']['canceled'])}가 "
                                       "취소·반품되었습니다. 광고 이익 계산에 이 비율을 빼서 반영했습니다."})
        insights.append({"type": "store", "title": f"광고비는 실제 매출의 {pct(st['adShare'])}",
                         "detail": f"같은 기간 스토어 실제 결제 {won(st['totals']['sales'])} "
                                   f"({st['totals']['orders']:,}건) 대비 전체 광고비 {won(total_cost)}."})
