"""임시: 전환 끊김 경고를 지난 10주에 날마다 재생 (읽기만 · 개수만)."""
import datetime as dt, os
from concurrent.futures import ThreadPoolExecutor
from alerts import dry_spell, find_alerts
from accounts import dashboard_accounts, load_accounts
from naver_api import NaverAds, to_num
from run import KST, Dashboard, is_managed
dash = Dashboard(os.environ["DASHBOARD_URL"].strip(), os.environ["DASHBOARD_TOKEN"].strip())
configs = (dash.call("GET", "/ads/api/configs") or {}).get("clients", {})
web, _ = dashboard_accounts(); acc = load_accounts(make=NaverAds, extra=web); today = dt.datetime.now(KST).date(); H = 70
def one(c):
    try:
        api = acc.api_for(c["id"]); cid = c["id"]; ids = [k["nccCampaignId"] for k in api.campaigns(cid)]; out = []
        for i in range(H, 0, -1) if ids else []:
            day = (today - dt.timedelta(days=i)).isoformat(); st = api.stats(cid, ids, day, day).values(); f = lambda k: sum(to_num(v.get(k)) for v in st)
            out.append({"date": day, "cost": f("salesAmt"), "sales": f("convAmt"), "clk": f("clkCnt"), "conv": f("ccnt")})
        return out, bool(configs.get(cid, {}).get("autopilot"))
    except Exception as e: return [], type(e).__name__
cl = [c for c in acc.clients if is_managed(configs.get(c["id"], {}))]
with ThreadPoolExecutor(6) as ex: res = list(ex.map(one, cl))
for n, (D, auto) in enumerate(res, 1):
    if not D or not any(x["conv"] or x["sales"] for x in D): continue
    fire = []; w = []
    for e in range(29, H + 1):
        w = [dict(x) for x in D[e - 28:e]]
        for x in w[-2:]: x["partial"] = True
        if any("전환" in a["title"] for a in find_alerts(w, has_conversion=True)): fire.append(D[e - 1]["date"][5:])
    print(n, "자동" if auto is True else "", "전환 난 날", sum(1 for x in D if x["conv"]), "/70 · 경고 뜬 날", fire, "· 지금", [round(x, 1) for x in dry_spell(w[:-2])], "포함하면", [round(x, 1) for x in dry_spell(w)])
