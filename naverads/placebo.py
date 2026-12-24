"""임시: 아무 변화도 없던 날을 '자동 운영 켠 날'로 넣어 성적표 · 전환 브레이크 헛판정률을 잼 (읽기만, 비율만)."""
import datetime as dt, os, math, collections, statistics as st, time
from concurrent.futures import ThreadPoolExecutor
from accounts import dashboard_accounts, load_accounts
from naver_api import NaverAds, to_num
from run import KST, Dashboard, is_managed
T0 = time.time()
dash = Dashboard(os.environ["DASHBOARD_URL"].strip(), os.environ["DASHBOARD_TOKEN"].strip())
configs = (dash.call("GET", "/ads/api/configs") or {}).get("clients", {})
web, _ = dashboard_accounts(); acc = load_accounts(make=NaverAds, extra=web)
Y = dt.datetime.now(KST).date() - dt.timedelta(days=2)
def one(c):
    try:
        api = acc.api_for(c["id"]); cid = c["id"]; ids = [k["nccCampaignId"] for k in api.campaigns(cid)]; out = []
        for w in range(40):
            e = Y - dt.timedelta(days=7 * w)
            try: s = api.stats(cid, ids, (e - dt.timedelta(days=6)).isoformat(), e.isoformat())
            except Exception as x:
                if w < 8: return out, type(x).__name__
                break
            out.append([sum(to_num((s.get(i) or {}).get(f)) for i in ids) for f in ("salesAmt", "clkCnt", "ccnt", "convAmt")])
        return out[::-1], "됨"          # 오래된 주부터
    except Exception as x: return [], type(x).__name__
cl = [c for c in acc.clients if is_managed(configs.get(c["id"], {}))]
with ThreadPoolExecutor(8) as ex: res = list(ex.map(one, cl))
print("초", round(time.time() - T0), dict(collections.Counter(r[1] for r in res)), "주 수", sorted(len(r[0]) for r in res))
S = lambda W, i, L, f: sum(x[f] for x in W[i:i + L])
def dropped(b, a, k=1.0): return b >= 10 and a < b * .7 and (a - b) / math.sqrt(a + b) / k < -1.96
def disp(W, i, L):      # 켜기 전 과거의 같은 길이 짝들이 우연(포아송)보다 얼마나 더 흔들렸나
    z = []
    for j in range(i - 2 * L, -1, -1):
        b, a = S(W, j, L, 2), S(W, j + L, L, 2)
        if b + a >= 10: z.append((a - b) / math.sqrt(a + b))
    return max(1, math.sqrt(sum(x * x for x in z) / len(z))) if len(z) >= 4 else None
def q(xs, p): xs = sorted(xs); return xs[min(len(xs) - 1, int(len(xs) * p))]
def rules(past, d):      # past: 과거 짝들의 차이, d: 이번 차이
    a = [abs(x) for x in past]; r = math.sqrt(sum(x * x for x in past) / len(past))
    return {"90%": abs(d) > q(a, .9), "최대": abs(d) > max(a), "2배": abs(d) > 2 * r, "최대+2배": abs(d) > max(max(a), 2 * r), "2.5배": abs(d) > 2.5 * r}
for name, f, need in (("이익", lambda x: x[3] * .3 - x[0] * 1.1, 3), ("전환", lambda x: x[2], 2)):
    for L in (1, 2, 4):
        c, big, n, ac = collections.Counter(), collections.Counter(), 0, set()
        for k, (W, _) in enumerate(res):
            if sum(x[need] for x in W) <= 0 or sum(x[2] for x in W) < 40: continue
            P = [sum(f(x) for x in W[i:i + L]) for i in range(len(W) - L + 1)]
            for i in range(L, len(P)):          # i: 켠 주
                past = [P[j + L] - P[j] for j in range(max(0, i - 2 * L - 25), i - 2 * L + 1)]
                if len(past) < 8: continue
                n += 1; ac.add(k); d = P[i] - P[i - L]
                g = sum(x[3] * .3 if need == 3 else x[2] for x in W[i - L:i])
                for r, v in rules(past, d).items(): c[r] += v
                for r, v in rules(past, g * .6).items(): big[r] += v
        if n: print(f"{name} {L}주: 표본 {n} · 계정 {len(ac)} · 헛판정 " + " ".join(f"{r} {c[r]/n:.0%}" for r in ("90%", "최대", "2배", "최대+2배", "2.5배")) + " · 매출 60% 변화 찾음 " + " ".join(f"{r} {big[r]/n:.0%}" for r in ("90%", "최대", "2배", "최대+2배", "2.5배")))
b = n = 0
for W, _ in res:
    P = [x[3] * .3 - x[0] * 1.1 for x in W]
    for i in range(2, len(P)):
        pr = (P[i - 1] + P[i - 2]) / 2
        if sum(x[3] for x in W) and pr > 0: n += 1; b += P[i] < pr * .6 and pr - P[i] >= 30000
print(f"이익 브레이크 (매주 보면): {b}/{n}")
