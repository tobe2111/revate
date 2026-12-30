"""쉬는 계정(최근 28일 광고 없음)의 '다시 시작 계획': 켜기 전에 막힌 곳을 고치고, 가장 잘됐던 것부터 켜게.

읽기만 함. 지난 1년 성과에서 1건 비용이 가장 낮았던 소재를 찾고, 시작 전 점검(계정 상태 · 픽셀)과 하루 예산 기준을 적는다.
예산은 '지난 비용대로 나온다면'이라는 셈일 뿐 결과를 약속하지 않음.
"""

from __future__ import annotations

import datetime as dt

LOOK_DAYS = 365
MIN_RESULTS = 5           # 이보다 적게 팔린 소재는 우연일 수 있어 '잘됐다'고 하지 않음
MIN_SHARE = 0.03
LEARN_WEEKLY = 50
PIXEL_DAYS = 7
STATUS = {2: "비활성", 3: "결제 문제", 7: "검토 중", 8: "정산 대기", 9: "유예 기간", 100: "닫는 중", 101: "닫힘"}


def _n(r: dict, kind: str) -> float:
    return r.get("conv_click" if kind == "sale" else "lead_click", 0) or 0


def best(rows: list[dict], vat: float = 1.1) -> tuple[str, list[dict]]:
    """(결과 종류, 1건 비용이 낮은 소재 3개). 결과가 모자라면 빈 목록."""
    kind = "sale" if sum(r["conv_click"] for r in rows) >= MIN_RESULTS else "lead"
    total = sum(r["spend"] for r in rows) or 1
    ok = [r for r in rows if _n(r, kind) >= MIN_RESULTS and r["spend"] / total >= MIN_SHARE]
    ok.sort(key=lambda r: r["spend"] / _n(r, kind))
    return kind, [{"id": r["ad_id"], "name": r["ad"], "adset": r["adset"], "cost": round(r["spend"] * vat), "results": round(_n(r, kind)),
                   "cpr": round(r["spend"] * vat / _n(r, kind))} for r in ok[:3]]


def checks(info: dict, pixels: list[dict] | None, kind: str, now: dt.datetime | None = None) -> list[dict]:
    """켜기 전에 볼 것. pixels 가 None 이면 읽지 못한 것이라 말하지 않음."""
    st = int(info.get("account_status") or 0)
    out = [{"ok": True, "title": "광고 계정이 정상입니다", "how": ""} if st == 1 else
           {"ok": False, "title": f"광고 계정 상태: {STATUS.get(st, '확인 필요')}", "how": "메타 광고 관리자에서 결제 수단 · 정책 알림을 먼저 풀어야 광고가 나갑니다."}]
    if pixels is None:
        return out
    now = now or dt.datetime.now(dt.timezone.utc)
    last = None
    for p in pixels:
        try:
            t = dt.datetime.strptime(str(p.get("last_fired_time") or ""), "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            continue
        last = max(last, t) if last else t
    need = "구매를 세지 못하면 메타가 살 사람을 찾아 줄 수 없습니다." if kind == "sale" else "홈페이지에서 신청을 받는다면 필요합니다. 메타 신청서(인스턴트 양식)만 쓰면 없어도 됩니다."
    if not pixels:
        out.append({"ok": False, "title": "픽셀(홈페이지 방문 · 구매를 세는 코드)이 없습니다", "how": need + " 광고를 켜기 전에 먼저 다세요."})
    elif last is None or (now - last).days >= PIXEL_DAYS:
        out.append({"ok": False, "title": "픽셀이 요즘 아무 신호도 받지 못했습니다", "how": need + " 홈페이지에 코드가 살아 있는지 확인하세요."})
    else:
        out.append({"ok": True, "title": "픽셀이 신호를 받고 있습니다", "how": ""})
    return out


def plan(info: dict, rows: list[dict], pixels: list[dict] | None, vat: bool = True, now: dt.datetime | None = None) -> dict:
    kind, top = best(rows, 1.1 if vat else 1.0)
    out = {"kind": kind, "checks": checks(info, pixels, kind, now), "best": top, "budget": None}
    if top and str(info.get("currency") or "KRW") == "KRW":
        cpr = sum(x["cost"] for x in top) / sum(x["results"] for x in top)
        full = round(cpr * LEARN_WEEKLY / 7, -3)
        out["budget"] = {"cpr": round(cpr), "perDay": int(full)}
    return out


def fetch(api, acct_id: str, info: dict, vat: bool = True, today: dt.date | None = None) -> dict:
    until = (today or dt.date.today()) - dt.timedelta(days=1)
    rows = api.window_ad_rows(acct_id, (until - dt.timedelta(days=LOOK_DAYS - 1)).isoformat(), until.isoformat())
    try:
        px = api.pixels(acct_id)
    except Exception:      # noqa: BLE001  권한이 없으면 픽셀 이야기를 하지 않음
        px = None
    out = plan(info, rows, px, vat)
    try:      # 거절된 광고 · 지출 한도도 켜기 전에 풀어야 함 (계정 상태는 위 점검에 이미 있음)
        import blocked
        ads = api.blocked_ads(acct_id, blocked.STATES)
        out["checks"] += [{"ok": False, "title": x["title"], "how": f"{x['why']} {x['how']}"}
                          for x in blocked.find({**info, "account_status": 1}, ads, recent_days=LOOK_DAYS)]
    except Exception:      # noqa: BLE001
        pass
    return out
