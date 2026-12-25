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
acts = [a for a in dash.actions("2026-12-20") if str(a.get("customerId")) == str(cid) and a.get("applied") and a.get("action") == "add_keyword"]
want = {}
for a in acts:
    g, _, t = str(a["itemId"]).removeprefix("pos:").partition("|"); want.setdefault(g, set()).add(t.replace(" ", "").lower())
camps = [k["nccCampaignId"] for k in api.campaigns(cid)]
def tot(ids, a, b):
    st = api.stats(cid, ids, a, b).values(); return [sum(to_num(v.get(k)) for v in st) for k in ("impCnt", "clkCnt", "salesAmt", "ccnt", "convAmt")]
yd = (today - dt.timedelta(days=1)).isoformat(); A = tot(camps, "2026-12-23", yd); B = tot(camps, "2026-12-01", "2026-12-22")
print("계정 23일부터 / 1~22일: 하루 클릭", round(A[1] / 3, 1), round(B[1] / 22, 1), "단가비", round((A[2] / A[1]) / (B[2] / B[1]), 2), "클릭률", round(A[1] / A[0] * 100, 2), round(B[1] / B[0] * 100, 2), "전환", A[3], B[3])
n = 0
for g, ts in want.items():
    ks = api.keywords(cid, g); st = api.stats(cid, [k["nccKeywordId"] for k in ks], "2026-12-23", yd); old = api.stats(cid, [k["nccKeywordId"] for k in ks], "2026-12-01", "2026-12-22")
    for k in ks:
        if k.get("keyword", "").replace(" ", "").lower() in ts:
            n += 1; v = st.get(k["nccKeywordId"]) or {}; f = lambda x: to_num(v.get(x))
            print("시험", n, "노출", f("impCnt"), "클릭", f("clkCnt"), "광고비몫%", round(100 * f("salesAmt") / A[2], 1), "단가비", round(f("salesAmt") / max(1, f("clkCnt")) / (B[2] / B[1]), 2), "전환", f("ccnt"), "순위", v.get("avgRnk"), "그룹입찰", k.get("useGroupBidAmt"))
            print("   날마다 클릭", [to_num((api.stats(cid, [k["nccKeywordId"]], d, d).get(k["nccKeywordId"]) or {}).get("clkCnt")) for d in ("2026-12-23", "2026-12-24", "2026-12-25")])
    x = [k["nccKeywordId"] for k in ks if k.get("keyword", "").replace(" ", "").lower() not in ts]
    print("같은 그룹 다른 키워드 하루 클릭: 전", round(sum(to_num((old.get(i) or {}).get("clkCnt")) for i in x) / 22, 1), "뒤", round(sum(to_num((st.get(i) or {}).get("clkCnt")) for i in x) / 3, 1))
