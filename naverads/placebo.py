import os, datetime as dt
from concurrent.futures import ThreadPoolExecutor
from rehearsal import load_accounts, dashboard_accounts, NaverAds, Dashboard, is_managed
from calendar_kr import _amount, MIN_CLICKS, JUMP
from naver_api import to_num
D = Dashboard(os.environ["DASHBOARD_URL"].strip(), os.environ["DASHBOARD_TOKEN"].strip()).call("GET", "/ads/api/configs") or {}
web, _ = dashboard_accounts(); acc = load_accounts(make=NaverAds, extra=web)
today = dt.date(2026, 12, 25)
def why(api, cid, camps, t):
    ly = t - dt.timedelta(days=364); sp = lambda a, b: api.stats(cid, camps, a.isoformat(), b.isoformat())
    b = sp(ly - dt.timedelta(days=28), ly - dt.timedelta(days=1)); base, m = _amount(b); clk = sum(to_num(v.get("clkCnt")) for v in b.values())
    n, _ = _amount(sp(ly, ly + dt.timedelta(days=13)), m)
    band = "0" if clk == 0 else "<30" if clk < 30 else "<100" if clk < 100 else "100+"
    if base <= 0: return f"작년0(줄{len(b)})"
    if m == "클릭" and base < MIN_CLICKS: return f"클릭적음[{band}]"
    r = n / 14 / (base / 28) - 1
    return ("급증버림" if r > JUMP else "됨") + f"[{m} {band}]"
def one(c):
    try:
        api = acc.api_for(c["id"]); cs = [x["nccCampaignId"] for x in api.campaigns(c["id"])]
        if not cs: return "캠페인없음"
        return " | ".join(why(api, c["id"], cs, today - dt.timedelta(days=k)) for k in range(4))
    except Exception as e: return "오류 " + type(e).__name__ + str(getattr(e, "status", ""))
cl = [c for c in acc.clients if is_managed(D["clients"].get(c["id"], {}))]
print("오늘 | 어제 | 그제 | 3일 전")
for i, x in enumerate(map(one, cl), 1): print(i, x)
