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
from concurrent.futures import ThreadPoolExecutor
F = ("impCnt", "clkCnt", "salesAmt", "ccnt")
def row(v): return [to_num((v or {}).get(k)) for k in F]
def day(i): return (today - dt.timedelta(days=i)).isoformat()
groups = [g["nccAdgroupId"] for k in camps for g in api.adgroups(cid, k)]
st = {}
def rd(a):
    try: return a, api.stats(cid, groups, day(a), day(a))
    except Exception as e: return a, {}
with ThreadPoolExecutor(4) as ex:
    for a, r in ex.map(rd, range(1, 29)): st[a] = r
top = sorted(groups, key=lambda g: -sum(row(st[a].get(g))[0] for a in st))[:6]
wd = "월화수목금토일"
for a in range(28, 0, -1):
    T = [sum(row(st[a].get(g))[k] for g in groups) for k in range(4)]
    d = today - dt.timedelta(days=a)
    print(d.isoformat()[5:], wd[d.weekday()], "노출", int(T[0]), "클릭", int(T[1]), f"{T[1] / max(1, T[0]):.2%}", "전환", T[3], "| 그룹별 노출/클릭", " ".join(f"{int(row(st[a].get(g))[0])}/{int(row(st[a].get(g))[1])}" for g in top))
new = {}
for a in dash.actions("2026-12-20"):
    if str(a.get("customerId")) == str(cid) and a.get("applied") and a["action"] in ("add_ad", "add_ext"): new.setdefault(a["action"], []).append((str(a["itemId"]), a["doneAt"][:10]))
for n, g in enumerate(top, 1):
    ads = api.ads(cid, g); A = api.stats(cid, [x["nccAdId"] for x in ads], day(3), day(1)); O = api.stats(cid, [x["nccAdId"] for x in ads], day(24), day(4))
    mark = "홍보문구" if any(g in i for i, _ in new.get("add_ext", [])) else ""
    print("그룹", n, mark, [("새" if str(x.get("regTm", ""))[:10] >= "2026-12-22" else "옛", "꺼짐" if x.get("userLock") else "켜짐", x.get("type"), "최근3일", row(A.get(x["nccAdId"]))[:2], "그전21일", row(O.get(x["nccAdId"]))[:2]) for x in ads])
