"""어떤 네이버 광고 계정을 볼지와, 계정마다 어떤 API 키로 부를지.

두 가지 방식을 함께 쓸 수 있습니다.
  1) 대행사(관리) 키 하나 — NAVER_API_KEY · NAVER_SECRET_KEY · NAVER_CUSTOMER_ID
     네이버가 '관리 중인 광고주' 목록을 주면 그 계정들을 모두 봅니다.
     목록이 비어 있으면(요즘 네이버는 광고 계정마다 키를 주는 구조라 흔함) 그 키의 계정 하나를 봅니다.
  2) 광고 계정마다 키 — NAVER_ACCOUNTS (GitHub Secret 하나에 여러 개, JSON)
     [{"name": "업체명", "customerId": "1234567", "apiKey": "...", "secret": "..."}, ...]
     각 광고 계정의 '도구 → SA API 사용 관리'에서 받은 값.
같은 계정이 두 곳에 있으면 2)의 키를 씁니다.
"""

from __future__ import annotations

import json
import os

from naver_api import NaverAds, NaverAdsError


class Accounts:
    def __init__(self, clients: list[dict], apis: dict[str, NaverAds], default: NaverAds | None,
                 notes: list[str]):
        self.clients = clients
        self._apis = apis
        self._default = default
        self.notes = notes

    def api_for(self, cid: str) -> NaverAds:
        api = self._apis.get(str(cid)) or self._default
        if api is None:
            raise NaverAdsError(0, "이 계정의 API 키가 없습니다")
        return api


def parse_accounts(raw: str) -> tuple[list[dict], list[str]]:
    """NAVER_ACCOUNTS 를 읽어 올바른 줄만 돌려줌. 문제 있는 줄은 이유만 남김(키 값은 남기지 않음)."""
    if not raw.strip():
        return [], []
    try:
        data = json.loads(raw)
    except ValueError:
        return [], ["NAVER_ACCOUNTS 가 JSON 형식이 아닙니다 (대괄호 [ ] 와 큰따옴표 확인)"]
    if isinstance(data, dict):
        data = [data]
    out, notes = [], []
    for i, a in enumerate(data if isinstance(data, list) else [], 1):
        if not isinstance(a, dict):
            notes.append(f"NAVER_ACCOUNTS {i}번째 줄 형식 오류")
            continue
        cid = "".join(ch for ch in str(a.get("customerId", "")) if ch.isdigit())
        key, sec = str(a.get("apiKey", "")).strip(), str(a.get("secret", "")).strip()
        if not (cid and key and sec):
            notes.append(f"NAVER_ACCOUNTS {i}번째 줄에 customerId·apiKey·secret 중 빠진 것이 있음")
            continue
        out.append({"id": cid, "name": str(a.get("name", "")).strip()[:100] or cid, "loginId": "",
                    "apiKey": key, "secret": sec})
    return out, notes


def load_accounts(env=os.environ, make=NaverAds) -> Accounts:
    notes: list[str] = []
    clients: list[dict] = []
    apis: dict[str, NaverAds] = {}
    default = None

    key, sec, mid = (env.get("NAVER_API_KEY", "").strip(), env.get("NAVER_SECRET_KEY", "").strip(),
                     env.get("NAVER_CUSTOMER_ID", "").strip())
    if key and sec and mid:
        default = make(key, sec, mid)
        linked = default.clients()        # 실패하면 NaverAdsError 를 그대로 올림 (키가 틀린 것)
        if linked:
            clients += linked
        else:
            clients.append({"id": "".join(ch for ch in mid if ch.isdigit()), "name": "", "loginId": ""})
            notes.append("관리 중인 광고주 목록이 비어 있어 이 키의 광고 계정 하나만 봅니다")

    per, bad = parse_accounts(env.get("NAVER_ACCOUNTS", ""))
    notes += bad
    seen = {c["id"] for c in clients}
    for a in per:
        apis[a["id"]] = make(a["apiKey"], a["secret"], a["id"])
        if a["id"] in seen:
            for c in clients:
                if c["id"] == a["id"] and not c.get("name"):
                    c["name"] = a["name"]
        else:
            clients.append({"id": a["id"], "name": a["name"], "loginId": ""})
            seen.add(a["id"])
    for c in clients:
        c["name"] = c.get("name") or c["id"]
    if default is None and not apis:
        raise SystemExit("네이버 API 키가 없습니다. GitHub Secrets 에 NAVER_API_KEY·NAVER_SECRET_KEY·NAVER_CUSTOMER_ID "
                         "또는 NAVER_ACCOUNTS 를 넣어주세요.")
    return Accounts(clients, apis, default, notes)
