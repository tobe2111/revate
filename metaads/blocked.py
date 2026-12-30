"""광고가 나가지 못하게 막는 것: 계정 상태(결제 · 정책), 지출 한도, 거절 · 문제 있는 광고, 오래 걸리는 검토.

읽기만 함. 메타가 이미 알고 있는 이유를 그대로 읽어 '할 일' 맨 앞에 올리고, 광고가 멈췄을 때는 짐작 대신 확인된 원인을 적는다.
"""

from __future__ import annotations

import datetime as dt

from restart import STATUS

CAP_DAYS = 5              # 이 날수 안에 지출 한도에 닿으면 미리 알림
REVIEW_HOURS = 48         # 메타 검토는 보통 하루 안. 이틀이 넘으면 알림
RECENT_DAYS = 30          # 예전에 거절된 채 버려 둔 광고는 말하지 않음
STATES = ("DISAPPROVED", "WITH_ISSUES", "PENDING_REVIEW")


def _age(o: dict, now: dt.datetime) -> dt.timedelta | None:
    try:
        return now - dt.datetime.strptime(str(o.get("updated_time") or ""), "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


def _reason(o: dict) -> str:
    """메타가 적어 준 이유 (거절 정책 이름 또는 문제 요약). 없으면 빈 글자."""
    fb = (o.get("ad_review_feedback") or {}).get("global")
    if isinstance(fb, dict) and fb:
        return ", ".join(str(k).replace("_", " ") for k in fb)[:80]
    for x in o.get("issues_info") or []:
        if isinstance(x, dict) and (x.get("error_summary") or x.get("error_message")):
            return str(x.get("error_summary") or x["error_message"])[:80]
    return ""


def _names(ads: list[dict]) -> str:
    out = []
    for o in ads[:3]:
        r = _reason(o)
        out.append(f"'{o.get('name', '')}'" + (f" (메타가 적은 이유: {r})" if r else ""))
    return ", ".join(out) + (f" 외 {len(ads) - 3}개" if len(ads) > 3 else "")


def find(info: dict, ads: list[dict], *, spent_ids=(), per_day: float = 0, recent_days: int = RECENT_DAYS, now: dt.datetime | None = None) -> list[dict]:
    """할 일 목록 [{type, title, why, how, cause}]. cause 는 광고가 멈췄을 때 붙일 짧은 원인(멈출 만한 것만)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    out = []

    def add(title, why, how, cause=""):
        out.append({"type": "health", "title": title, "why": why, "how": how, "cause": cause})

    st = int(info.get("account_status") or 0)
    if st in STATUS:
        add(f"광고 계정 상태: {STATUS[st]}", "이 상태가 이어지면 광고가 나가지 않습니다.",
            "메타 광고 관리자의 '청구 및 결제'에서 결제 수단과 미납 금액을, '계정 품질'에서 정책 알림을 확인하세요.", f"광고 계정 상태가 '{STATUS[st]}'입니다")
    try:
        cap, spent = float(info.get("spend_cap") or 0), float(info.get("amount_spent") or 0)
    except (TypeError, ValueError):
        cap = spent = 0
    if cap > 0 and str(info.get("currency") or "KRW") == "KRW":
        left = cap - spent
        how = "메타 광고 관리자의 '청구 및 결제'에서 계정 지출 한도를 올리거나 다시 설정하세요."
        if left <= 0:
            add("계정 지출 한도를 다 썼습니다", f"정해 둔 한도 {cap:,.0f}원에 닿아 광고가 나가지 않습니다.", how, "계정 지출 한도를 다 썼습니다")
        elif per_day > 0 and left / per_day <= CAP_DAYS:
            n = int(left / per_day)
            add(f"계정 지출 한도가 {f'약 {n}일치' if n else '하루치도 안'} 남았습니다", f"한도까지 {left:,.0f}원 남았고 요즘 하루 {per_day:,.0f}원씩 씁니다. 닿으면 모든 광고가 한꺼번에 멈춥니다.", how)

    ids = {str(i) for i in spent_ids}
    live = [o for o in ads if o.get("status", "ACTIVE") == "ACTIVE"]          # 사람이 끈 광고는 말하지 않음

    def fresh(o):
        a = _age(o, now)
        return str(o.get("id")) in ids or (a is not None and a.days < recent_days)
    bad = [o for o in live if o.get("effective_status") == "DISAPPROVED" and fresh(o)]
    if bad:
        add(f"메타가 거절한 광고 {len(bad)}개", _names(bad) + ".",
            "메타 광고 관리자에서 그 광고를 열어 걸린 문구 · 이미지를 고쳐 다시 올리세요. 잘못된 거절이면 '검토 요청'을 누르세요. 거절이 쌓이면 계정이 막힐 수 있습니다.",
            f"메타가 거절한 광고가 {len(bad)}개 있습니다")
    odd = [o for o in live if o.get("effective_status") == "WITH_ISSUES" and fresh(o)]
    if odd:
        add(f"문제가 있어 나가지 못하는 광고 {len(odd)}개", _names(odd) + ".", "메타 광고 관리자에서 그 광고에 뜬 알림을 열어 안내대로 고치세요.",
            f"문제가 있어 나가지 못하는 광고가 {len(odd)}개 있습니다")
    slow = [o for o in live if o.get("effective_status") == "PENDING_REVIEW" and (a := _age(o, now)) is not None
            and dt.timedelta(hours=REVIEW_HOURS) < a < dt.timedelta(days=recent_days)]
    if slow:
        add(f"이틀 넘게 검토 중인 광고 {len(slow)}개", _names(slow) + ". 메타 검토는 보통 하루 안에 끝납니다.",
            "하루 더 기다려도 그대로면 광고를 복제해 다시 올리거나 메타 고객센터에 문의하세요. 그 사이 광고를 고치면 검토가 처음부터 다시 시작됩니다.")
    return out


def attach(rep: dict, found: list[dict]) -> None:
    """진단의 할 일 맨 앞에 넣고, '광고 멈춤' 신호에는 확인된 원인을 붙임. rep 을 직접 고침."""
    causes = [x["cause"] for x in found if x["cause"]]
    if isinstance(rep.get("diagnosis"), dict):
        rep["diagnosis"]["todo"] = [{k: x[k] for k in ("type", "title", "why", "how")} for x in found] + list(rep["diagnosis"].get("todo") or [])
    for a in rep.get("alerts") or []:
        if a.get("type") == "stopped" and causes:
            a["detail"] = f"{a.get('detail', '')} 메타에서 확인한 것: {', '.join(causes)}.".strip()
