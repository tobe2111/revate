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
for L in (1, 2, 3, 4):
    n = f0 = f1 = fk = hit0 = hit1 = 0; ac = set(); Z = []
    for k, (W, _) in enumerate(res):
        for i in range(L, len(W) - L + 1):
            b, a = S(W, i - L, L, 2), S(W, i, L, 2)
            if b < 10: continue
            n += 1; ac.add(k); f0 += dropped(b, a); Z.append((a - b) / math.sqrt(a + b))
            d = disp(W, i - 0, L) if i - 2 * L >= 0 else None
            if d: fk += 1; f1 += dropped(b, a, d); hit0 += dropped(b, b * .4); hit1 += dropped(b, b * .4, d)
    if n: print(f"전환 브레이크 {L}주: 표본 {n} · 계정 {len(ac)} · 흔들림 {math.sqrt(sum(z*z for z in Z)/n):.2f}배 · 헛판정 {f0/n:.1%} · 과거 흔들림 반영 {f1/max(1,fk):.1%} ({fk}) · 60% 급감 찾음 {hit0/max(1,fk):.0%} → {hit1/max(1,fk):.0%}")
n = a1 = 0
for W, _ in res:
    for i in range(4, len(W) - 3):
        if S(W, i - 4, 4, 2) < 10: continue
        n += 1; a1 += any(dropped(S(W, i - L, L, 2), S(W, i, L, 2)) for L in (1, 2, 3, 4))
print(f"켠 뒤 4주 안에 한 번이라도 헛브레이크: {a1}/{n}")
for m in (.3,):
    for L in (1, 2, 4):
        ch = []; cov = tot = 0; ac = set()
        for k, (W, _) in enumerate(res):
            P = lambda i: S(W, i, L, 3) * m - S(W, i, L, 0) * 1.1
            for i in range(L, len(W) - L + 1):
                if not S(W, i - L, L, 3) and not S(W, i, L, 3) or not P(i - L): continue
                ac.add(k); ch.append((P(i) - P(i - L)) / abs(P(i - L)))
        if ch: q = sorted(map(abs, ch)); print(f"성적표 이익 변화 {L}주: 표본 {len(ch)} · 계정 {len(ac)} · 아무 일 없어도 |변화| 가운데 {q[len(q)//2]:.0%} · 10번 중 1번은 {q[int(len(q)*.9)]:.0%} 넘음 · 30% 넘게 달라 보임 {sum(x > .3 for x in q)/len(q):.0%}")
