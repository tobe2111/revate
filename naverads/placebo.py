"""임시: 새 키워드 한도가 왜 안 풀리는지 (읽기만 · 비율과 날짜만)."""
import datetime as dt, os, collections
from accounts import dashboard_accounts, load_accounts
from naver_api import NaverAds, to_num
from run import KST, Dashboard, is_managed
from alerts import find_alerts
dash = Dashboard(os.environ["DASHBOARD_URL"].strip(), os.environ["DASHBOARD_TOKEN"].strip())
configs = (dash.call("GET", "/ads/api/configs") or {}).get("clients", {})
web, _ = dashboard_accounts(); acc = load_accounts(make=NaverAds, extra=web); today = dt.datetime.now(KST).date()
c = next(c for c in acc.clients if configs.get(c["id"], {}).get("autopilot")); cid = c["id"]; api = acc.api_for(cid)
r = dash.call("POST", "/ads/api/gate-preview", {"customerId": cid, "report": {}}) or {}
print("한도", (r.get("expand") or {}))
D = []; ids = [k["nccCampaignId"] for k in api.campaigns(cid)]
for i in range(14, 0, -1):
    day = (today - dt.timedelta(days=i)).isoformat(); st = api.stats(cid, ids, day, day).values(); f = lambda k: sum(to_num(v.get(k)) for v in st)
    D.append({"date": day, "cost": round(f("salesAmt") * 1.1), "sales": f("convAmt"), "clk": f("clkCnt"), "conv": f("ccnt")})
m = sum(x["cost"] for x in D) / 14 or 1
print("날짜별 광고비(평균=1)", [f"{x['cost']/m:.2f}" for x in D])
biz = api.bizmoney(cid); print("충전금 며칠치", None if biz is None else round(biz / m, 1), "자동충전 설정 여부는 모름")
import re
for a in find_alerts(D, has_conversion=False, bizmoney=biz): print("신호", a["level"], a.get("type"), re.sub(r"[\d,]+원", "○원", a["title"]))
for a in dash.actions((today - dt.timedelta(days=20)).isoformat()):
    if str(a.get("customerId")) == str(cid) and a.get("applied"): print("조치", a.get("doneAt", "")[:16], a.get("action"), a.get("op"), "되돌림" if a.get("undoneAt") else "", sorted(k for k in a if k not in ("itemName", "customerId"))[:0], "perDay%", round(100 * ((a.get("before") or {}).get("perDay") or {}).get("cost", 0) / m, 1), "바꿈", (lambda b, z: round(z / b, 2) if b and z else None)(to_num(a.get("beforeValue")), to_num(a.get("afterValue"))))
