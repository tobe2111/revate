"""네이버 API '모양' 알아보기 — 세팅 적용 기능(기기 가중치 · 노출 시간 · 지역 · 확장소재 · 비즈채널)을 정확히 만들려고,
실제 계정에서 그 객체들이 어떤 칸(키)으로 되어 있는지만 읽는다. 읽기만 하고 아무것도 바꾸지 않음.

공개 저장소 로그에 남으므로 '키 이름 · 값의 종류(숫자/글/참거짓/목록)'와 대문자 코드값(예: TIME_WEEKLY_TARGET)만 남기고,
업체 이름 · 전화번호 · 주소 · 주소창 같은 실제 값은 절대 남기지 않는다.
"""

from __future__ import annotations

import re

CODE = re.compile(r"^[A-Z][A-Z0-9_]{2,40}$")       # 대문자 코드값만 (예: PC_MOBILE_TARGET, SUB_LINKS)
SECRETISH = re.compile(r"(phone|tel|addr|url|name|title|email|link|final|display|channelKey|businessInfo)", re.I)


def shape(v, depth: int = 0, key: str = ""):
    """값을 지우고 모양만: {"키": "int" | "str" | "CODE:TIME_WEEKLY_TARGET" | [모양] | {..}}"""
    if depth > 6:
        return "…"
    if isinstance(v, dict):
        return {k: shape(x, depth + 1, k) for k, x in list(v.items())[:40]}
    if isinstance(v, list):
        return [shape(v[0], depth + 1, key)] if v else []
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num" if SECRETISH.search(key) else ("num" if not isinstance(v, int) or abs(v) > 1000 else f"num:{v}")
    if isinstance(v, str):
        codeish = CODE.match(v) and not SECRETISH.search(key) and ("_" in v or re.search(r"(Tp|Type|type|status|Status|Code|code)$", key))
        return f"CODE:{v}" if codeish else "str"
    return type(v).__name__


def probe(api, cid: str, campaign_id: str, adgroup_id: str) -> list[tuple[str, object]]:
    """[(이름, 모양)] — 실패한 것은 (이름, "읽기 실패 HTTP n")."""
    out = []
    for label, path, params in (
        ("캠페인", f"/ncc/campaigns/{campaign_id}", {}),
        ("광고그룹", f"/ncc/adgroups/{adgroup_id}", {}),
        ("타겟", "/ncc/targets", {"ownerId": adgroup_id}),
        ("확장소재", "/ncc/ad-extensions", {"ownerId": adgroup_id}),
        ("비즈채널", "/ncc/channels", {}),
    ):
        try:
            res = api.get(path, cid, **params)
            if isinstance(res, list):          # 목록은 종류(type)마다 하나씩 모양을 남김
                seen, rows = set(), []
                for r in res:
                    t = str(r.get("targetTp") or r.get("type") or r.get("channelTp") or "") if isinstance(r, dict) else ""
                    if t not in seen:
                        seen.add(t)
                        rows.append(shape(r))
                res = rows[:12]
            else:
                res = shape(res)
            out.append((label, res))
        except Exception as e:  # noqa: BLE001
            out.append((label, f"읽기 실패 HTTP {getattr(e, 'status', '?')}"))
    return out
