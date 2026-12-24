import os, datetime as dt, collections
from rehearsal import load_accounts, dashboard_accounts, NaverAds, Dashboard, is_managed
d = Dashboard(os.environ["DASHBOARD_URL"].strip(), os.environ["DASHBOARD_TOKEN"].strip()).call("GET", "/ads/api/configs") or {}
web, _ = dashboard_accounts()
acc = load_accounts(make=NaverAds, extra=web)
C = collections.Counter; tot = C(); n = 0; until = dt.date.today() - dt.timedelta(days=1); since = until - dt.timedelta(days=27)
cell = collections.defaultdict(lambda: [0, 0, 0.0, 0.0, 0.0, 0]); top = {"rel": C(), "clk": C()}
num = lambda v: float(v or 0)
for c in acc.clients:
    if not is_managed(d["clients"].get(c["id"], {})): continue
    try:
        api = acc.api_for(c["id"]); ks = []; types = C()
        for ca in api.campaigns(c["id"]):
            types[ca.get("campaignTp")] += 1
            for ag in api.adgroups(c["id"], ca["nccCampaignId"])[:25]:
                ks += api.keywords(c["id"], ag["nccAdgroupId"])
        if not ks: continue
        n += 1; ks = ks[:600]
        st = api.stats(c["id"], [k["nccKeywordId"] for k in ks], since.isoformat(), until.isoformat())
        g = C(); have = 0
        for k in ks:
            r, e = k.get("adRelevanceScore"), k.get("expectedClickScore"); s = st.get(k["nccKeywordId"]) or {}
            imp, clk, cost, rk = (num(s.get(x)) for x in ("impCnt", "clkCnt", "salesAmt", "avgRnk"))
            g[(r, e)] += 1; have += r is not None or e is not None
            if imp >= 30:
                for nm, v in (("연관", r), ("클릭", e)):
                    x = cell[(nm, str(v))]; x[0] += 1; x[1] += imp; x[2] += clk; x[3] += cost; x[4] += rk * imp; x[5] += 1
        print(n, "번째", len(ks), "개 · 값 있음", have, "· 노출된 키워드", sum(1 for k in ks if num((st.get(k["nccKeywordId"]) or {}).get("impCnt")) > 0), "·", dict(g.most_common(8)), dict(types))
    except Exception as e: print("오류", type(e).__name__, str(e)[:80])
for k, x in sorted(cell.items()): print(k, "키워드", x[0], "클릭률 %.2f%%" % (100 * x[2] / x[1]), "평균순위 %.1f" % (x[4] / x[1]), "클릭단가(상대)", round(x[3] / x[2] / 100) if x[2] else None)
