"""수요 예측, 네이버 데이터랩 검색 트렌드로 '다음 4주 검색 수요가 오를지 내릴지'를 작년 같은 때의 흐름으로 가늠.

광고비를 많이 쓰는 키워드 5개를 한 묶음으로, 지난 2년 주간 검색 비율을 받아
- 최근 흐름: 최근 4주 평균 ÷ 그 앞 8주 평균
- 다음 4주 예상: 작년 같은 주의 '다음 4주 ÷ 지난 4주' 변화
을 계산. ±20% 넘게 움직일 때만 알려 줌 (예산을 미리 늘리거나 줄일 때). 광고를 직접 바꾸지는 않음.
키: 운영사 콘솔 열쇠 칸의 '네이버 API HUB' Client ID/Secret (네이버 클라우드, 새 방식).
    없으면 예전 개발자센터의 네이버 검색 키로 물어봄 (데이터랩 권한이 켜진 앱만 됨, 2027-06-30 에 끝난다고 알려짐).
두 방식은 주소와 머리글 이름만 다르고 보내는 내용과 답의 모양은 같음.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import urllib.request

URL = "https://openapi.naver.com/v1/datalab/search"                                  # 예전 방식 (개발자센터)
HUB_URL = "https://naverapihub.apigw.ntruss.com/search-trend/v1/search"               # 새 방식 (네이버 클라우드 NAVER API HUB)
MOVE = 0.2


def fetch_weekly(keywords: list[str], today: dt.date, opener=None) -> list[tuple[str, float]]:
    cid, sec = os.environ.get("NAVER_DATALAB_ID", ""), os.environ.get("NAVER_DATALAB_SECRET", "")
    if not (cid and sec and keywords):
        return []
    body = {"startDate": (today - dt.timedelta(days=730)).isoformat(), "endDate": (today - dt.timedelta(days=1)).isoformat(),
            "timeUnit": "week", "keywordGroups": [{"groupName": "광고 키워드", "keywords": keywords[:5]}]}
    hub = os.environ.get("NAVER_DATALAB_HUB") == "1"
    auth = {"X-NCP-APIGW-API-KEY-ID": cid, "X-NCP-APIGW-API-KEY": sec} if hub else {"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": sec}
    req = urllib.request.Request(HUB_URL if hub else URL, data=json.dumps(body).encode(), method="POST",
                                 headers={**auth, "Content-Type": "application/json"})
    with (opener or urllib.request.urlopen)(req, timeout=20) as r:
        res = json.loads(r.read().decode())
    rows = ((res.get("results") or [{}])[0].get("data") or [])
    return [(str(x["period"]), float(x["ratio"])) for x in rows if "period" in x and "ratio" in x]


def forecast(series: list[tuple[str, float]], today: dt.date) -> dict | None:
    if len(series) < 70:
        return None
    vals = [v for _, v in series]
    mean = lambda xs: sum(xs) / len(xs) if xs else 0
    recent, before = mean(vals[-4:]), mean(vals[-12:-4])
    momentum = recent / before - 1 if before else 0
    # 작년 같은 주: 52주 전 자리
    i = len(vals) - 52
    last_prev, last_next = mean(vals[i - 4:i]), mean(vals[i:i + 4])
    seasonal = last_next / last_prev - 1 if last_prev else 0
    out = {"momentum": round(momentum, 3), "next4": round(seasonal, 3), "recent": [round(v, 1) for v in vals[-12:]]}
    if seasonal >= MOVE:
        out["advice"] = f"작년 이맘때는 다음 4주 검색이 {seasonal:.0%} 늘었습니다, 하루 예산이 일찍 바닥나지 않게 미리 여유를 두세요."
    elif seasonal <= -MOVE:
        out["advice"] = f"작년 이맘때는 다음 4주 검색이 {abs(seasonal):.0%} 줄었습니다, 비수기에는 효율 낮은 키워드부터 입찰을 낮추세요."
    elif momentum >= MOVE:
        out["advice"] = f"최근 4주 검색이 앞 8주보다 {momentum:.0%} 늘었습니다, 수요가 오르는 중입니다."
    elif momentum <= -MOVE:
        out["advice"] = f"최근 4주 검색이 앞 8주보다 {abs(momentum):.0%} 줄었습니다, 수요가 내리는 중입니다."
    return out


def demand_for(report: dict, today: dt.date, opener=None) -> dict | None:
    kws = [i["name"] for i in sorted((i for i in report.get("items") or [] if i.get("level") == "keyword" and i.get("cost")),
                                       key=lambda i: -i["cost"])][:5]
    series = fetch_weekly(kws, today, opener)
    f = forecast(series, today) if series else None
    if f:
        f["keywords"] = kws
    return f


def check_line(today: dt.date, opener=None) -> str:
    """열쇠가 실제로 통하는지 흔한 낱말로 한 번 물어봄, 고객 자료는 쓰지 않음 (리허설용, 기록에는 받은 주 수와 오류 번호만)."""
    if not os.environ.get("NAVER_DATALAB_ID"):
        return "검색 수요 열쇠: 없음"
    way = "새 방식" if os.environ.get("NAVER_DATALAB_HUB") == "1" else "예전 방식"
    try:
        n = len(fetch_weekly(["우산", "텀블러"], today, opener))
    except Exception as e:  # noqa: BLE001
        return f"검색 수요 열쇠({way}): 안 통함 ({type(e).__name__} {getattr(e, 'code', '')})".replace(" )", ")")
    return f"검색 수요 열쇠({way}): {'통함' if n >= 70 else '자료가 모자람'}, {n}주치 받음"
