"""메타(페이스북·인스타그램) 광고 API 연결.

성과(Insights) 읽기가 기본이고, 쓰기는 두 가지뿐입니다: 켜기/끄기(status)와 광고세트 하루 예산.
쓰기는 apply.py 의 안전장치를 거쳐서만 부릅니다.
표준 라이브러리 HTTP 만 씁니다. 테스트에서는 opener 로 가짜 응답을 넣습니다.

필요한 값
  META_ACCESS_TOKEN   메타 앱의 접속 토큰 (읽기 ads_read · 적용 ads_management ·
                      광고하는 페이지 표시 pages_show_list · pages_read_engagement)
  META_APP_SECRET     (선택) 앱 시크릿 — 있으면 요청마다 'appsecret_proof' 서명을 붙여 더 안전하게
  META_API_VERSION    (선택) 기본 v27.0
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = os.environ.get("META_API_VERSION", "").strip() or "v27.0"
BASE = "https://graph.facebook.com"

# 같은 구매가 여러 이름으로 잡히므로 앞에서부터 하나만 씀
PURCHASE_TYPES = ("omni_purchase", "purchase", "offsite_conversion.fb_pixel_purchase", "onsite_web_purchase")
# 상담 신청(잠재 고객 양식 · 홈페이지 신청). 'lead' 가 합계라 먼저, 없으면 양식 · 픽셀 각각
LEAD_TYPES = ("lead", "onsite_conversion.lead_grouped", "offsite_conversion.fb_pixel_lead", "onsite_conversion.lead")
# 누른 뒤의 단계 (journey.py). omni_ 는 웹 · 앱 · 가게를 합친 값이라 먼저
STEP_TYPES = {"landing": ("omni_landing_page_view", "landing_page_view"),
              "cart": ("omni_add_to_cart", "add_to_cart", "offsite_conversion.fb_pixel_add_to_cart"),
              "checkout": ("omni_initiated_checkout", "initiate_checkout", "offsite_conversion.fb_pixel_initiate_checkout")}
CLICK_WINDOW = "7d_click"     # 광고를 '누르고' 7일 안에 산 것 — 우리가 인정하는 전환
VIEW_WINDOW = "1d_view"       # 광고를 '보기만' 하고 하루 안에 산 것 — 메타 기본 집계에 섞여 있음
INSIGHT_FIELDS = ("campaign_id,campaign_name,adset_id,adset_name,ad_id,ad_name,objective,"
                  "spend,impressions,reach,frequency,inline_link_clicks,actions,action_values")

RETRY_CODES = {1, 2, 4, 17, 32, 341, 613, 80000, 80003, 80004, 80014}   # 일시 오류 · 호출 한도
TOKEN_CODES = {190, 102, 463, 467}
PERMISSION_CODES = {10, 200, 270, 272, 275, 278, 294}


class MetaAdsError(Exception):
    def __init__(self, message: str, code: int = 0, subcode: int = 0, status: int = 0):
        super().__init__(message)
        self.code, self.subcode, self.status = code, subcode, status

    @property
    def hint(self) -> str:
        """사장님이 고칠 수 있게 쉬운 말로."""
        if self.code in TOKEN_CODES:
            return "토큰이 만료됐거나 잘못됐습니다. 메타 개발자 화면에서 토큰을 새로 받아 넣어 주세요."
        if self.code in PERMISSION_CODES:
            return "이 광고 계정을 볼 권한이 없습니다. 토큰에 ads_read 권한이 있는지, 계정이 앱·비즈니스에 연결됐는지 확인하세요."
        if self.code == 100:
            return "요청 값이 맞지 않습니다. 광고 계정 번호(act_ 뒤 숫자)가 맞는지 확인하세요."
        if self.code in RETRY_CODES:
            return "메타 호출 한도에 걸렸습니다. 잠시 뒤 다시 실행하세요."
        return "메타 응답 오류입니다. 잠시 뒤 다시 실행해 보세요."


def account_path(account_id: str) -> str:
    acct = str(account_id).strip()
    return acct if acct.startswith("act_") else f"act_{acct}"


class MetaAds:
    def __init__(self, token: str, *, app_secret: str = "", version: str = VERSION,
                 opener=None, sleep=time.sleep, retries: int = 4):
        if not token:
            raise MetaAdsError("META_ACCESS_TOKEN 이 비어 있습니다.")
        self.token, self.app_secret, self.version = token, app_secret, version
        self.opener, self.sleep, self.retries = opener, sleep, retries

    @classmethod
    def from_env(cls, env=os.environ, **kw) -> "MetaAds":
        return cls(env.get("META_ACCESS_TOKEN", "").strip(), app_secret=env.get("META_APP_SECRET", "").strip(), **kw)

    # ───── 기본 호출 ─────
    def _auth(self) -> dict:
        """토큰은 주소가 아니라 머리말(Authorization)로 보냄 — 주소는 로그 · 오류 메시지에 남기 쉬워서.
        여기엔 서명(appsecret_proof)만."""
        p = {}
        if self.app_secret:
            p["appsecret_proof"] = hmac.new(self.app_secret.encode(), self.token.encode(), hashlib.sha256).hexdigest()
        return p

    def _open(self, url: str, data: dict | None = None) -> dict:
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body, method="POST" if body is not None else "GET",
                                     headers={"Accept": "application/json",
                                              "Authorization": f"Bearer {self.token}"})
        try:
            with (self.opener or urllib.request.urlopen)(req, timeout=90) as r:
                raw = r.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read().decode("utf-8")).get("error", {})
            except (ValueError, AttributeError):
                err = {}
            # 메시지에 토큰이 섞일 일은 없지만, 로그가 공개될 수 있어 길이만 제한
            raise MetaAdsError(str(err.get("message", f"HTTP {e.code}"))[:200], int(err.get("code", 0) or 0),
                               int(err.get("error_subcode", 0) or 0), e.code) from None

    def _call(self, url: str, data: dict | None = None) -> dict:
        for attempt in range(self.retries + 1):
            try:
                res = self._open(url, data)
            except MetaAdsError as e:
                if e.code in RETRY_CODES and attempt < self.retries:
                    self.sleep(min(60, 5 * 2 ** attempt))
                    continue
                raise
            if isinstance(res, dict) and res.get("error"):
                err = res["error"]
                raise MetaAdsError(str(err.get("message", ""))[:200], int(err.get("code", 0) or 0))
            return res
        raise MetaAdsError("재시도 횟수 초과")   # 도달하지 않음

    def get(self, path: str, params: dict | None = None) -> dict:
        q = {**(params or {}), **self._auth()}
        return self._call(f"{BASE}/{self.version}/{path.lstrip('/')}?" + urllib.parse.urlencode(q))

    def post(self, path: str, data: dict) -> dict:
        """쓰기. 토큰은 머리말로, 서명은 본문에."""
        return self._call(f"{BASE}/{self.version}/{path.lstrip('/')}", {**data, **self._auth()})

    def objects(self, account_id: str, ids: list[str], fields: str) -> dict:
        """캠페인 · 광고세트 · 광고 여러 개의 현재 상태를 한 번에. {id: 객체}
        (v26 부터 ?ids= 묶음 조회가 막혀, 광고 계정 아래 목록을 id 로 걸러 받음)"""
        out: dict = {}
        ids = [str(i) for i in dict.fromkeys(ids) if i]
        for edge in ("campaigns", "adsets", "ads"):
            for k in range(0, len(ids), 50):
                flt = json.dumps([{"field": "id", "operator": "IN", "value": ids[k:k + 50]}])
                for o in self.pages(f"{account_path(account_id)}/{edge}",
                                    {"fields": fields + (",learning_stage_info" if edge == "adsets" else ""),     # 학습 상태는 광고세트에만 있음
                                     "filtering": flt, "limit": 200}):
                    out[o["id"]] = o
        return out

    def set_status(self, obj_id: str, status: str) -> dict:
        if status not in ("ACTIVE", "PAUSED"):
            raise MetaAdsError(f"허용하지 않는 상태: {status}")
        return self.post(obj_id, {"status": status})

    def set_daily_budget(self, obj_id: str, amount: int) -> dict:
        """하루 예산 (계정 통화의 최소 단위 · 원화는 원 그대로)."""
        return self.post(obj_id, {"daily_budget": str(int(amount))})

    def pages(self, path: str, params: dict | None = None, max_pages: int = 200):
        res = self.get(path, params)
        for _ in range(max_pages):
            yield from res.get("data", [])
            nxt = (res.get("paging") or {}).get("next")
            if not nxt:
                return
            res = self._call(nxt)     # 다음 쪽도 머리말로 토큰을 보냄

    # ───── 계정 ─────
    def me(self) -> dict:
        return self.get("me", {"fields": "id,name"})

    def ad_accounts(self) -> list[dict]:
        """최근 28일에 광고비를 썼는지(active)도 함께. 성과를 못 읽는 계정이 섞이면 목록만 받음."""
        base = "id,name,account_status,currency"
        try:
            rows = list(self.pages("me/adaccounts", {"fields": base + ",insights.date_preset(last_28d){spend}", "limit": 100}))
        except MetaAdsError as e:
            if e.code in TOKEN_CODES:
                raise
            return list(self.pages("me/adaccounts", {"fields": base, "limit": 200}))
        for r in rows:
            got = (r.pop("insights", None) or {}).get("data") or []
            r["active"] = any(float(x.get("spend") or 0) > 0 for x in got)
        return rows

    def account(self, account_id: str) -> dict:
        return self.get(account_path(account_id),
                        {"fields": "id,name,account_status,currency,timezone_name,amount_spent,spend_cap,min_daily_budget"})

    # ───── 페이지 ─────
    def managed_pages(self) -> list[dict]:
        """직원 토큰으로 맡고 있는 페이스북 페이지 목록 (pages_show_list).
        고객 광고 계정이 어느 페이지로 광고하는지 짝지어 보여 주는 데만 씁니다."""
        return list(self.pages("me/accounts", {"fields": "id,name", "limit": 100}))

    def promoted_pages(self, account_id: str) -> list[dict]:
        """이 광고 계정이 광고를 내는 페이지 (광고 계정 정보 · ads_read)."""
        return list(self.pages(f"{account_path(account_id)}/promote_pages", {"fields": "id,name", "limit": 50}))

    def page_info(self, page_id: str) -> dict:
        """페이지 이름 · 팔로워 수 · 주소 (pages_read_engagement). 리포트 머리의 '광고하는 페이지'에 표시.
        게시물 · 댓글 · 사람 정보는 읽지 않습니다."""
        return self.get(str(page_id), {"fields": "id,name,followers_count,fan_count,link"})

    # ───── 성과 ─────
    def _insights(self, account_id: str, params: dict) -> list[dict]:
        base = {"level": "ad", "fields": INSIGHT_FIELDS, "limit": 500,
                "action_attribution_windows": json.dumps([CLICK_WINDOW, VIEW_WINDOW])}
        return list(self.pages(f"{account_path(account_id)}/insights", {**base, **params}))

    def daily_ad_rows(self, account_id: str, since: str, until: str) -> list[dict]:
        """광고(소재)별 · 하루별 성과."""
        raw = self._insights(account_id, {"time_increment": 1,
                                          "time_range": json.dumps({"since": since, "until": until})})
        return [normalize(r) for r in raw]

    def daily_spend(self, account_id: str, since: str, until: str) -> dict[str, float]:
        """계정 전체의 하루 광고비 {날짜: 금액}. 광고가 안 나간 날은 메타가 아예 빼고 줌."""
        raw = self.pages(f"{account_path(account_id)}/insights", {"level": "account", "fields": "spend", "time_increment": 1, "limit": 200,
                                                                  "time_range": json.dumps({"since": since, "until": until})})
        return {str(r.get("date_start", "")): _num(r.get("spend")) for r in raw}

    def window_ad_rows(self, account_id: str, since: str, until: str) -> list[dict]:
        """광고별로 기간 전체를 합친 성과 (도달·빈도는 날짜별로 더할 수 없어 따로 받음)."""
        raw = self._insights(account_id, {"time_range": json.dumps({"since": since, "until": until})})
        return [normalize(r) for r in raw]


    # ───── 전문가 진단용 (읽기만) ─────
    def adset_states(self, account_id: str) -> list[dict]:
        """광고세트마다 학습 상태 (LEARNING 학습 중 · SUCCESS 끝남 · FAIL 결과가 모자람)."""
        return list(self.pages(f"{account_path(account_id)}/adsets", {
            "fields": "id,name,effective_status,optimization_goal,learning_stage_info", "limit": 200,
            "effective_status": json.dumps(["ACTIVE"])}))

    def blocked_ads(self, account_id: str, states) -> list[dict]:
        """거절 · 문제 · 검토 중인 광고와 메타가 적어 준 이유 (blocked.py)."""
        return list(self.pages(f"{account_path(account_id)}/ads", {
            "fields": "id,name,status,effective_status,updated_time,ad_review_feedback,issues_info", "limit": 100,
            "effective_status": json.dumps(list(states))}))

    def pixels(self, account_id: str) -> list[dict]:
        """이 계정이 쓰는 픽셀과 마지막으로 신호를 받은 때."""
        return list(self.pages(f"{account_path(account_id)}/adspixels", {"fields": "id,name,last_fired_time", "limit": 50}))

    def ad_rankings(self, account_id: str, since: str, until: str) -> list[dict]:
        """소재마다 품질 · 반응 · 전환 등급 (경쟁 광고와 견준 값). 노출이 적으면 UNKNOWN."""
        return list(self.pages(f"{account_path(account_id)}/insights", {
            "level": "ad", "fields": "ad_id,impressions,quality_ranking,engagement_rate_ranking,conversion_rate_ranking",
            "time_range": json.dumps({"since": since, "until": until}), "limit": 500}))

    def creative_views(self, account_id: str, since: str, until: str) -> list[dict]:
        """소재마다 영상을 얼마나 봤는지 (creatives.py). 영상이 아니면 영상 칸이 비어 옴."""
        return list(self.pages(f"{account_path(account_id)}/insights", {
            "level": "ad", "fields": "ad_id,impressions,inline_link_clicks,actions,video_thruplay_watched_actions",
            "time_range": json.dumps({"since": since, "until": until}), "limit": 500}))

    def creative_kinds(self, account_id: str, ids: list[str]) -> list[dict]:
        """소재의 모양(사진 · 영상 · 여러 장)과 만든 날."""
        if not ids:
            return []
        return list(self.pages(f"{account_path(account_id)}/ads", {
            "fields": "id,created_time,creative{object_type,video_id,object_story_spec,asset_feed_spec}", "limit": 50,
            "filtering": json.dumps([{"field": "id", "operator": "IN", "value": ids}])}))

    def segment_rows(self, account_id: str, since: str, until: str, breakdowns: str) -> list[dict]:
        """캠페인별로 노출 위치 또는 나이 · 성별로 나눈 합계. 묶음 통계라 개인 정보는 없음."""
        keys = breakdowns.split(",")
        raw = self._insights(account_id, {"level": "campaign", "breakdowns": breakdowns,
                                          "fields": "campaign_id,campaign_name,objective,spend,impressions,inline_link_clicks,actions,action_values",
                                          "time_range": json.dumps({"since": since, "until": until})})
        return [{**normalize(r), **{k: r.get(k, "") for k in keys}} for r in raw]

    def object_window(self, obj_id: str, since: str, until: str, basis: str = "click") -> dict:
        """광고세트 · 소재 하나의 기간 합계 {cost, sales, conv, clk, leads, objective} (적용 효과 재기용)."""
        raw = list(self.pages(f"{obj_id}/insights", {
            "fields": "spend,inline_link_clicks,actions,action_values,objective",
            "time_range": json.dumps({"since": since, "until": until}),
            "action_attribution_windows": json.dumps([CLICK_WINDOW, VIEW_WINDOW])}))
        out = {"cost": 0.0, "sales": 0.0, "conv": 0.0, "clk": 0.0, "leads": 0.0, "objective": ""}
        for r in raw:
            n = normalize(r)
            out["cost"] += n["spend"]
            out["clk"] += n["link_clk"]
            out["sales"] += n["value_click"] + (n["value_view"] if basis == "all" else 0)
            out["conv"] += n["conv_click"] + (n["conv_view"] if basis == "all" else 0)
            out["leads"] += n["lead_click"] + (n["lead_view"] if basis == "all" else 0)
            out["objective"] = n["objective"] or out["objective"]
        return out


# ───── 응답 정리 ─────
def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def split_windows(actions: list[dict] | None, types: tuple = PURCHASE_TYPES) -> tuple[float, float]:
    """구매(또는 types) 항목에서 (클릭 후 7일, 조회 후 1일) 값을 꺼냅니다."""
    by = {a.get("action_type"): a for a in actions or []}
    for t in types:
        if t in by:
            a = by[t]
            click = _num(a.get(CLICK_WINDOW))
            view = _num(a.get(VIEW_WINDOW))
            if not click and not view:          # 기간창을 안 준 응답 — 전부 클릭 전환으로 봄
                click = _num(a.get("value"))
            return click, view
    return 0.0, 0.0


def normalize(r: dict) -> dict:
    conv_c, conv_v = split_windows(r.get("actions"))
    val_c, val_v = split_windows(r.get("action_values"))
    lead_c, lead_v = split_windows(r.get("actions"), LEAD_TYPES)
    return {
        "date": r.get("date_start", ""),
        "campaign_id": r.get("campaign_id", ""), "campaign": r.get("campaign_name", ""),
        "adset_id": r.get("adset_id", ""), "adset": r.get("adset_name", ""),
        "ad_id": r.get("ad_id", ""), "ad": r.get("ad_name", ""), "objective": r.get("objective", ""),
        "spend": _num(r.get("spend")), "imp": _num(r.get("impressions")), "reach": _num(r.get("reach")),
        "freq": _num(r.get("frequency")), "link_clk": _num(r.get("inline_link_clicks")),
        "conv_click": conv_c, "conv_view": conv_v, "value_click": val_c, "value_view": val_v,
        "lead_click": lead_c, "lead_view": lead_v,
        **{k: split_windows(r.get("actions"), t)[0] for k, t in STEP_TYPES.items()},
    }
