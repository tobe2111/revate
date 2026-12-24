"""임시: 지난 28주 실제 기록으로 효율 '감액' 판정이 다음 4주에도 맞았는지 클릭 수 구간별로 채점 (읽기만, 비율만)."""
import collections, dataclasses, datetime as dt, math, os, time
from concurrent.futures import ThreadPoolExecutor
import analyze as an
from analyze import Item, Settings
from accounts import dashboard_accounts, load_accounts
from naver_api import NaverAds, to_num
from optimize import _sum_rows
from run import KST, Dashboard, is_managed
T0 = time.time()
dash = Dashboard(os.environ["DASHBOARD_URL"].strip(), os.environ["DASHBOARD_TOKEN"].strip())
configs = (dash.call("GET", "/ads/api/configs") or {}).get("clients", {})
web, _ = dashboard_accounts(); acc = load_accounts(make=NaverAds, extra=web)
Y = dt.datetime.now(KST).date() - dt.timedelta(days=3)
P = [((Y - dt.timedelta(days=14 * k + 13)).isoformat(), (Y - dt.timedelta(days=14 * k)).isoformat()) for k in range(13, -1, -1)]
def one(c):
    try:
        api = acc.api_for(c["id"]); cid = c["id"]; meta = {}
        camp = [k for k in api.campaigns(cid) if k.get("campaignTp") in ("WEB_SITE", None)]
        grp = [g for k in camp for g in api.adgroups(cid, k["nccCampaignId"])]
        for g in sorted(grp, key=lambda g: str(g.get("userLock")))[:120]:
            for w in api.keywords(cid, g["nccAdgroupId"]): meta[w["nccKeywordId"]] = g["nccAdgroupId"]
            if time.time() - T0 > 200: break
        ids = list(meta); live = set()
        for k in range(3):
            e = Y - dt.timedelta(days=60 * k)
            st = api.stats(cid, ids, (e - dt.timedelta(days=59)).isoformat(), e.isoformat())
            live |= {i for i, v in st.items() if to_num((v or {}).get("clkCnt")) >= 3}
            if time.time() - T0 > 300: break
        live = sorted(live); out = []
        for a, b in P:
            if time.time() - T0 > 400: return meta, out, "시간"
            out.append(api.stats(cid, live, a, b))
        return meta, out, "됨"
    except Exception as x: return {}, [], type(x).__name__ + str(x)[:0]
cl = [c for c in acc.clients if is_managed(configs.get(c["id"], {}))]
with ThreadPoolExecutor(8) as ex: res = list(ex.map(one, cl))
print("초", round(time.time() - T0), dict(collections.Counter(r[2] for r in res)))
BAND = lambda c: "3~4" if c < 5 else "5~9" if c < 10 else "10~14" if c < 15 else "15~19" if c < 20 else "20~29" if c < 30 else "30+"
an.EFF_DOWN_MIN_CLICKS, an.EFF_GROUP_POOL = 3, 0
T = collections.defaultdict(lambda: [0, 0, 0, 0.0, 0.0, set()]); spend = collections.Counter()
for k, (meta, st, _) in enumerate(res):
    for j in range(0, len(st) - 3):
        def mk(a, b):
            xs = []
            for i in set(st[a]) | set(st[b]):
                r = _sum_rows(st[a].get(i), st[b].get(i)); it = Item(id=i, name="", level="keyword", campaign="", adgroup=""); it.adgroup_id = meta.get(i, "")
                it.imp, it.clk, it.cost, it.rank = r["impCnt"], r["clkCnt"], r["salesAmt"], r["avgRnk"]; xs.append(it)
            return xs
        xs = mk(j, j + 1); ys = {x.id: x for x in mk(j + 2, j + 3)}
        if not xs: continue
        an.judge_efficiency(xs, Settings())
        def ref(L):      # 같은 그룹(판단 때와 같이 계정 평균도 함께) 평균
            g = collections.defaultdict(lambda: [0, 0, 0]); a = [0, 0, 0]
            for x in L:
                for t in (g[x.adgroup_id], a): t[0] += x.cost; t[1] += x.clk; t[2] += x.imp
            return g, a
        g, a = ref(ys.values())
        for x in xs:
            if x.clk < 3: continue
            b = BAND(x.clk); spend[b] += x.cost; y = ys.get(x.id)
            if not y or y.clk < 3: continue
            kind = "감액" if x.verdict == "감액" and "위 유지" not in x.note else "그외"
            t = T[(b, kind)]; r = a[0] - y.cost, a[1] - y.clk, a[2] - y.imp
            if not r[1] or not r[2]: continue
            dear = y.cost / y.clk > 1.2 * r[0] / r[1]; low = y.clk / y.imp < r[1] / r[2]
            t[0] += 1; t[1] += dear; t[2] += dear and low; t[5].add(k)
tot = sum(spend.values()) or 1
for b in ("3~4", "5~9", "10~14", "15~19", "20~29", "30+"):
    s = f"클릭 {b} (광고비 {spend[b]/tot:.0%}): "
    for kd in ("감액", "그외"):
        n, d, dl, _, _, ac = T[(b, kd)]
        s += f"{kd} {n}건 계정 {len(ac)} 다음 4주도 비쌈 {d/max(1,n):.0%} · 비싸고 덜 눌림 {dl/max(1,n):.0%} | "
    print(s)
