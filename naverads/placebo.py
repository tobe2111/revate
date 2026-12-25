"""임시: 이상 신호 옛 기준 · 새 기준을 지난 10주에 날마다 돌려 봄 (읽기만 · 비율과 개수만)."""
import collections, datetime as dt, os
from concurrent.futures import ThreadPoolExecutor
import alerts, alerts_old
from accounts import dashboard_accounts, load_accounts
from naver_api import NaverAds, to_num
from run import KST, Dashboard, is_managed
dash = Dashboard(os.environ["DASHBOARD_URL"].strip(), os.environ["DASHBOARD_TOKEN"].strip())
configs = (dash.call("GET", "/ads/api/configs") or {}).get("clients", {})
web, _ = dashboard_accounts(); acc = load_accounts(make=NaverAds, extra=web)
today = dt.datetime.now(KST).date(); H = 70
def one(c):
    try:
        api = acc.api_for(c["id"]); cid = c["id"]; ids = [k["nccCampaignId"] for k in api.campaigns(cid)]
        if not ids: return None
        out = []
        for i in range(H, 0, -1):
            day = (today - dt.timedelta(days=i)).isoformat(); st = api.stats(cid, ids, day, day).values()
            f = lambda k: sum(to_num(v.get(k)) for v in st)
            out.append({"date": day, "cost": round(f("salesAmt") * 1.1), "sales": f("convAmt"), "clk": f("clkCnt"), "conv": f("ccnt"), "imp": f("impCnt")})
        return out, bool(configs.get(cid, {}).get("autopilot"))
    except Exception as e: return type(e).__name__
cl = [c for c in acc.clients if is_managed(configs.get(c["id"], {}))]
with ThreadPoolExecutor(6) as ex: res = list(ex.map(one, cl))
print("못 읽음", collections.Counter(x for x in res if isinstance(x, str)))
def kind(t): return "급증" if "배" in t else "멈춤" if "멈춰" in t else "어제 0" if "한 번도" in t else "전환 0" if "전환" in t else "기타"
INJ = {}
def V(w, how):
    y = w[-1]["cost"]; run = [x["cost"] for x in w[-8:-1] if x["cost"]]
    if not run or y < 10000: return False
    m = sum(run) / len(run); pk = max(x["cost"] for x in w[:-1]); p14 = max(x["cost"] for x in w[-15:-1])
    return {"나간날": y >= 2 * m, "+4주1.2": y >= 2 * m and y >= 1.2 * pk, "+2주1.2": y >= 2 * m and y >= 1.2 * p14, "+4주1.0": y >= 2 * m and y > pk, "+4주1.2또는3배": y >= 2 * m and (y >= 1.2 * pk or y >= 3 * m), "옛": y >= 2 * sum(x["cost"] for x in w[-8:-1]) / 7}[how]
VS = ["옛", "나간날", "+4주1.2", "+2주1.2", "+4주1.0", "+4주1.2또는3배"]; T = {}
def tally():
    for n, r in enumerate(res, 1):
        if not isinstance(r, tuple): continue
        for e in range(29, H + 1):
            w = r[0][e - 28:e]
            for h in VS: T[(h, "헛")] = T.get((h, "헛"), 0) + V(w, h)
            if not w[-1]["clk"] or sum(1 for x in w[-8:-1] if x["clk"]) < 5: continue
            for k in (2.5, 4):
                v = [*w[:-1], {**w[-1], "cost": w[-1]["cost"] * k}]
                for h in VS: T[(h, k)] = T.get((h, k), 0) + V(v, h); T[(n, h, k)] = T.get((n, h, k), 0) + V(v, h)
    for h in VS: print("변형", h, "헛", T[(h, "헛")], "2.5배", T[(h, 2.5)], "4배", T[(h, 4)], "6번째 4배", T.get((6, h, 4)))
tot = {"옛": collections.Counter(), "새": collections.Counter()}
for n, r in enumerate(res, 1):
    if not isinstance(r, tuple): continue
    D, auto = r; hit = {"옛": collections.Counter(), "새": collections.Counter()}; back = collections.Counter(); note = []
    for e in range(29, H + 1):
        w = [dict(x) for x in D[e - 28:e]]
        for x in w[-2:]: x["partial"] = True
        hc = sum(x["conv"] for x in w) > 0
        for name, m in (("옛", alerts_old), ("새", alerts)):
            for a in m.find_alerts(w, has_conversion=hc, period_cost=sum(x["cost"] for x in w), period_clk=sum(x["clk"] for x in w)):
                k = kind(a["title"]); hit[name][k] += 1; tot[name][k] += 1
                if k == "어제 0" and e < H and D[e]["clk"] > 0: back[name] += 1
                if k == "급증" and name == "옛":
                    p = w[-8:-1]; mc = sum(x["clk"] for x in p) / 7; y = w[-1]
                    cpc = (y["cost"] / max(1, y["clk"])) / (sum(x["cost"] for x in p) / max(1, sum(x["clk"] for x in p)))
                    note.append(f"{y['cost'] / (sum(x['cost'] for x in p) / 7):.1f}배(클릭 {mc:.0f}→{y['clk']:.0f}, 단가 {cpc:.1f}배, 28일 최고의 {y['cost'] / max(1, max(x['cost'] for x in w[:-1])):.1f}배, 다음날 {(D[e]['cost'] / max(1, y['cost']) if e < H else 0):.1f}배)")
    inj = {}
    for e in range(29, H + 1):
        w = D[e - 28:e]
        if not w[-1]["clk"] or sum(1 for x in w[-8:-1] if x["clk"]) < 5: continue
        for k in (2.5, 4):
            v = [*w[:-1], {**w[-1], "cost": w[-1]["cost"] * k}]
            for name, m in (("옛", alerts_old), ("새", alerts)):
                h = any(kind(a["title"]) == "급증" for a in m.find_alerts(v, has_conversion=False)); g = inj.setdefault((k, name), [0, 0]); g[0] += h; g[1] += 1; q = INJ.setdefault((k, name), [0, 0]); q[0] += h; q[1] += 1
    zero = sum(1 for x in D[28:] if not x["clk"])
    print(f"{n}번째{' 자동' if auto else ''}: 하루 클릭 {sum(x['clk'] for x in D[28:]) / 42:.1f} · 0클릭 날 {zero}/42 · 옛 {dict(hit['옛'])} → 새 {dict(hit['새'])} · 다음날 저절로 돌아옴 {dict(back)}" + " · 가짜 급증 잡음 " + ", ".join(f"{k[0]}배 {k[1]} {a}/{b}" for k, (a, b) in inj.items()))
print("합계 옛", dict(tot["옛"]), "→ 새", dict(tot["새"]))
print("가짜 급증 합계", {f"{k[0]}배 {k[1]}": f"{a}/{b}" for k, (a, b) in INJ.items()})
tally()
