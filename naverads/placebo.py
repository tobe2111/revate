import os, sys, datetime as dt, collections, urllib.error
from rehearsal import load_accounts, dashboard_accounts, NaverAds, Dashboard, is_managed
import demand
d = Dashboard(os.environ["DASHBOARD_URL"].strip(), os.environ["DASHBOARD_TOKEN"].strip()).call("GET", "/ads/api/configs") or {}
web, _ = dashboard_accounts()
acc = load_accounts(make=NaverAds, extra=web)
print("데이터랩 열쇠", bool(os.environ.get("NAVER_DATALAB_ID")))
try:
    s = demand.fetch_weekly(["우산"], dt.date.today()); print("데이터랩", len(s), "주")
    f = demand.forecast(s, dt.date.today()); print("예측 됨", bool(f))
except urllib.error.HTTPError as e: print("데이터랩 거절", e.code, e.read()[:200])
except Exception as e: print("데이터랩 오류", type(e).__name__)
tot = collections.Counter(); keys = collections.Counter(); n = 0
for c in acc.clients:
    if not is_managed(d["clients"].get(c["id"], {})) or n >= 9: continue
    try:
        api = acc.api_for(c["id"]); g = collections.Counter(); m = 0
        for ca in api.campaigns(c["id"])[:4]:
            for ag in api.adgroups(c["id"], ca["nccCampaignId"])[:4]:
                for k in api.keywords(c["id"], ag["nccAdgroupId"])[:60]:
                    q = k.get("nccQi"); m += 1
                    keys[type(q).__name__ + ":" + (",".join(f"{a}={type(b).__name__}" for a, b in sorted(q.items())) if isinstance(q, dict) else "")] += 1
                    g[str((q or {}).get("qiGrade")) if isinstance(q, dict) else "없음"] += 1
                    if m == 1: keys["칸:" + ",".join(sorted(k))] += 1
        if m: n += 1; tot += g; print(n, "번째 키워드", m, dict(sorted(g.items())))
    except Exception as e: print("오류", type(e).__name__)
print("모양", dict(keys)); print("합계", dict(tot))
