"""수요 예측, 네이버 데이터랩 검색 트렌드로 '다음 4주 검색 수요가 오를지 내릴지'를 지난 2년 같은 때의 흐름으로 가늠.

광고비를 많이 쓰는 키워드 10개를 하나씩 따로 (업체명 키워드 빼고) 3년 가까운 주간 검색 비율을 받아
- 다음 4주 예상: 1년 전과 2년 전 같은 주의 '다음 4주 ÷ 지난 4주' 변화. 두 해가 같은 쪽일 때만, 그중 작은 쪽을 씀
- 최근 흐름: 최근 4주 평균 ÷ 그 앞 8주 평균
을 계산. 계정 전체 값은 키워드별 값을 광고비로 무게를 둬 평균.
튀는 숫자 거르기 (이 값으로 홈페이지 자동 운영이 광고비 늘리는 한도를 넓히므로):
- 검색이 적어 주마다 크게 흔들리는 키워드 · 자료가 빈 키워드 · 2.5배 넘게 뛴 키워드는 '못 믿음'으로 빼고
- 믿을 만한 키워드의 광고비가 절반이 안 되면 계정 전체 값을 내지 않음 (next4 없음 = 한도 그대로)
±20% 넘게 움직일 때만 알려 줌. 광고를 직접 바꾸지는 않음.
키: 운영사 콘솔 열쇠 칸의 '네이버 API HUB' Client ID/Secret (네이버 클라우드, 새 방식).
    없으면 예전 개발자센터의 네이버 검색 키로 물어봄 (데이터랩 권한이 켜진 앱만 됨, 2027-06-30 에 끝난다고 알려짐).
두 방식은 주소와 머리글 이름만 다르고 보내는 내용과 답의 모양은 같음. 고객 한 곳에 하루 1~2번 물어봄 (무료 한도 월 5만 번).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import statistics
import urllib.request

URL = "https://openapi.naver.com/v1/datalab/search"                                  # 예전 방식 (개발자센터)
HUB_URL = "https://naverapihub.apigw.ntruss.com/search-trend/v1/search"               # 새 방식 (네이버 클라우드 NAVER API HUB)
MOVE = 0.2            # 이만큼 넘게 움직일 때만 말함
JUMP = 1.5            # 2.5배 넘게 뛴 것은 계절보다 유행 · 사건 탓 (시장 달력 calendar_kr 과 같은 기준)
SHAKY = 0.1           # 주마다의 흔들림만으로 4주 변화가 이만큼 어긋날 수 있으면 못 믿음 (±20% 신호의 절반)
COVER = 0.5           # 믿을 만한 키워드가 본 광고비의 절반은 돼야 계정 전체 값을 냄
TOP, PER_CALL = 10, 5  # 데이터랩은 한 번에 5묶음까지
WEEKS = 112           # 2년 전 같은 때의 앞 4주까지


def fetch_series(keywords: list[str], today: dt.date, opener=None) -> dict[str, list[float]]:
    """키워드마다 끝난 주(월~일)만 WEEKS 개, 오래된 것부터. 답에 없는 주는 검색이 거의 없던 주라 0."""
    cid, sec = os.environ.get("NAVER_DATALAB_ID", ""), os.environ.get("NAVER_DATALAB_SECRET", "")
    if not (cid and sec and keywords):
        return {}
    last = today - dt.timedelta(days=today.weekday() + 1)              # 지난 일요일, 안 끝난 주는 줄어든 것처럼 보여서 뺌
    first = last - dt.timedelta(days=7 * WEEKS - 1)
    hub = os.environ.get("NAVER_DATALAB_HUB") == "1"
    auth = {"X-NCP-APIGW-API-KEY-ID": cid, "X-NCP-APIGW-API-KEY": sec} if hub else {"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": sec}
    out: dict[str, list[float]] = {}
    for i in range(0, len(keywords), PER_CALL):
        part = keywords[i:i + PER_CALL]
        body = {"startDate": first.isoformat(), "endDate": last.isoformat(), "timeUnit": "week",
                "keywordGroups": [{"groupName": f"k{n}", "keywords": [k]} for n, k in enumerate(part)]}
        req = urllib.request.Request(HUB_URL if hub else URL, data=json.dumps(body).encode(), method="POST",
                                     headers={**auth, "Content-Type": "application/json"})
        with (opener or urllib.request.urlopen)(req, timeout=20) as r:
            res = json.loads(r.read().decode())
        by_name = {str(x.get("title")): x.get("data") or [] for x in res.get("results") or [] if isinstance(x, dict)}
        for n, k in enumerate(part):
            vals = [0.0] * WEEKS
            for x in by_name.get(f"k{n}", []):
                w = (dt.date.fromisoformat(str(x["period"])[:10]) - first).days // 7
                if 0 <= w < WEEKS:
                    vals[w] = float(x["ratio"])
            out[k] = vals
    return out


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _year_change(vals: list[float], back: int) -> float | None:
    """back 주 전 같은 때의 '다음 4주 ÷ 지난 4주' - 1. 빈 주가 둘 이상이면 모름."""
    e = len(vals) - back                                                # 그해의 '지난주' 바로 다음 자리
    prev, nxt = vals[e - 4:e], vals[e:e + 4]
    if sum(1 for v in prev + nxt if v <= 0) > 1 or _mean(prev) <= 0:
        return None
    return _mean(nxt) / _mean(prev) - 1


def _shake(vals: list[float]) -> float:
    """주마다의 흔들림 탓에 4주 ÷ 4주 변화가 어긋날 수 있는 폭. 앞뒤 주의 가운데에서 벗어난 정도로 재서 계절의 오르내림은 안 섞임."""
    off = [abs(vals[i] - (vals[i - 1] + vals[i + 1]) / 2) / m for i in range(1, len(vals) - 1) if (m := _mean(vals[i - 1:i + 2])) > 0]
    return statistics.median(off) * 1.4826 / 1.5 ** 0.5 * 0.5 ** 0.5 if off else 1.0


def judge(vals: list[float]) -> dict:
    """키워드 하나. {next4, momentum} 또는 {held: 못 믿는 까닭}."""
    a, b = _year_change(vals, 52), _year_change(vals, 104)
    recent, before = _mean(vals[-4:]), _mean(vals[-12:-4])
    if a is None or b is None or before <= 0 or recent <= 0:
        return {"held": "자료 부족"}
    if _shake(vals) > SHAKY:
        return {"held": "검색이 적어 흔들림"}
    momentum = recent / before - 1
    if max(a, b, momentum) > JUMP:
        return {"held": "갑자기 뜀"}
    same = a * b > 0                                                    # 해마다 다르면 계절이 아님 = 변화 없음으로 봄
    return {"next4": round(min(a, b, key=abs), 3) if same else 0.0, "momentum": round(momentum, 3)}


def _names(rows: list[dict]) -> str:
    return ", ".join(f"'{r['name']}' {r['next4']:+.0%}" for r in rows[:3])


def advice_of(next4: float | None, momentum: float | None, rows: list[dict]) -> str:
    out = []
    if next4 is not None and next4 >= MOVE:
        out.append(f"지난 2년 모두 이맘때부터 4주 동안 검색이 늘었습니다(약 {next4:.0%}). 하루 예산이 일찍 바닥나지 않게 미리 여유를 두세요.")
    elif next4 is not None and next4 <= -MOVE:
        out.append(f"지난 2년 모두 이맘때부터 4주 동안 검색이 줄었습니다(약 {abs(next4):.0%}). 비수기에는 효율 낮은 키워드부터 입찰을 낮추세요.")
    elif momentum is not None and momentum >= MOVE:
        out.append(f"최근 4주 검색이 앞 8주보다 {momentum:.0%} 늘었습니다, 수요가 오르는 중입니다.")
    elif momentum is not None and momentum <= -MOVE:
        out.append(f"최근 4주 검색이 앞 8주보다 {abs(momentum):.0%} 줄었습니다, 수요가 내리는 중입니다.")
    up = sorted((r for r in rows if r.get("next4", 0) >= MOVE), key=lambda r: -r["next4"])
    down = sorted((r for r in rows if r.get("next4", 0) <= -MOVE), key=lambda r: r["next4"])
    if up:
        out.append(f"다음 4주에 검색이 늘 키워드: {_names(up)}.")
    if down:
        out.append(f"다음 4주에 검색이 줄 키워드: {_names(down)}.")
    return " ".join(out)


def demand_for(report: dict, today: dt.date, opener=None) -> dict | None:
    cost: dict[str, float] = {}
    for i in report.get("items") or []:
        if i.get("level") == "keyword" and i.get("cost") and i.get("name") and not i.get("brand"):      # 업체명 검색은 계절보다 그 업체의 성장
            cost[i["name"]] = cost.get(i["name"], 0) + float(i["cost"])                                 # 같은 키워드가 여러 광고그룹에 있으면 합침
    top = sorted(cost, key=lambda k: -cost[k])[:TOP]
    series = fetch_series(top, today, opener)
    if not series:
        return None
    rows = [{"name": k, **judge(series[k])} for k in top]
    good = [r for r in rows if "held" not in r]
    total, sure = sum(cost[k] for k in top), sum(cost[r["name"]] for r in good)
    out: dict = {"keywords": rows, "cover": round(sure / total, 2) if total else 0, "next4": None, "momentum": None}
    if good and sure >= total * COVER:
        for key in ("next4", "momentum"):
            out[key] = round(sum(r[key] * cost[r["name"]] for r in good) / sure, 3)
    text = advice_of(out["next4"], out["momentum"], good)
    if text:
        out["advice"] = text
    return out


def check_line(today: dt.date, opener=None) -> str:
    """열쇠가 실제로 통하는지 흔한 낱말로 한 번 물어봄, 고객 자료는 쓰지 않음 (리허설용, 기록에는 받은 주 수와 오류 번호만)."""
    if not os.environ.get("NAVER_DATALAB_ID"):
        return "검색 수요 열쇠: 없음"
    way = "새 방식" if os.environ.get("NAVER_DATALAB_HUB") == "1" else "예전 방식"
    try:
        got = fetch_series(["우산", "텀블러"], today, opener)
    except Exception as e:  # noqa: BLE001
        return f"검색 수요 열쇠({way}): 안 통함 ({type(e).__name__} {getattr(e, 'code', '')})".replace(" )", ")")
    n = min((sum(1 for v in x if v > 0) for x in got.values()), default=0)
    return f"검색 수요 열쇠({way}): {'통함' if n >= WEEKS - 4 else '자료가 모자람'}, {n}주치 받음"
