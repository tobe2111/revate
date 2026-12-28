"""어떤 네이버 광고 계정을 볼지와, 계정마다 어떤 API 키로 부를지.

두 가지 방식을 함께 쓸 수 있습니다.
  1) 대행사(관리) 키 하나, NAVER_API_KEY · NAVER_SECRET_KEY · NAVER_CUSTOMER_ID
     네이버가 '관리 중인 광고주' 목록을 주면 그 계정들을 모두 봅니다.
     목록이 비어 있으면(요즘 네이버는 광고 계정마다 키를 주는 구조라 흔함) 그 키의 계정 하나를 봅니다.
  2) 광고 계정마다 키, NAVER_ACCOUNTS (GitHub Secret 하나에 여러 개, JSON)
     [{"name": "업체명", "customerId": "1234567", "apiKey": "...", "secret": "..."}, ...]
     각 광고 계정의 '도구 → SA API 사용 관리'에서 받은 값.
  3) 홈페이지 고객 설정에 저장한 광고 계정 전용 키, 운영사 콘솔에서 넣으면 자동 실행이 연동 API 로 받아 감
     (GitHub 에 JSON 을 넣지 않아도 됨, 가장 쉬운 방법)
     운영사 콘솔 '설정 · 보안 → 열쇠 칸'에 넣은 대행사 키도 같은 길로 받아 감 (GitHub 의 1) 이 비어 있을 때)
같은 계정이 여러 곳에 있으면 3) → 2) → 1) 순서로 씁니다.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from naver_api import NaverAds, NaverAdsError


class Accounts:
    def __init__(self, clients: list[dict], apis: dict[str, NaverAds], default: NaverAds | None,
                 notes: list[str]):
        self.clients = clients
        self._apis = apis
        self._default = default
        self.notes = notes
        self.agency: dict = {}      # 대행사 키의 주인 계정 {customerId, loginId}, 콘솔 표시용

    @property
    def has_default(self) -> bool:
        return self._default is not None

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


def dashboard_accounts(env=os.environ, everyone: bool = False) -> tuple[list[dict], str]:
    """홈페이지에 저장한 광고 계정별 키 [{customerId, name, apiKey, secret}]. 실패하면 ([], 이유), 키 값은 남기지 않음."""
    url, token = env.get("DASHBOARD_URL", "").strip().rstrip("/"), env.get("DASHBOARD_TOKEN", "").strip()
    if not (url and token):
        # 연동 설정이 빠졌으면 '할 일 없음'이 아니라 문제로 남김 (지워진 Secret 이 조용히 모든 발송을 멈추지 않게)
        return [], "홈페이지 연동 설정(DASHBOARD_URL · DASHBOARD_TOKEN)이 없습니다"
    try:
        # everyone: 시험 실행, 발송을 아직 안 켠 계정의 키도 받음 (메일은 운영사에게만 가고 광고는 안 바꿈)
        req = urllib.request.Request(url + "/ads/api/credentials" + ("?all=1" if everyone else ""), headers={"Authorization": f"Bearer {token}",
                                                                             "User-Agent": "ads-report-bot"})
        import dashhttp
        with dashhttp.urlopen(req, timeout=30) as r:          # 홈페이지가 주소를 옮겨도 같은 요청으로 따라감
            data = json.loads(r.read().decode() or "{}")
        out = [a for a in data.get("accounts", []) if isinstance(a, dict)]
        dl = data.get("datalab")
        if isinstance(dl, dict) and dl.get("clientId") and dl.get("clientSecret"):     # 수요 예측(데이터랩)용, 이 실행 안에서만
            os.environ.setdefault("NAVER_DATALAB_ID", str(dl["clientId"]))
            os.environ.setdefault("NAVER_DATALAB_SECRET", str(dl["clientSecret"]))
            # 새 방식(네이버 클라우드) 키인지는 '지금 쓰는 키' 가 홈페이지에서 온 그 키일 때만 표시 (직접 넣은 키와 섞이지 않게)
            if dl.get("hub") is True and os.environ["NAVER_DATALAB_ID"] == str(dl["clientId"]):
                os.environ["NAVER_DATALAB_HUB"] = "1"
        ag = data.get("agency")
        if isinstance(ag, dict) and ag.get("apiKey") and ag.get("secret") and ag.get("customerId"):
            out.append({**ag, "agency": True})   # 콘솔 '열쇠 칸'의 대행사 키, GitHub 에 네이버 키를 안 넣어도 되게
        return out, ""
    except urllib.error.HTTPError as e:     # 상태 번호만 (응답 본문은 공개 로그에 남기지 않음)
        hint = ", 연동 키(DASHBOARD_TOKEN)가 지금 발급된 키와 다릅니다. 광고 화면에서 새로 발급해 GitHub 에 넣어 주세요" if e.code == 401 else ""
        return [], f"홈페이지에 저장한 계정 키를 못 가져옴 (HTTP {e.code}){hint}"
    except Exception as e:  # noqa: BLE001, 홈페이지에 없어도 GitHub 키로는 돌 수 있게
        return [], f"홈페이지에 저장한 계정 키를 못 가져옴 ({type(e).__name__})"


def nothing_enabled(env, web: list[dict], note: str) -> bool:
    """GitHub 에 네이버 키가 없고, 홈페이지에서는 잘 받아 왔는데 발송 켜진 계정이 하나도 없음 → 할 일 없음 (오류 아님)."""
    gh = any(env.get(k, "").strip() for k in ("NAVER_API_KEY", "NAVER_ACCOUNTS"))
    return not gh and not note and not web


def load_accounts(env=os.environ, make=NaverAds, extra: list[dict] | None = None) -> Accounts:
    notes: list[str] = []
    clients: list[dict] = []
    apis: dict[str, NaverAds] = {}
    default = None
    agency_info: dict = {}

    key, sec, mid = (env.get("NAVER_API_KEY", "").strip(), env.get("NAVER_SECRET_KEY", "").strip(),
                     env.get("NAVER_CUSTOMER_ID", "").strip())
    ag = next((a for a in extra or [] if a.get("agency")), None)
    extra = [a for a in extra or [] if not a.get("agency")]
    if not (key and sec and mid) and ag:        # GitHub 에 없으면 홈페이지 콘솔에 넣은 대행사 키로
        key, sec, mid = str(ag["apiKey"]).strip(), str(ag["secret"]).strip(), str(ag["customerId"]).strip()
    if key and sec and mid:
        default = make(key, sec, mid)
        try:
            linked = default.clients()
        except NaverAdsError as e:
            # 대행사 키가 막혀도 고객별 키가 있는 곳은 계속 돌게, 고객별 키도 없으면 아래에서 그대로 멈춤
            if not (extra or env.get("NAVER_ACCOUNTS", "").strip()):
                raise
            notes.append(f"대행사 키로 광고주 목록을 못 받음 (HTTP {e.status}), 고객별 키가 있는 곳만 진행")
            default, linked = None, None
        if default is not None:
            m = getattr(default, "manager", None) or {}
            agency_info = {"customerId": m.get("customerId") or "".join(ch for ch in mid if ch.isdigit()),
                           "loginId": m.get("loginId", ""), "keys": m.get("keys", [])}
        if linked:
            clients += linked
        elif default is not None:
            clients.append({"id": "".join(ch for ch in mid if ch.isdigit()), "name": "", "loginId": ""})
            notes.append("관리 중인 광고주 목록이 비어 있어 이 키의 광고 계정 하나만 봅니다")

    per, bad = parse_accounts(env.get("NAVER_ACCOUNTS", ""))
    notes += bad
    if extra:                                   # 홈페이지에 저장한 키가 가장 우선 (운영사가 가장 최근에 넣은 값)
        web, bad2 = parse_accounts(json.dumps(extra))
        notes += [n.replace("NAVER_ACCOUNTS", "홈페이지 저장 키") for n in bad2]
        ids = {a["id"] for a in web}
        per = [a for a in per if a["id"] not in ids] + web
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
        raise SystemExit("네이버 API 키가 없습니다. 홈페이지 운영사 콘솔 → 광고 → 고객 설정의 '네이버 API 키' 칸에 넣거나, "
                         "GitHub Secrets 에 NAVER_API_KEY·NAVER_SECRET_KEY·NAVER_CUSTOMER_ID 또는 NAVER_ACCOUNTS 를 넣어주세요.")
    acc = Accounts(clients, apis, default, notes)
    acc.agency = agency_info
    return acc
