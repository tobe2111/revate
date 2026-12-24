import os, json
from run import Dashboard, is_managed
d = Dashboard(os.environ["DASHBOARD_URL"].strip(), os.environ["DASHBOARD_TOKEN"].strip()).call("GET", "/ads/api/configs") or {}
c = d.get("clients", {})
print("학습 상태", json.dumps(d.get("learning"), ensure_ascii=False))
print("업체", sum(map(is_managed, c.values())), "자동운영", sum(bool(x.get("autopilot")) for x in c.values()), "기준값 조정된 업체", sum(bool(x.get("tuning")) for x in c.values()))
