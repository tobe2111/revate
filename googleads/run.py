"""구글 광고 AI 리포트 실행.

  python googleads/run.py demo                         가상 데이터로 리포트 만들기 (구글 연결 없이)
  python googleads/run.py demo --push --account 123-456-7890
                                                       가상 리포트를 홈페이지에 올려 승인 화면을 미리 보기
                                                       (가상 리포트의 제안은 홈페이지가 적용하지 않음)
  python googleads/run.py check                        구글 연결 점검 (아무것도 바꾸지 않음)
  python googleads/run.py report --account 123-456-7890  한 계정을 분석해 파일로 저장
  python googleads/run.py sync                         홈페이지에 등록된 모든 구글 계정을 분석해 올림 (매일 아침)

광고는 바꾸지 않습니다. 제안은 홈페이지 운영사 화면(/super/gads)에 '승인 대기'로 올라가고,
운영사가 '전 → 후'를 보고 확인을 눌러야 구글 광고에 반영됩니다.

환경 변수
  GOOGLE_ADS_*         google_api.py 설명 참고. 없으면 홈페이지 운영사 콘솔 '열쇠 칸'에 넣은 값을 받아 씀
  DASHBOARD_URL        유어팀 홈페이지 주소 (sync · --push)
  DASHBOARD_TOKEN      운영사 콘솔 → 광고 리포트에서 발급한 연동 키

GitHub 실행 기록은 공개될 수 있어, CI(GITHUB_ACTIONS)에서는 계정 이름 · 금액을 로그에 쓰지 않고 개수만 적습니다.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "naverads"))

from analyze import Settings                                    # noqa: E402
from analyze_google import analyze, conversion_check              # noqa: E402
from google_api import HINTS, GoogleAds, GoogleAdsError, dashed, digits  # noqa: E402
import demo as demo_data                                        # noqa: E402
import effects                                                  # noqa: E402
import month_google                                             # noqa: E402
from plan_google import build_plan
from places import NO_KEYWORD, add_landing, add_places            # noqa: E402
from report import ai_comment, build_html, rule_comment         # noqa: E402

PERIOD_DAYS = 28
CI = bool(os.environ.get("GITHUB_ACTIONS"))
KEY_NAMES = ("GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN",
             "GOOGLE_ADS_LOGIN_CUSTOMER_ID", "GOOGLE_ADS_DEVELOPER_TOKEN")
NEED = KEY_NAMES[:3]           # 개발자 토큰은 2026-09 에 없어져 선택, 관리자 계정 번호도 선택


def summary(line: str) -> None:
    """화면과 GitHub 실행 요약(Summary)에 함께 적기."""
    print(line, flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n\n")


ALERT_NAMES = {"spike": "광고비 급증", "stopped": "광고 멈춤"}


def alert_line(al: dict) -> str:
    """이상 신호 한 줄. GitHub 실행 기록은 공개라 종류만 (배수 · 날짜 수 · 금액은 홈페이지 화면과 메일에서)."""
    return f"🚨 이상 신호: {ALERT_NAMES.get(al.get('type', ''), '확인 필요')}" if CI else f"🚨 {al.get('title', '')}"


def hint(e: GoogleAdsError) -> str:
    """고칠 방법. 모르는 오류는 구글이 보낸 말에 계정 번호 · 이름이 섞일 수 있어 공개 기록에는 남기지 않음."""
    return e.hint if not CI or e.hint in HINTS.values() else "구글 광고 API 오류 (내 컴퓨터에서 돌리면 자세한 말이 나옵니다)"


def periods(today: dt.date) -> tuple[dt.date, dt.date]:
    until = today - dt.timedelta(days=1)         # 오늘 치는 아직 집계 중
    return until - dt.timedelta(days=PERIOD_DAYS - 1), until


class Dashboard:
    """유어팀 홈페이지의 광고 연동 API (/ads/api/gads/…)."""

    def __init__(self, url: str, token: str, opener=None):
        self.url, self.token = url.rstrip("/"), token
        self._open = opener or urllib.request.urlopen

    @classmethod
    def from_env(cls) -> "Dashboard | None":
        url, token = os.environ.get("DASHBOARD_URL", "").strip(), os.environ.get("DASHBOARD_TOKEN", "").strip()
        return cls(url, token) if url and token else None

    def call(self, method: str, path: str, body=None):
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json", "User-Agent": "ads-report-bot"})
        for attempt in range(3):
            try:
                with self._open(req, timeout=60) as r:
                    raw = r.read().decode()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code >= 500 and attempt < 2:
                    time.sleep(3)
                    continue
                raise RuntimeError(f"홈페이지 {method} → HTTP {e.code}" + (" (연동 키를 확인하세요)" if e.code == 401 else "")) from None
            except urllib.error.URLError:
                if attempt < 2:
                    time.sleep(3)
                    continue
                raise

    def accounts(self) -> list[dict]:
        return (self.call("GET", "/ads/api/gads/accounts") or {}).get("accounts", [])

    def credentials(self) -> dict:
        return self.call("GET", "/ads/api/gads/credentials") or {}

    def actions(self, cid: str) -> list[dict]:
        return (self.call("GET", f"/ads/api/gads/actions/{digits(cid)}") or {}).get("actions", [])

    def put_report(self, cid: str, report: dict) -> dict:
        return self.call("PUT", f"/ads/api/gads/reports/{digits(cid)}", report) or {}

    def put_fail(self, cid: str, why: str, code: str) -> dict:
        """오늘 분석하지 못한 까닭: 운영사 콘솔과 아침 점검 메일에 계정 이름과 함께 보임 (공개 로그에는 안 남김)."""
        return self.call("PUT", f"/ads/api/gads/reports/{digits(cid)}/fail", {"why": why, "code": code}) or {}

    def put_monthly(self, cid: str, ym: str, m: dict) -> dict:
        return self.call("PUT", f"/ads/api/gads/reports/{digits(cid)}/monthly/{ym}", m) or {}


FAIL_WHY = {"USER_PERMISSION_DENIED": "key", "CUSTOMER_NOT_ENABLED": "off", "NOT_ADS_USER": "login", "invalid_grant": "login",
            "invalid_client": "login", "UNAUTHENTICATED": "login", "RESOURCE_EXHAUSTED": "busy"}


def tell_fail(dash, cid: str, e: Exception) -> None:
    """실패한 까닭을 홈페이지에 남김. 못 남겨도 다른 계정 분석은 그대로."""
    code = str(getattr(e, "code", "") or type(e).__name__)
    status = int(getattr(e, "status", 0) or 0)
    busy = status == 429 or status >= 500 or isinstance(e, (TimeoutError, urllib.error.URLError))
    try:
        dash.put_fail(cid, FAIL_WHY.get(code) or ("busy" if busy else "other"), code)
    except Exception:      # noqa: BLE001
        pass


def google_from(dash: Dashboard | None) -> GoogleAds:
    """GitHub Secret 에 열쇠가 있으면 그것, 없으면 홈페이지 운영사 콘솔 '열쇠 칸'의 값."""
    env = {k: os.environ.get(k, "") for k in KEY_NAMES}
    if not all(env[k].strip() for k in NEED) and dash:
        try:
            got = dash.credentials()
            for k in KEY_NAMES:
                if not env[k].strip() and got.get(k):
                    env[k] = str(got[k])
        except Exception as e:      # noqa: BLE001
            summary(f"⚠️ 홈페이지에서 구글 열쇠를 받지 못했습니다 ({type(e).__name__})")
    return GoogleAds.from_env(env)


def settings_of(a: dict | None, args=None) -> Settings:
    d = dict(a or {})
    if args is not None:
        d.setdefault("margin", args.margin)
        d.setdefault("minClicks", args.min_clicks)
        if args.no_vat:
            d["vat"] = False
    return Settings.from_dict(d)


SETUP_DAYS = 3        # 세팅안을 요청한 뒤 이만큼은 매일 새로 만듦 (그 뒤엔 캠페인이 없는 계정만)


def setup_due(brief, camps: list[dict], today: dt.date) -> bool:
    """세팅안을 만들 때인지: 업종이 적혀 있고, 요청한 지 며칠 안 됐거나 돌고 있는 캠페인이 없을 때."""
    if not isinstance(brief, dict) or not str(brief.get("business", "")).strip():
        return False
    if not any(c.get("cost", 0) > 0 or c.get("status") == "ENABLED" for c in camps):
        return True
    try:
        at = dt.date.fromisoformat(str(brief.get("at", ""))[:10])
    except ValueError:
        return False
    return (today - at).days <= SETUP_DAYS


MARGIN_LOW, MARGIN_HIGH = 15.0, 60.0      # 마진율을 모를 때 빠듯하게 · 후하게 잡아 보는 값
GROW_OPS = {"bid_up", "budget_up", "troas_down", "add_keyword"}


def analyze_safe(camps, kws, terms, daily, s: Settings, **kw) -> dict:
    """마진율을 고객에게 확인하지 않은 계정은 15% 로 잡아도 60% 로 잡아도 결론이 같은 제안만 올립니다.
    (같은 캠페인이 60% 면 '예산 올림', 15% 면 '예산 줄임'이 되기도 해서, 25% 가정만 믿고 바꾸지 않게)"""
    def run(st):
        a, k = copy.deepcopy((camps, kws, terms, daily)), copy.deepcopy(kw)
        return analyze(*a, st, **k)
    rep = run(s)
    rep["settings"]["marginConfirmed"] = s.margin_confirmed
    if s.margin_confirmed or rep["mode"] != "profit":
        return rep
    low, high = ({p["id"]: p for p in run(replace(s, margin=m))["proposals"]} for m in (MARGIN_LOW, MARGIN_HIGH))
    keep = []
    for p in rep["proposals"]:
        a, b = low.get(p["id"]), high.get(p["id"])
        if a and b and a["op"] == b["op"] == p["op"]:
            # 늘리는 일은 빠듯한 마진으로, 줄이는 일은 후한 마진으로 계산한 값(덜 바꾸는 쪽)을 씀
            keep.append(a if p["op"] in GROW_OPS else b)
    rep["marginHeld"] = len(rep["proposals"]) - len(keep)
    rep["proposals"] = keep
    return rep


def build(api: GoogleAds, cid: str, s: Settings, today: dt.date, brand_terms=None, actions=None, past=None, margin_rules=None, setup=None) -> dict:
    since, until = periods(today)
    a, b = since.isoformat(), until.isoformat()
    info = api.account(cid)
    camps = api.campaigns(cid, a, b)
    kws = api.keywords(cid, a, b)
    terms = api.search_terms(cid, a, b)
    daily = api.daily(cid, a, b)
    purchase = None
    if s.conv_basis != "all":
        try:
            purchase = {lvl: api.purchase_values(cid, a, b, lvl) for lvl in ("campaign", "keyword", "term")}
        except GoogleAdsError as e:      # 구매 분류를 못 읽으면 구글 '전환' 그대로
            summary(f"⚠️ 구매 전환만 따로 읽지 못해 전체 전환으로 계산합니다 ({e.code})")
    history = keyword_history(api, cid, since, purchase is not None)
    try:
        weekdays = api.weekdays(cid, a, b)
    except GoogleAdsError as e:
        weekdays = None
        summary(f"⚠️ 요일별 성과를 읽지 못해 요일 입찰 제안은 건너뜁니다 ({e.code})")
    try:
        devices = api.devices(cid, a, b)
    except GoogleAdsError as e:
        devices = None
        summary(f"⚠️ 기기별 성과를 읽지 못해 기기 입찰 제안은 건너뜁니다 ({e.code})")
    try:
        hours = api.hours(cid, a, b)
    except GoogleAdsError as e:
        hours = None
        summary(f"⚠️ 시간대별 성과를 읽지 못해 예산 소진 시각은 건너뜁니다 ({e.code})")
    try:
        ads = api.ads(cid, a, b)
    except GoogleAdsError as e:
        ads = None
        summary(f"⚠️ 광고 문구별 성과를 읽지 못해 문구 제안은 건너뜁니다 ({e.code})")
    try:
        status = api.campaign_status(cid)
    except GoogleAdsError as e:
        status = None
        summary(f"⚠️ 캠페인 상태를 읽지 못해 멈춘 까닭은 건너뜁니다 ({e.code})")
    rep = analyze_safe(camps, kws, terms, daily, s, status=status, since=a, until=b, days=PERIOD_DAYS, account=info, history=history, weekdays=weekdays, devices=devices, ads=ads, effects=past, hours=hours, margin_rules=margin_rules,
                  purchase=purchase, brand_terms=brand_terms, actions=actions, today=today)
    try:
        conv = conversion_check(api.conversion_setup(cid))
        if conv:
            rep["conversionSetup"] = conv
    except GoogleAdsError as e:
        summary(f"⚠️ 전환 설정을 읽지 못해 구매 추적 점검은 건너뜁니다 ({e.code})")
    places = None
    if any(c.get("channel") in NO_KEYWORD for c in rep["campaigns"]):
        try:
            places = api.places(cid, a, b)
        except GoogleAdsError as e:
            summary(f"⚠️ 광고가 나간 곳을 읽지 못해 건너뜁니다 ({e.code})")
    add_places(rep, places, devices)
    add_landing(rep, ads)
    if ads:
        add_copy(rep, ads, kws, terms, actions, today)
    if setup_due(setup, camps, today):
        try:
            from setup_google import build_setup
            plan = build_setup(api, cid, setup, {k["text"].replace(" ", "").lower() for k in kws})
            if plan:
                rep["setupPlan"] = plan
        except GoogleAdsError as e:     # 키워드 도구는 '기본 접근' 이상 개발자 토큰이 있어야 함
            rep.setdefault("diagnostics", []).append(f"세팅안 실패: {e.code}")
            summary(f"⚠️ 세팅안을 만들지 못했습니다 ({e.code}) → {hint(e)}")
    for key, what, read in (("ends", "캠페인 종료일", api.campaign_ends), ("policy", "광고 제한 이유", api.ad_policy)):
        try:
            rep[key] = read(cid)
        except GoogleAdsError as e:
            summary(f"⚠️ {what}을 읽지 못해 건너뜁니다 ({e.code})")
    return finish(rep, today)


COPY_GAP_DAYS = 14       # 새 문구를 넣은 광고그룹은 이만큼 쉼 (구글이 새 문구를 배우는 기간)


def add_copy(rep: dict, ads, kws, terms, actions, today: dt.date, ask=None) -> None:
    """약한 광고그룹에 새 광고 문구 제안(add_ad)을 더함. AI 가 없거나 실패하면 조용히 건너뜀."""
    from copy_google import suggest
    since = (today - dt.timedelta(days=COPY_GAP_DAYS)).isoformat()
    resting = {str((a.get("target") or {}).get("adgroupId", "")) for a in actions or []
               if a.get("op") == "add_ad" and str(a.get("doneAt", ""))[:10] >= since}
    try:
        got = suggest(rep, ads, kws, terms, **({"ask": ask} if ask else {}))
    except Exception as e:      # noqa: BLE001
        summary(f"⚠️ 광고 문구 제안을 만들지 못했습니다 ({type(e).__name__})")
        return
    rep["proposals"].extend(p for p in got if p["target"]["adgroupId"] not in resting)


def keyword_history(api: GoogleAds, cid: str, since: dt.date, purchase: bool) -> dict:
    """판정 기간 바로 앞 4주의 키워드별 클릭 · 매출 (통계 보정에 반쯤 보탬). 못 읽으면 빈 값."""
    hb = since - dt.timedelta(days=1)
    ha = hb - dt.timedelta(days=PERIOD_DAYS - 1)
    try:
        rows = api.keywords(cid, ha.isoformat(), hb.isoformat())
        pv = api.purchase_values(cid, ha.isoformat(), hb.isoformat(), "keyword") if purchase else None
    except GoogleAdsError as e:
        summary(f"⚠️ 지난 기간 키워드 성과를 읽지 못해 이번 기간만으로 판단합니다 ({e.code})")
        return {}
    out = {}
    for r in rows:
        key = f"{r['adgroupId']}~{r['criterionId']}"
        sales = (pv.get(key) or {}).get("sales", 0.0) if pv is not None else r["sales"]
        if r["clk"] > 0:
            out[key] = {"clk": r["clk"], "sales": sales}
    return out


def measure_effects(api: GoogleAds, acts: list[dict], cid: str, s: Settings) -> list[dict] | None:
    """승인해 반영한 변경의 앞뒤 성과(effects.py). 못 재면 None (리포트는 그대로 올린다)."""
    try:
        if not acts:
            return None
        return effects.measure(api, cid, acts, s, dt.date.today(), purchase=s.conv_basis != "all")
    except Exception as e:      # noqa: BLE001
        summary(f"⚠️ 적용 효과를 재지 못했습니다 ({type(e).__name__})")
        return None


def add_effects(rep: dict, eff: list[dict] | None) -> None:
    if eff is not None:
        rep["effects"] = eff
        rep["effectsSummary"] = effects.summarize(eff)


def finish(rep: dict, today: dt.date | None = None) -> dict:
    rep["plan"] = build_plan(rep, today or dt.date.today())
    text = ai_comment(rep)
    rep["comment"] = text.splitlines() if text else rule_comment(rep)
    rep["aiComment"] = bool(text)
    rep["generatedAt"] = dt.datetime.now(dt.timezone.utc).isoformat()
    return rep


def save(rep: dict, out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    page = out / "report.html"
    page.write_text(build_html(rep, rep["comment"], rep.get("aiComment", False)), encoding="utf-8")
    return page


def demo_report(args) -> dict:
    g = demo_data.generate(until=dt.date.today() - dt.timedelta(days=1))
    rep = analyze_safe(g["campaigns"], g["keywords"], g["terms"], g["daily"], settings_of(None, args),
                  since=g["since"], until=g["until"], days=g["days"], account=g["account"], purchase=g["purchase"], weekdays=g["weekdays"], devices=g["devices"], ads=g["ads"], hours=g["hours"])
    rep["effects"] = demo_data.effects(dt.date.today())
    rep["effectsSummary"] = effects.summarize(rep["effects"])
    from setup_google import build_setup
    rep["setupPlan"] = build_setup(demo_data.SetupIdeas(), "0", demo_data.SETUP_BRIEF)
    rep["conversionSetup"] = conversion_check(demo_data.CONVERSION_SETUP)
    add_copy(rep, g["ads"], g["keywords"], g["terms"], [], dt.date.today(), ask=demo_data.copy_ask)
    return finish(rep)


def cmd_demo(args) -> int:
    rep = demo_report(args)
    page = save(rep, Path(args.out))
    summary(f"✅ 가상 데이터 리포트 완료: 캠페인 {len(rep['campaigns'])}개 · 키워드 {len(rep['keywords'])}개 · "
            f"승인 대기 제안 {len(rep['proposals'])}건 · AI 코멘트 {'사용' if rep['aiComment'] else '없음(기본 요약)'}")
    summary(f"   결과 파일: {page}")
    if args.push:
        dash = Dashboard.from_env()
        if not dash:
            summary("❌ 홈페이지에 올리려면 DASHBOARD_URL · DASHBOARD_TOKEN 이 필요합니다.")
            return 1
        acct = digits(args.account or "")
        if len(acct) != 10:
            summary("❌ --account 에 홈페이지에 등록한 구글 고객 ID(예: 123-456-7890)를 넣어 주세요.")
            return 1
        rep["account"]["id"] = dashed(acct)
        res = dash.put_report(acct, rep)
        summary("✅ 홈페이지에 가상 리포트를 올렸습니다. 운영사 콘솔 → 구글 광고에서 승인 화면을 볼 수 있습니다."
                if res.get("ok") else f"❌ 올리기 실패: {res.get('error', '알 수 없음')}")
    return 0


def probes(api: GoogleAds, cid: str, since: str, until: str) -> list[tuple[str, object]]:
    """분석이 쓰는 질문을 하나씩. (이름, 부르는 함수)."""
    return [
        ("키워드 성과", lambda: api.keywords(cid, since, until)),
        ("실제 검색어", lambda: api.search_terms(cid, since, until)),
        ("캠페인 상태", lambda: api.campaign_status(cid)),
        ("캠페인 종료일", lambda: api.campaign_ends(cid)),
        ("광고 제한 이유", lambda: api.ad_policy(cid)),
        ("날짜별 합계", lambda: api.daily(cid, since, until)),
        ("요일별 성과", lambda: api.weekdays(cid, since, until)),
        ("나간 곳별 성과", lambda: api.places(cid, since, until)),
        ("기기별 성과", lambda: api.devices(cid, since, until)),
        ("광고 문구별 성과", lambda: api.ads(cid, since, until)),
        ("시간대별 성과", lambda: api.hours(cid, since, until)),
        ("구매 전환만 (캠페인)", lambda: api.purchase_values(cid, since, until, "campaign")),
        ("구매 전환만 (키워드)", lambda: api.purchase_values(cid, since, until, "keyword")),
        ("구매 전환만 (검색어)", lambda: api.purchase_values(cid, since, until, "term")),
        ("전환 설정 (구매 추적 점검)", lambda: api.conversion_setup(cid)),
        ("계정 합계 (효과 시장 보정)", lambda: effects._sum(api, cid, "customer", "", since, until, True)),
    ]


def dry_run(api: GoogleAds, cid: str) -> bool:
    """실제 계정에서 '보기만': 질문이 모두 통하는지, 분석하면 어떤 제안이 몇 건 나오는지. 구글 · 홈페이지에 아무것도 쓰지 않음."""
    today = dt.date.today()
    since, until = (today - dt.timedelta(days=7)).isoformat(), (today - dt.timedelta(days=1)).isoformat()
    ok = True
    for name, fn in probes(api, cid, since, until):
        try:
            got = fn()
            n = len(got) if isinstance(got, (list, dict)) else 1
            summary(f"  ✅ {name}: {n}줄")
        except GoogleAdsError as e:
            ok = False
            summary(f"  ❌ {name} 실패 ({e.code}) → {hint(e)}")
        except Exception as e:      # noqa: BLE001
            ok = False
            summary(f"  ❌ {name} 실패 ({type(e).__name__})")
    try:
        rep = build(api, cid, settings_of(None), today)
        by: dict[str, int] = {}
        for p in rep["proposals"]:
            by[p["label"]] = by.get(p["label"], 0) + 1
        summary(f"  ✅ 시험 분석: 제안 {len(rep['proposals'])}건" + (" (" + ", ".join(f"{k} {v}" for k, v in by.items()) + ")" if by else "")
                + " · 아무것도 바꾸지 않았습니다")
        for al in rep.get("alerts", []):
            summary("     " + alert_line(al))
        if CI:      # 안내 제목에는 금액 · 개수가 들어 있음
            summary(f"     · 안내 {len(rep.get('insights', []))}개")
        else:
            for i in rep.get("insights", [])[:5]:
                summary(f"     · {i.get('title', '')}")
    except Exception as e:      # noqa: BLE001
        ok = False
        summary(f"  ❌ 시험 분석 실패 ({type(e).__name__}" + ("" if CI else f": {str(e)[:120]}") + ")")
    return ok


def cmd_check(args) -> int:
    dash = Dashboard.from_env()
    api = google_from(dash)
    miss = api.missing()
    if miss:
        summary("❌ 구글 열쇠가 없습니다: " + ", ".join(miss) + " → googleads/README.md 의 '처음 설정'을 따라 넣어 주세요.")
        return 1
    try:
        api.access_token()
        summary("✅ 구글 로그인(갱신 토큰) 정상")
    except GoogleAdsError as e:
        summary(f"❌ 구글 로그인 실패 ({e.code}) → {hint(e)}")
        return 1
    ok = True
    try:
        acc = api.accessible()
        summary(f"✅ 이 로그인으로 바로 볼 수 있는 계정: {len(acc)}개")
    except GoogleAdsError as e:
        summary(f"❌ 계정 목록 실패 ({e.code}) → {hint(e)}")
        return 1
    if api.login_customer_id:
        try:
            kids = api.child_accounts()
            tests = sum(1 for k in kids if k["test"])
            summary(f"✅ 관리자 계정 아래 광고 계정 {len(kids)}개" + (f" (테스트 계정 {tests}개)" if tests else ""))
        except GoogleAdsError as e:
            ok = False
            summary(f"⚠️ 관리자 계정의 하위 계정 목록 실패 ({e.code}) → {hint(e)}")
    else:
        summary("⚠️ GOOGLE_ADS_LOGIN_CUSTOMER_ID(관리자 계정 번호)가 없습니다. 대행사 관리자 계정으로 여러 광고주를 보려면 넣어 주세요.")
    cids = [args.account] if args.account else []
    if not cids and dash:
        try:
            cids = [a.get("customerId", "") for a in dash.accounts() if a.get("managed", True)][:3]
        except Exception:      # noqa: BLE001
            cids = []
    for n, cid in enumerate(filter(None, cids), 1):
        show = f"{n}번째" if CI else cid          # 실행 기록은 공개라 고객 번호를 남기지 않음
        try:
            info = api.account(cid)
            since, until = periods(dt.date.today())
            camps = api.campaigns(cid, since.isoformat(), until.isoformat())
            summary(f"✅ 광고 계정 {show} 접근 가능{' (테스트 계정)' if info['test'] else ''} · 통화 {info['currency']} · 캠페인 {len(camps)}개")
            if info["currency"] and info["currency"] != "KRW":
                summary("⚠️ 원화(KRW)가 아닌 계정입니다. 금액은 그 통화 그대로 계산됩니다.")
        except GoogleAdsError as e:
            ok = False
            summary(f"❌ 광고 계정 {show} 확인 실패 ({e.code}) → {hint(e)}")
            continue
        ok = dry_run(api, cid) and ok
    try:
        from ai import ai_ready
        summary("✅ AI 연결 설정 있음" if ai_ready() else "⚠️ AI 연결 설정이 없어 기본 요약으로 나갑니다 (선택 사항).")
    except ImportError:
        summary("⚠️ anthropic 패키지가 없어 AI 코멘트 없이 기본 요약으로 나갑니다.")
    return 0 if ok else 1


def cmd_report(args) -> int:
    cid = args.account or os.environ.get("GOOGLE_ADS_CUSTOMER_ID", "").strip()
    if len(digits(cid)) != 10:
        summary("❌ 구글 고객 ID(예: 123-456-7890)를 --account 로 넣어 주세요.")
        return 1
    api = google_from(Dashboard.from_env())
    try:
        rep = build(api, cid, settings_of(None, args), dt.date.today())
    except GoogleAdsError as e:
        summary(f"❌ 구글 성과 조회 실패 ({e.code}) → {hint(e)}")
        return 1
    if CI:     # 공개 로그: 개수만. 결과 파일도 올리지 않음
        summary(f"✅ 분석 완료: 캠페인 {len(rep['campaigns'])}개 · 키워드 {len(rep['keywords'])}개 · 제안 {len(rep['proposals'])}건")
        return 0
    page = save(rep, Path(args.out))
    summary(f"✅ 리포트 완료 ({'AI 코멘트' if rep['aiComment'] else '기본 요약'}): {page}")
    return 0


def done_today(account: dict, now: dt.datetime | None = None) -> bool:
    """늦게 도는 GitHub 예약 실행이, 홈페이지가 아침에 이미 돌린 계정을 또 분석하지 않게 (리포트 받은 시각이 한국 날짜로 오늘인가)."""
    if os.environ.get("GITHUB_EVENT_NAME") != "schedule":
        return False
    try:
        at = dt.datetime.fromisoformat(str(account.get("reportAt") or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    kst = dt.timezone(dt.timedelta(hours=9))
    if at.tzinfo is None:
        at = at.replace(tzinfo=dt.timezone.utc)
    return at.astimezone(kst).date() == (now or dt.datetime.now(kst)).astimezone(kst).date()


def add_monthly(api: GoogleAds, dash, cid: str, a: dict, s: Settings, rep: dict, today: dt.date | None = None) -> bool:
    """지난달 보고서가 없거나 숫자를 다시 맞추는 날(8일)이면 만들어 올림. 실패해도 매일 리포트는 이미 올라간 뒤."""
    today = today or dt.date.today()
    ym = month_google.due(today, str(a.get("month") or ""))
    if not ym or "month" not in a:          # 홈페이지가 아직 월간 보고서를 받지 못하는 판이면 건너뜀
        return False
    try:
        m = month_google.fetch(api, cid, ym, s, margin_rules=(a.get("settings") or {}).get("marginRules"), plan=rep.get("plan"))
        return bool(m and dash.put_monthly(cid, ym, month_google.finish(month_google.settle(m, today, a.get("monthNext") if a.get("month") == ym else None))).get("ok"))
    except Exception as e:     # noqa: BLE001
        summary(f"⚠️ 월간 보고서 1곳을 만들지 못했습니다 ({getattr(e, 'code', '') or type(e).__name__}). 내일 아침 다시 만듭니다")
        return False


def cmd_sync(args) -> int:
    dash = Dashboard.from_env()
    if not dash:
        summary("❌ DASHBOARD_URL · DASHBOARD_TOKEN 이 없습니다. GitHub → Settings → Secrets 에 넣어 주세요.")
        return 1
    try:
        accounts = [a for a in dash.accounts() if a.get("managed", True)]
    except Exception as e:     # noqa: BLE001
        summary(f"❌ 홈페이지에서 구글 계정 목록을 받지 못했습니다: {e}")
        return 1
    if not accounts:
        summary("ℹ️ 홈페이지에 등록된 구글 광고 계정이 없습니다. 운영사 콘솔 → 구글 광고에서 계정을 추가하면 다음 실행부터 분석합니다.")
        return 0
    api = google_from(dash)
    miss = api.missing()
    if miss:
        summary("ℹ️ 구글 열쇠가 아직 없어 건너뜁니다: " + ", ".join(miss) + " (운영사 콘솔 → 설정 · 보안 → 열쇠 칸)")
        return 0
    accounts = [a for a in accounts if not done_today(a)]
    if not accounts:
        summary("ℹ️ 오늘 아침 분석이 이미 끝나 건너뜁니다 (예비 실행)")
        return 0
    ok = failed = props = months = 0
    for a in accounts:
        cid = a.get("customerId", "")
        try:
            s = settings_of(a.get("settings"))
            try:
                acts = dash.actions(cid)        # 반영한 변경: 쉬는 기간 · 효과 재기에 씀
            except Exception as e:     # noqa: BLE001
                acts = []
                summary(f"⚠️ 바꾼 기록을 받지 못해 쉬는 기간 없이 제안합니다 ({type(e).__name__})")
            eff = measure_effects(api, acts, cid, s)       # 먼저 재서, 자주 나빠진 종류는 이번 제안에서 폭을 줄임
            rep = build(api, cid, s, dt.date.today(), brand_terms=(a.get("settings") or {}).get("brandTerms"), actions=acts, past=eff,
                        setup=(a.get("settings") or {}).get("setup"),
                        margin_rules=(a.get("settings") or {}).get("marginRules"))
            add_effects(rep, eff)
            res = dash.put_report(cid, rep)
            if not res.get("ok"):
                raise RuntimeError(res.get("error", "홈페이지가 리포트를 받지 않음"))
            ok += 1
            props += len(rep["proposals"])
            months += add_monthly(api, dash, cid, a, s, rep)
            for al in rep.get("alerts", []):    # 그날 바로 알아야 하는 일 (계정 번호는 CI 로그에 남기지 않음)
                summary(alert_line(al) + ("" if CI else f" ({dashed(cid)})"))
        except GoogleAdsError as e:
            failed += 1
            tell_fail(dash, cid, e)
            summary(f"⚠️ 계정 1곳 실패 ({e.code}) → {hint(e)}" if CI else f"⚠️ {dashed(cid)} 실패 ({e.code}) → {hint(e)}")
        except Exception as e:     # noqa: BLE001
            failed += 1
            tell_fail(dash, cid, e)
            summary(f"⚠️ 계정 1곳 실패 ({type(e).__name__})" if CI else f"⚠️ {dashed(cid)} 실패: {e}")
    summary(f"✅ 구글 계정 {len(accounts)}곳 중 {ok}곳 분석 · 승인 대기 제안 {props}건" + (f" · 월간 보고서 {months}곳" if months else "") + (f" · 실패 {failed}곳" if failed else ""))
    return 0 if ok or not failed else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="구글 광고 AI 리포트")
    ap.add_argument("mode", choices=["demo", "check", "report", "sync"])
    ap.add_argument("--account", default="")
    ap.add_argument("--margin", type=float, default=30.0)
    ap.add_argument("--min-clicks", type=int, default=30)
    ap.add_argument("--no-vat", action="store_true")
    ap.add_argument("--push", action="store_true", help="demo: 가상 리포트를 홈페이지에 올림")
    ap.add_argument("--out", default="googleads-out")
    args = ap.parse_args(argv)
    return {"demo": cmd_demo, "check": cmd_check, "report": cmd_report, "sync": cmd_sync}[args.mode](args)


if __name__ == "__main__":
    sys.exit(main())
