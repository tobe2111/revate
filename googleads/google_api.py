"""구글 광고 API 연결 (읽기 전용). 성과를 가져오기만 하고 광고는 바꾸지 않습니다.

광고를 실제로 바꾸는 일(입찰가 · 예산 · 제외 키워드 · 끄기)은 유어팀 홈페이지가 합니다.
운영사가 화면에서 '전 → 후'를 보고 확인을 누를 때만 바뀝니다 (website: cloudflare/src/googleAds.js).

필요한 값 (환경 변수)
  GOOGLE_ADS_DEVELOPER_TOKEN    (선택) 예전 개발자 토큰. 구글이 2026-09-09 에 없앴으므로 비워 둬도 됩니다.
                                지금은 OAuth 클라이언트를 만든 '구글 클라우드 프로젝트'의 접근 단계로 허락합니다.
  GOOGLE_ADS_CLIENT_ID          구글 클라우드 → OAuth 클라이언트 ID
  GOOGLE_ADS_CLIENT_SECRET      위 클라이언트의 보안 비밀
  GOOGLE_ADS_REFRESH_TOKEN      관리자 계정으로 한 번 로그인해 받은 갱신 토큰
  GOOGLE_ADS_LOGIN_CUSTOMER_ID  관리자 계정(MCC) 번호 (예: 123-456-7890)
  GOOGLE_ADS_API_VERSION        (선택) 기본 v25

표준 라이브러리만 씁니다 (설치할 것 없음).
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

API_VERSION = os.environ.get("GOOGLE_ADS_API_VERSION", "").strip() or "v25"
BASE = "https://googleads.googleapis.com"
TOKEN_URL = "https://oauth2.googleapis.com/token"
MICROS = 1_000_000

# 구글이 돌려주는 오류 이름 → 사람이 할 일
HINTS = {
    "CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION": "구글 클라우드 프로젝트가 아직 '테스트' 단계입니다. 클라우드 콘솔 → Google Ads API 개요 → 접근 단계 올리기에서 'Explorer' 를 신청해 주세요.",
    "DEVELOPER_TOKEN_NOT_APPROVED": "구글 클라우드 프로젝트가 아직 '테스트' 단계입니다. 클라우드 콘솔 → Google Ads API 개요에서 'Explorer' 접근을 신청해 주세요.",
    "DEVELOPER_TOKEN_PROHIBITED": "이 개발자 토큰은 이 구글 클라우드 프로젝트에서 쓸 수 없습니다. 토큰을 받은 관리자 계정과 OAuth 프로젝트를 확인해 주세요.",
    "USER_PERMISSION_DENIED": "로그인한 구글 계정에 이 광고 계정 권한이 없습니다. GOOGLE_ADS_LOGIN_CUSTOMER_ID(관리자 계정 번호)와 연결 상태를 확인해 주세요.",
    "CUSTOMER_NOT_ENABLED": "이 광고 계정은 사용 중지 상태이거나 아직 결제 설정이 끝나지 않았습니다.",
    "NOT_ADS_USER": "로그인한 구글 계정이 구글 광고 사용자가 아닙니다. 관리자 계정에 접근할 수 있는 계정으로 갱신 토큰을 다시 받아 주세요.",
    "invalid_grant": "갱신 토큰이 만료되었거나 취소되었습니다. OAuth 동의 화면이 '테스트' 상태면 7일마다 만료됩니다. '프로덕션'으로 바꾸고 토큰을 다시 받아 주세요.",
    "invalid_client": "OAuth 클라이언트 ID 또는 보안 비밀이 틀렸습니다.",
    "UNAUTHENTICATED": "로그인 정보(갱신 토큰)를 확인해 주세요.",
    "RESOURCE_EXHAUSTED": "구글 API 하루 호출 한도를 넘었습니다. 내일 다시 시도됩니다.",
}


class GoogleAdsError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message

    @property
    def hint(self) -> str:
        return HINTS.get(self.code) or (self.message[:200] if self.message else "구글 광고 API 오류")


def digits(cid: str) -> str:
    """123-456-7890 → 1234567890"""
    return "".join(ch for ch in str(cid or "") if ch.isdigit())


def dashed(cid: str) -> str:
    d = digits(cid)
    return f"{d[:3]}-{d[3:6]}-{d[6:]}" if len(d) == 10 else d


def micros(v) -> float:
    """구글은 금액을 100만 배 정수(문자열)로 줍니다 → 원."""
    try:
        return int(v) / MICROS
    except (TypeError, ValueError):
        try:
            return float(v) / MICROS
        except (TypeError, ValueError):
            return 0.0


def num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _error_code(body: dict) -> tuple[str, str]:
    """구글 오류 응답에서 가장 구체적인 오류 이름과 설명을 꺼냄."""
    if not isinstance(body, dict):
        return "", ""
    if "error" in body and isinstance(body["error"], str):          # OAuth 토큰 오류
        return body["error"], body.get("error_description", "")
    err = body.get("error") or {}
    for d in err.get("details") or []:
        for e in d.get("errors") or []:
            for v in (e.get("errorCode") or {}).values():
                return str(v), e.get("message", "") or err.get("message", "")
    return str(err.get("status", "")), str(err.get("message", ""))


class GoogleAds:
    def __init__(self, developer_token: str, client_id: str, client_secret: str, refresh_token: str,
                 login_customer_id: str = "", *, opener=None, version: str = API_VERSION):
        self.developer_token = developer_token
        self.client_id, self.client_secret, self.refresh_token = client_id, client_secret, refresh_token
        self.login_customer_id = digits(login_customer_id)
        self.version = version
        self._open = opener or urllib.request.urlopen
        self._token, self._token_until = "", 0.0

    @classmethod
    def from_env(cls, env=None) -> "GoogleAds":
        e = env if env is not None else os.environ
        g = lambda k: str(e.get(k, "") or "").strip()
        return cls(g("GOOGLE_ADS_DEVELOPER_TOKEN"), g("GOOGLE_ADS_CLIENT_ID"), g("GOOGLE_ADS_CLIENT_SECRET"),
                   g("GOOGLE_ADS_REFRESH_TOKEN"), g("GOOGLE_ADS_LOGIN_CUSTOMER_ID"))

    def missing(self) -> list[str]:
        names = {"GOOGLE_ADS_CLIENT_ID": self.client_id,
                 "GOOGLE_ADS_CLIENT_SECRET": self.client_secret, "GOOGLE_ADS_REFRESH_TOKEN": self.refresh_token}
        return [k for k, v in names.items() if not v]

    # ───────── 로그인 ─────────
    def access_token(self) -> str:
        if self._token and time.time() < self._token_until:
            return self._token
        data = urllib.parse.urlencode({"grant_type": "refresh_token", "client_id": self.client_id,
                                       "client_secret": self.client_secret, "refresh_token": self.refresh_token}).encode()
        req = urllib.request.Request(TOKEN_URL, data=data, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        body = self._send(req)
        self._token = body.get("access_token", "")
        if not self._token:
            raise GoogleAdsError(401, "UNAUTHENTICATED", "토큰 응답에 access_token 이 없습니다")
        self._token_until = time.time() + max(60, int(body.get("expires_in", 3600)) - 300)
        return self._token

    def _send(self, req) -> dict:
        for attempt in range(3):
            try:
                with self._open(req, timeout=60) as r:
                    raw = r.read().decode()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                try:
                    body = json.loads(e.read().decode() or "{}")
                except (ValueError, UnicodeDecodeError):
                    body = {}
                code, msg = _error_code(body)
                if e.code in (429, 500, 502, 503) and attempt < 2:
                    time.sleep(2 + attempt * 3)
                    continue
                raise GoogleAdsError(e.code, code or str(e.code), msg) from None
            except urllib.error.URLError:
                if attempt < 2:
                    time.sleep(2)
                    continue
                raise
        return {}

    def _headers(self) -> dict:
        h = {"Authorization": f"Bearer {self.access_token()}",
             "Content-Type": "application/json", "User-Agent": "ads-report-bot"}
        if self.developer_token:        # 2026-09 이후 구글은 이 값을 보지 않음. 넣었으면 보내기만 함
            h["developer-token"] = self.developer_token
        if self.login_customer_id:
            h["login-customer-id"] = self.login_customer_id
        return h

    def call(self, method: str, path: str, body=None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"{BASE}/{self.version}/{path}", data=data, method=method, headers=self._headers())
        return self._send(req)

    def search(self, cid: str, query: str) -> list[dict]:
        """GAQL(구글 광고 질의어)로 읽기. 쪽이 나뉘어 오면 끝까지 받음."""
        out, token = [], ""
        for _ in range(200):
            body = {"query": " ".join(query.split())}
            if token:
                body["pageToken"] = token
            res = self.call("POST", f"customers/{digits(cid)}/googleAds:search", body)
            out.extend(res.get("results") or [])
            token = res.get("nextPageToken", "")
            if not token:
                break
        return out

    # ───────── 계정 ─────────
    def accessible(self) -> list[str]:
        res = self.call("GET", "customers:listAccessibleCustomers")
        return [r.split("/")[-1] for r in res.get("resourceNames") or []]

    def child_accounts(self) -> list[dict]:
        """관리자 계정(MCC) 아래의 광고 계정들 (관리자 계정 자신 · 하위 관리자 계정 제외)."""
        if not self.login_customer_id:
            return []
        rows = self.search(self.login_customer_id, """
            SELECT customer_client.id, customer_client.descriptive_name, customer_client.manager,
                   customer_client.status, customer_client.currency_code, customer_client.test_account
            FROM customer_client WHERE customer_client.level <= 1""")
        out = []
        for r in rows:
            c = r.get("customerClient") or {}
            if c.get("manager"):
                continue
            out.append({"id": dashed(c.get("id", "")), "name": c.get("descriptiveName", ""),
                        "status": c.get("status", ""), "currency": c.get("currencyCode", ""),
                        "test": bool(c.get("testAccount"))})
        return out

    def account(self, cid: str) -> dict:
        rows = self.search(cid, "SELECT customer.id, customer.descriptive_name, customer.currency_code, "
                                "customer.time_zone, customer.test_account FROM customer")
        c = (rows[0] if rows else {}).get("customer") or {}
        return {"id": dashed(c.get("id", cid)), "name": c.get("descriptiveName", ""),
                "currency": c.get("currencyCode", ""), "timeZone": c.get("timeZone", ""),
                "test": bool(c.get("testAccount"))}

    # ───────── 성과 ─────────
    def campaigns(self, cid: str, since: str, until: str) -> list[dict]:
        rows = self.search(cid, f"""
            SELECT campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type,
                   campaign.bidding_strategy_type, campaign.bidding_strategy,
                   campaign.maximize_conversion_value.target_roas, campaign.target_roas.target_roas,
                   campaign.target_cpa.target_cpa_micros, campaign.maximize_conversions.target_cpa_micros,
                   campaign_budget.resource_name, campaign_budget.amount_micros, campaign_budget.explicitly_shared,
                   metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions,
                   metrics.conversions_value, metrics.search_budget_lost_impression_share,
                   metrics.search_impression_share
            FROM campaign
            WHERE segments.date BETWEEN '{since}' AND '{until}' AND campaign.status != 'REMOVED'""")
        return [normalize_campaign(r) for r in rows]

    def keywords(self, cid: str, since: str, until: str) -> list[dict]:
        rows = self.search(cid, f"""
            SELECT campaign.id, campaign.name, ad_group.id, ad_group.name, ad_group.cpc_bid_micros,
                   ad_group_criterion.criterion_id, ad_group_criterion.keyword.text,
                   ad_group_criterion.keyword.match_type, ad_group_criterion.status,
                   ad_group_criterion.cpc_bid_micros, ad_group_criterion.effective_cpc_bid_micros,
                   ad_group_criterion.quality_info.quality_score,
                   ad_group_criterion.quality_info.search_predicted_ctr,
                   ad_group_criterion.quality_info.creative_quality_score,
                   ad_group_criterion.quality_info.post_click_quality_score,
                   metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions,
                   metrics.conversions_value, metrics.average_cpc
            FROM keyword_view
            WHERE segments.date BETWEEN '{since}' AND '{until}'
              AND ad_group_criterion.status != 'REMOVED' AND ad_group_criterion.negative = FALSE""")
        return [normalize_keyword(r) for r in rows]

    def search_terms(self, cid: str, since: str, until: str) -> list[dict]:
        rows = self.search(cid, f"""
            SELECT campaign.id, campaign.name, ad_group.id, ad_group.name,
                   search_term_view.search_term, search_term_view.status,
                   metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions,
                   metrics.conversions_value
            FROM search_term_view
            WHERE segments.date BETWEEN '{since}' AND '{until}' AND metrics.clicks > 0""")
        return [normalize_term(r) for r in rows]

    def weekdays(self, cid: str, since: str, until: str) -> list[dict]:
        """캠페인 × 요일 성과 (요일별 입찰 조정 제안용)."""
        rows = self.search(cid, f"""
            SELECT campaign.id, segments.day_of_week, metrics.cost_micros, metrics.clicks, metrics.conversions,
                   metrics.conversions_value
            FROM campaign WHERE segments.date BETWEEN '{since}' AND '{until}' AND campaign.status = 'ENABLED'""")
        out: dict[tuple, dict] = {}
        for r in rows:
            c, sg, m = r.get("campaign") or {}, r.get("segments") or {}, r.get("metrics") or {}
            key = (str(c.get("id", "")), sg.get("dayOfWeek", ""))
            a = out.setdefault(key, {"campaignId": key[0], "day": key[1], "cost": 0.0, "clk": 0.0, "conv": 0.0, "sales": 0.0})
            a["cost"] += micros(m.get("costMicros"))
            a["clk"] += num(m.get("clicks"))
            a["conv"] += num(m.get("conversions"))
            a["sales"] += num(m.get("conversionsValue"))
        return list(out.values())

    def devices(self, cid: str, since: str, until: str) -> list[dict]:
        """캠페인 × 기기 성과 (기기별 입찰 조정 제안용)."""
        rows = self.search(cid, f"""
            SELECT campaign.id, segments.device, metrics.cost_micros, metrics.clicks, metrics.conversions,
                   metrics.conversions_value
            FROM campaign WHERE segments.date BETWEEN '{since}' AND '{until}' AND campaign.status = 'ENABLED'""")
        out: dict[tuple, dict] = {}
        for r in rows:
            c, sg, m = r.get("campaign") or {}, r.get("segments") or {}, r.get("metrics") or {}
            key = (str(c.get("id", "")), sg.get("device", ""))
            a = out.setdefault(key, {"campaignId": key[0], "device": key[1], "cost": 0.0, "clk": 0.0, "conv": 0.0, "sales": 0.0})
            a["cost"] += micros(m.get("costMicros"))
            a["clk"] += num(m.get("clicks"))
            a["conv"] += num(m.get("conversions"))
            a["sales"] += num(m.get("conversionsValue"))
        return list(out.values())

    def places(self, cid: str, since: str, until: str) -> list[dict]:
        """캠페인 × 나간 곳(유튜브 · 디스커버 · Gmail · 제휴 앱 …) 성과. 키워드가 없는 캠페인을 읽는 데 씀."""
        rows = self.search(cid, f"""
            SELECT campaign.id, segments.ad_network_type, metrics.cost_micros, metrics.clicks, metrics.conversions
            FROM campaign WHERE segments.date BETWEEN '{since}' AND '{until}' AND campaign.status != 'REMOVED'""")
        out: dict[tuple, dict] = {}
        for r in rows:
            c, sg, m = r.get("campaign") or {}, r.get("segments") or {}, r.get("metrics") or {}
            key = (str(c.get("id", "")), sg.get("adNetworkType", ""))
            a = out.setdefault(key, {"campaignId": key[0], "network": key[1], "cost": 0.0, "clk": 0.0, "conv": 0.0})
            a["cost"] += micros(m.get("costMicros"))
            a["clk"] += num(m.get("clicks"))
            a["conv"] += num(m.get("conversions"))
        return list(out.values())

    def ads(self, cid: str, since: str, until: str) -> list[dict]:
        """광고그룹 × 광고 문구 성과 (안 팔리는 문구 끄기 제안용). 반응형 검색 광고는 첫 제목을 이름으로."""
        rows = self.search(cid, f"""
            SELECT campaign.id, campaign.name, ad_group.id, ad_group.name, ad_group_ad.ad.id, ad_group_ad.status,
                   ad_group_ad.ad.responsive_search_ad.headlines, ad_group_ad.ad.responsive_search_ad.descriptions,
                   ad_group_ad.ad.final_urls, metrics.cost_micros, metrics.impressions,
                   metrics.clicks, metrics.conversions, metrics.conversions_value
            FROM ad_group_ad
            WHERE segments.date BETWEEN '{since}' AND '{until}' AND ad_group_ad.status != 'REMOVED'""")
        return [normalize_ad(r) for r in rows]

    def hours(self, cid: str, since: str, until: str) -> list[dict]:
        """캠페인 × 시간대(0~23시) 성과 (예산이 몇 시에 바닥나는지 보기용)."""
        rows = self.search(cid, f"""
            SELECT campaign.id, segments.hour, metrics.cost_micros, metrics.clicks, metrics.conversions,
                   metrics.conversions_value
            FROM campaign WHERE segments.date BETWEEN '{since}' AND '{until}' AND campaign.status = 'ENABLED'""")
        out: dict[tuple, dict] = {}
        for r in rows:
            c, sg, m = r.get("campaign") or {}, r.get("segments") or {}, r.get("metrics") or {}
            key = (str(c.get("id", "")), int(sg.get("hour") or 0))
            a = out.setdefault(key, {"campaignId": key[0], "hour": key[1], "cost": 0.0, "clk": 0.0, "conv": 0.0, "sales": 0.0})
            a["cost"] += micros(m.get("costMicros"))
            a["clk"] += num(m.get("clicks"))
            a["conv"] += num(m.get("conversions"))
            a["sales"] += num(m.get("conversionsValue"))
        return list(out.values())

    def keyword_ideas(self, cid: str, seeds: list[str], url: str = "") -> list[dict]:
        """구글 키워드 도구: 씨앗 낱말(과 홈페이지)로 연관 키워드 · 월간 검색수 · 1페이지 상단 입찰가(낮음~높음).
        한국 · 한국어 · 구글 검색 기준. 각 줄: {keyword, monthly, comp, low, high}"""
        body = {"language": "languageConstants/1012", "geoTargetConstants": ["geoTargetConstants/2410"],
                "keywordPlanNetwork": "GOOGLE_SEARCH", "includeAdultKeywords": False, "pageSize": 1000}
        seeds = [x for x in seeds if x][:20]
        if url and seeds:
            body["keywordAndUrlSeed"] = {"url": url, "keywords": seeds}
        elif url:
            body["urlSeed"] = {"url": url}
        else:
            body["keywordSeed"] = {"keywords": seeds}
        res = self.call("POST", f"customers/{digits(cid)}:generateKeywordIdeas", body)
        out = []
        for r in res.get("results", []) or []:
            m = r.get("keywordIdeaMetrics") or {}
            out.append({"keyword": str(r.get("text", "")), "monthly": int(num(m.get("avgMonthlySearches"))),
                        "comp": str(m.get("competition", "")),
                        "low": micros(m.get("lowTopOfPageBidMicros")), "high": micros(m.get("highTopOfPageBidMicros"))})
        return out

    def conversion_setup(self, cid: str) -> dict:
        """구매 추적 점검표용: 계정의 전환 추적 상태 + 전환 액션 목록 (+ 최근 30일에 잡힌 수)."""
        st = self.search(cid, "SELECT customer.conversion_tracking_setting.conversion_tracking_status FROM customer")
        status = ((st[0].get("customer") or {}).get("conversionTrackingSetting") or {}).get("conversionTrackingStatus", "") if st else ""
        rows = self.search(cid, """
            SELECT conversion_action.id, conversion_action.name, conversion_action.status, conversion_action.category,
                   conversion_action.type, conversion_action.primary_for_goal
            FROM conversion_action WHERE conversion_action.status != 'REMOVED'""")
        recent = {}
        try:
            for r in self.search(cid, """
                SELECT segments.conversion_action, metrics.all_conversions
                FROM customer WHERE segments.date DURING LAST_30_DAYS"""):
                name = str((r.get("segments") or {}).get("conversionAction", ""))
                recent[name.rsplit("/", 1)[-1]] = recent.get(name.rsplit("/", 1)[-1], 0.0) + num((r.get("metrics") or {}).get("allConversions"))
        except GoogleAdsError:
            recent = None
        out = []
        for r in rows:
            c = r.get("conversionAction") or {}
            cid_ = str(c.get("id", ""))
            out.append({"id": cid_, "name": c.get("name", ""), "status": c.get("status", ""), "category": c.get("category", ""),
                        "type": c.get("type", ""), "primary": bool(c.get("primaryForGoal")),
                        "recent": None if recent is None else round(recent.get(cid_, 0.0), 1)})
        return {"status": status, "actions": out}

    def campaign_status(self, cid: str) -> list[dict]:
        """켜 둔 캠페인이 실제로 나가고 있는지와, 안 나가면 그 까닭."""
        rows = self.search(cid, """
            SELECT campaign.id, campaign.name, campaign.primary_status, campaign.primary_status_reasons
            FROM campaign WHERE campaign.status = 'ENABLED'""")
        return [{"id": str(c.get("id", "")), "name": c.get("name", ""), "status": c.get("primaryStatus", ""),
                 "reasons": c.get("primaryStatusReasons") or []} for c in ((r.get("campaign") or {}) for r in rows)]

    def campaign_ends(self, cid: str) -> list[dict]:
        """켜 둔 캠페인의 종료일 (v23 부터 end_date 대신 end_date_time)."""
        rows = self.search(cid, "SELECT campaign.id, campaign.name, campaign.end_date_time FROM campaign WHERE campaign.status = 'ENABLED'")
        return [{"id": str(c.get("id", "")), "name": c.get("name", ""), "end": c.get("endDateTime", "")} for c in ((r.get("campaign") or {}) for r in rows)]

    def ad_policy(self, cid: str) -> list[dict]:
        """켜 둔 광고 가운데 구글이 거절했거나 노출을 제한한 것과 그 이유(정책 이름)."""
        rows = self.search(cid, """
            SELECT campaign.name, ad_group.name, ad_group_ad.ad.id, ad_group_ad.policy_summary.approval_status,
                   ad_group_ad.policy_summary.policy_topic_entries
            FROM ad_group_ad
            WHERE ad_group_ad.status = 'ENABLED' AND ad_group.status = 'ENABLED' AND campaign.status = 'ENABLED'""")
        out = []
        for r in rows:
            p = (r.get("adGroupAd") or {}).get("policySummary") or {}
            if p.get("approvalStatus") not in ("DISAPPROVED", "APPROVED_LIMITED", "AREA_OF_INTEREST_ONLY"):
                continue
            out.append({"campaign": (r.get("campaign") or {}).get("name", ""), "adgroup": (r.get("adGroup") or {}).get("name", ""),
                        "status": p["approvalStatus"], "topics": [str(t["topic"]) for t in p.get("policyTopicEntries") or [] if t.get("topic")]})
        return out

    def daily(self, cid: str, since: str, until: str) -> list[dict]:
        rows = self.search(cid, f"""
            SELECT segments.date, metrics.cost_micros, metrics.clicks, metrics.conversions, metrics.conversions_value
            FROM customer WHERE segments.date BETWEEN '{since}' AND '{until}'""")
        out = []
        for r in rows:
            m = r.get("metrics") or {}
            out.append({"date": (r.get("segments") or {}).get("date", ""), "cost": micros(m.get("costMicros")),
                        "clk": num(m.get("clicks")), "conv": num(m.get("conversions")),
                        "sales": num(m.get("conversionsValue"))})
        return sorted(out, key=lambda x: x["date"])

    def purchase_values(self, cid: str, since: str, until: str, level: str) -> dict[str, dict]:
        """'구매'로 분류된 전환만의 건수 · 금액. level: campaign | keyword | term.
        구글 '전환'에는 회원가입 · 문의 · 장바구니 같은 다른 목표도 섞일 수 있어 따로 셉니다."""
        src = {"campaign": ("campaign", "campaign.id"),
               "keyword": ("keyword_view", "ad_group.id, ad_group_criterion.criterion_id"),
               "term": ("search_term_view", "campaign.id, search_term_view.search_term")}[level]
        rows = self.search(cid, f"""
            SELECT {src[1]}, segments.conversion_action_category, metrics.conversions, metrics.conversions_value
            FROM {src[0]}
            WHERE segments.date BETWEEN '{since}' AND '{until}'
              AND segments.conversion_action_category = 'PURCHASE'""")
        out: dict[str, dict] = {}
        for r in rows:
            m = r.get("metrics") or {}
            if level == "campaign":
                key = str((r.get("campaign") or {}).get("id", ""))
            elif level == "keyword":
                key = f"{(r.get('adGroup') or {}).get('id', '')}~{(r.get('adGroupCriterion') or {}).get('criterionId', '')}"
            else:
                key = f"{(r.get('campaign') or {}).get('id', '')}|{(r.get('searchTermView') or {}).get('searchTerm', '')}"
            a = out.setdefault(key, {"conv": 0.0, "sales": 0.0})
            a["conv"] += num(m.get("conversions"))
            a["sales"] += num(m.get("conversionsValue"))
        return out


# ───────── 모양 맞추기 (구글 응답 → 분석이 쓰는 단순한 행) ─────────
def _metrics(m: dict) -> dict:
    return {"cost": micros(m.get("costMicros")), "imp": num(m.get("impressions")), "clk": num(m.get("clicks")),
            "conv": num(m.get("conversions")), "sales": num(m.get("conversionsValue"))}


def normalize_campaign(r: dict) -> dict:
    c, b, m = r.get("campaign") or {}, r.get("campaignBudget") or {}, r.get("metrics") or {}
    troas = num((c.get("maximizeConversionValue") or {}).get("targetRoas")) or num((c.get("targetRoas") or {}).get("targetRoas"))
    tcpa = micros((c.get("targetCpa") or {}).get("targetCpaMicros")) or micros((c.get("maximizeConversions") or {}).get("targetCpaMicros"))
    return {
        "id": str(c.get("id", "")), "name": c.get("name", ""), "status": c.get("status", ""),
        "channel": c.get("advertisingChannelType", ""), "bidding": c.get("biddingStrategyType", ""),
        "portfolio": bool(c.get("biddingStrategy")), "targetRoas": troas, "targetCpa": tcpa,
        "budgetResource": b.get("resourceName", ""), "budget": micros(b.get("amountMicros")),
        "sharedBudget": bool(b.get("explicitlyShared")),
        "lostBudget": num(m.get("searchBudgetLostImpressionShare")), "impShare": num(m.get("searchImpressionShare")),
        **_metrics(m),
    }


def normalize_keyword(r: dict) -> dict:
    c, g, k, m = r.get("campaign") or {}, r.get("adGroup") or {}, r.get("adGroupCriterion") or {}, r.get("metrics") or {}
    kw = k.get("keyword") or {}
    own = micros(k.get("cpcBidMicros"))
    return {
        "campaignId": str(c.get("id", "")), "campaign": c.get("name", ""),
        "adgroupId": str(g.get("id", "")), "adgroup": g.get("name", ""),
        "criterionId": str(k.get("criterionId", "")), "text": kw.get("text", ""), "match": kw.get("matchType", ""),
        "status": k.get("status", ""), "bid": own or micros(k.get("effectiveCpcBidMicros")) or micros(g.get("cpcBidMicros")),
        "ownBid": bool(own), "qs": num((k.get("qualityInfo") or {}).get("qualityScore")),
        # 품질 점수의 세 부분: 예상 클릭률 · 광고 관련성 · 방문 페이지 경험 (BELOW_AVERAGE · AVERAGE · ABOVE_AVERAGE)
        "qsParts": {"ctr": (k.get("qualityInfo") or {}).get("searchPredictedCtr", ""),
                    "ad": (k.get("qualityInfo") or {}).get("creativeQualityScore", ""),
                    "lp": (k.get("qualityInfo") or {}).get("postClickQualityScore", "")},
        **_metrics(m),
    }


def normalize_ad(r: dict) -> dict:
    c, g, a, m = r.get("campaign") or {}, r.get("adGroup") or {}, r.get("adGroupAd") or {}, r.get("metrics") or {}
    ad = a.get("ad") or {}
    heads = ((ad.get("responsiveSearchAd") or {}).get("headlines") or [])
    return {
        "campaignId": str(c.get("id", "")), "campaign": c.get("name", ""),
        "adgroupId": str(g.get("id", "")), "adgroup": g.get("name", ""),
        "adId": str(ad.get("id", "")), "status": a.get("status", ""),
        "title": (heads[0].get("text", "") if heads and isinstance(heads[0], dict) else "") or f"광고 {ad.get('id', '')}",
        "rsa": bool(ad.get("responsiveSearchAd")),
        "headlines": [h.get("text", "") for h in heads if isinstance(h, dict) and h.get("text")],
        "descriptions": [d.get("text", "") for d in ((ad.get("responsiveSearchAd") or {}).get("descriptions") or []) if isinstance(d, dict) and d.get("text")],
        "finalUrl": next((u for u in ad.get("finalUrls") or [] if str(u).startswith("http")), ""),
        **_metrics(m),
    }


def normalize_term(r: dict) -> dict:
    c, g, t, m = r.get("campaign") or {}, r.get("adGroup") or {}, r.get("searchTermView") or {}, r.get("metrics") or {}
    return {"campaignId": str(c.get("id", "")), "campaign": c.get("name", ""),
            "adgroupId": str(g.get("id", "")), "adgroup": g.get("name", ""),
            "term": t.get("searchTerm", ""), "status": t.get("status", ""), **_metrics(m)}


def merge_rows(rows: list[dict], key) -> list[dict]:
    """기간 동안 하루씩 나뉘어 온 행을 같은 대상끼리 합침 (GAQL 은 기간을 넣으면 보통 합쳐 주지만, 세분 조건에 따라 나뉠 수 있음)."""
    out: dict[str, dict] = {}
    for r in rows:
        k = key(r)
        if k not in out:
            out[k] = dict(r)
            continue
        for f in ("cost", "imp", "clk", "conv", "sales"):
            out[k][f] += r[f]
    return list(out.values())
