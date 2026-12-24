"""임시: 아무 조치도 안 한 날을 조치한 날인 척 넣어 '자동 되돌리기' 헛판정률을 잼 (읽기만 · 이름 없이 비율만)."""
import time, datetime as dt, os, math, collections, statistics
from concurrent.futures import ThreadPoolExecutor
from accounts import dashboard_accounts, load_accounts
from naver_api import NaverAds, to_num
from run import KST, Dashboard, is_managed
dash = Dashboard(os.environ["DASHBOARD_URL"].strip(), os.environ["DASHBOARD_TOKEN"].strip())
configs = (dash.call("GET", "/ads/api/configs") or {}).get("clients", {})
web, _ = dashboard_accounts()
acc = load_accounts(make=NaverAds, extra=web)
Y = dt.datetime.now(KST).date() - dt.timedelta(days=2)
T0 = time.time(); W = 18          # 28일 창을 일주일씩 뒤로 민 개수
def one(c):
    try:
        api = acc.api_for(c["id"]); cid = c["id"]
        gids = [g["nccAdgroupId"] for k in api.campaigns(cid) for g in api.adgroups(cid, k["nccCampaignId"])]
        D = lambda n: dt.timedelta(days=n)
        st = api.stats(cid, gids, (Y - D(60)).isoformat(), Y.isoformat())
        if not any(to_num((st.get(g) or {}).get("convAmt")) > 0 for g in gids): return [], "매출 없음"
        big = sorted((g for g in gids if to_num((st.get(g) or {}).get("salesAmt")) > 0), key=lambda g: -to_num(st[g]["salesAmt"]))[:6]
        ids = []
        for g in big:
            ks = [k["nccKeywordId"] for k in api.keywords(cid, g)]
            ids += ks[:400] if ks else [a["nccAdId"] for a in api.ads(cid, g)][:400]
        if len(ids) > 60:
            s2 = api.stats(cid, ids, (Y - D(60)).isoformat(), Y.isoformat())
            ids = sorted(ids, key=lambda i: -to_num((s2.get(i) or {}).get("salesAmt")))[:60]
        win = []; print("받는 중", len(ids), round(time.time() - T0), flush=True)
        for w in range(W):
            if time.time() - T0 > 520: break
            e = Y - D(7 * w)
            try: s = api.stats(cid, ids, (e - D(27)).isoformat(), e.isoformat())
            except Exception: break
            win.append({i: tuple(to_num((s.get(i) or {}).get(f)) for f in ("salesAmt", "clkCnt", "convAmt", "ccnt")) for i in ids})
        return win, "됨"
    except Exception as e: return [], type(e).__name__
cl = [c for c in acc.clients if is_managed(configs.get(c["id"], {}))]
with ThreadPoolExecutor(17) as ex: res = list(ex.map(one, cl))
print("가장 큰 구매 1건 값 구간", sorted(round(math.log10(sum(x[2] for x in r[0][0].values()) / max(1, sum(x[3] for x in r[0][0].values())) or 1)) for r in res if r[0])); print("초", round(time.time() - T0)); print("계정", dict(collections.Counter(r[1] for r in res)), "창 개수", sorted(len(r[0]) for r in res), "매출 있는 계정", sum(1 for r in res if any(x[2] > 0 for w in r[0] for x in w.values())))
M = 0.3
def pf(x): return (x[2] * M - x[0] * 1.1) / 28
def ls(b, a):      # 매출 모르는 항목: 클릭 단가 로그비
    return math.log((a[0] / a[1]) / (b[0] / b[1])) if b[1] and a[1] and b[0] and a[0] else None
def judge(rule, b, a, B, A, i):
    if not b[2] and not a[2]:
        r = ls(b, a)
        if r is None or b[1] < 20 or r < math.log(1.3) or a[1] > b[1]: return False
        if rule == "지금": return True
        o = [v for j in B if j != i and B[j][1] >= 20 and A[j][1] >= 10 for v in [ls(B[j], A[j])] if v is not None]
        if rule == "비교군":  return len(o) >= 3 and r - statistics.median(o) >= math.log(1.3)
        return len(o) >= 5 and r - statistics.median(o) >= max(math.log(1.3), 2 * statistics.pstdev(o))
    d = pf(b) - pf(a)
    if d <= max(3000, abs(pf(b)) * .5): return False
    if rule == "지금": return True
    if rule.startswith("확실"):
        ts, tn = sum(A[j][2] + B[j][2] for j in A), sum(A[j][3] + B[j][3] for j in A)
        return bool(tn) and d > float(rule[2:]) * (ts / tn) * M / 28
    # 비교군: 같은 계정 다른 항목의 이익이 줄어든 비율만큼은 이 항목도 줄었을 것으로 봄
    sb, sa = (sum(X[j][2] for j in B if j != i) for X in (B, A)); f = sa / sb if sb else 1
    exp = (b[2] * f, )
    d2 = ((b[2] * f * M - b[0] * 1.1) - (a[2] * M - a[0] * 1.1)) / 28
    if d2 <= max(3000, abs(pf(b)) * .5): return False
    if rule == "비교군": return True
    n0, n1 = b[3] * f, a[3]      # 확실: 구매 건수 감소가 우연(포아송, 과산포 1.5배)보다 큼 또는 광고비가 그만큼 늘었음
    if (a[0] - b[0]) * 1.1 / 28 >= d2 * .7: return True
    return n0 - n1 >= 2 * 1.5 * math.sqrt(max(1, n0 + n1))
for basis in ("매출 앎", "매출 앎 · 전에 흑자", "매출 앎 · 전에 적자"):
    for rule in ("지금", "확실2", "확실3", "확실4", "확실5"):
        if not any(len(r[0]) > 8 for r in res): continue
        n = first = anyl = hit = hn = acct = 0
        for win, _ in res:
            m = 0
            for w in range(8, len(win)):          # w: 조치 전 창. 조치 뒤 창은 w-4, w-5 ... w-8 (28일~56일째에 매주 봄)
                B = win[w]
                for i, b in B.items():
                    As = [win[w - 4 - k][i] for k in range(5)]
                    unk = not b[2] and not As[0][2]
                    if b[1] < 20 or unk != (basis == "매출 모름"): continue
                    if "흑자" in basis and pf(b) <= 0 or "적자" in basis and pf(b) > 0: continue
                    n += 1; m += 1
                    L = [judge(rule, b, As[k], B, win[w - 4 - k], i) for k in range(5)]
                    first += L[0]; anyl += any(L)
                    a = As[0]; h = (a[0] * 1.6, a[1], 0, 0) if unk else (a[0] * 1.2, a[1], a[2] * .3, a[3] * .3)
                    if unk or pf(b) - pf((b[0] * 1.2, b[1], b[2] * .3, 0)) > 3000: hn += 1; hit += judge(rule, b, h, B, win[w - 4], i)
            acct += m > 0
        if n: print(f"{basis} | {rule}: 표본 {n} · 계정 {acct} · 28일째 헛되돌림 {first/n:.1%} · 60일 안에 한 번이라도 {anyl/n:.1%} · 진짜 나빠졌을 때 찾음 {hit/max(1,hn):.0%} ({hn})")
