"""메타 광고 AI 리포트 실행.

  python metaads/run.py demo                  가상 데이터로 리포트 만들기 (메타 연결 없이)
  python metaads/run.py check                 토큰 · 광고 계정 연결 점검 (아무것도 바꾸지 않음)
  python metaads/run.py report --account 123  실제 광고 계정 리포트
  python metaads/run.py plan --account 123    리포트 + '적용하면 바뀔 것' 목록 (아무것도 안 바꿈)
  python metaads/run.py apply --account 123 --yes   제안을 실제로 적용 (안전장치: apply.py)
  python metaads/run.py undo --log 파일         적용한 것을 그대로 되돌리기
  python metaads/run.py sandbox-test --account 샌드박스번호   연습용 계정에서 적용 · 되돌리기 시험
  python metaads/run.py warmup                앱 검수용 읽기 호출 550회 (바꾸는 것 없음)
  python metaads/run.py sync                  홈페이지(운영사 콘솔 → 메타 광고)에 등록된 계정마다 분석해 리포트 · 적용 목록을 올림
                                              (사람이 홈페이지에서 미리보기 → 적용. '자동 운영'을 켠 계정만 홈페이지가 안전 기준 안에서 바로 반영)
  python metaads/run.py demo --push           가상 리포트를 홈페이지에 올려 승인 화면 미리 보기

공통 옵션: --margin 30 (순마진 %) --lead-value 0 (상담 신청 1건 가치, 원) --organic 0 (광고 없이도 샀을 구매 %) --no-vat --basis click|all --out 폴더
환경 변수: META_ACCESS_TOKEN, META_AD_ACCOUNT_ID(=--account), META_APP_SECRET(선택)

GitHub 실행 기록은 공개될 수 있어, CI(GITHUB_ACTIONS)에서는 계정 이름 · 금액을 로그에 쓰지 않고 개수만 적습니다.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "naverads"))

from analyze import Settings                       # noqa: E402
from analyze_meta import analyze                   # noqa: E402
import apply as applier                            # noqa: E402
import copy_ideas                                  # noqa: E402
import creatives                                   # noqa: E402
import blocked                                     # noqa: E402
import diagnose                                    # noqa: E402
import effects                                    # noqa: E402
import month_report                                # noqa: E402
import restart                                     # noqa: E402
from meta_api import PERMISSION_CODES, RETRY_CODES, TOKEN_CODES, MetaAds, MetaAdsError   # noqa: E402
import demo as demo_data                           # noqa: E402
from report import ai_comment, build_html, rule_comment   # noqa: E402

PERIOD_DAYS = 28
CI = bool(os.environ.get("GITHUB_ACTIONS"))


def summary(line: str) -> None:
    """화면과 GitHub 실행 요약(Summary)에 함께 적기."""
    print(line, flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n\n")


ALERT_NAMES = {"spike": "광고비 급증", "stopped": "광고 멈춤", "tracking": "구매 · 신청이 잡히지 않음"}


def alert_line(al: dict) -> str:
    """이상 신호 한 줄. GitHub 실행 기록은 공개라 종류만 (배수 · 날짜 수 · 이름은 홈페이지 화면에서)."""
    return f"🚨 이상 신호: {ALERT_NAMES.get(al.get('type', ''), '확인 필요')}" if CI else f"🚨 {al['title']}"


def periods(today: dt.date) -> dict:
    until = today - dt.timedelta(days=1)         # 오늘 치는 아직 집계 중
    return {"since": until - dt.timedelta(days=PERIOD_DAYS - 1), "until": until,
            "recent": (until - dt.timedelta(days=6), until),
            "prior": (until - dt.timedelta(days=13), until - dt.timedelta(days=7))}


def settings(args) -> Settings:
    return Settings.from_dict({"margin": args.margin, "organic": args.organic, "vat": not args.no_vat,
                               "minClicks": args.min_clicks, "leadValue": args.lead_value,
                               "marginConfirmed": getattr(args, "margin_confirmed", True)})


def save(rep: dict, out: Path) -> tuple[Path, bool]:
    text = ai_comment(rep)
    lines = text.splitlines() if text else rule_comment(rep)
    rep["comment"] = lines
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    page = out / "report.html"
    page.write_text(build_html(rep, lines, bool(text)), encoding="utf-8")
    return page, bool(text)


class Dashboard:
    """유어팀 홈페이지의 광고 연동 API (/ads/api/meta/…). googleads 와 같은 연동 키(DASHBOARD_TOKEN)."""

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
        return (self.call("GET", "/ads/api/meta/accounts") or {}).get("accounts", [])

    def put_found(self, accounts: list[dict]) -> dict:
        """토큰으로 볼 수 있는 광고 계정: 운영사 콘솔에서 번호를 옮겨 적지 않고 골라 추가하게."""
        return self.call("PUT", "/ads/api/meta/found", {"accounts": accounts}) or {}

    def credentials(self) -> dict:
        return self.call("GET", "/ads/api/meta/credentials") or {}

    def actions(self, acct_id: str) -> list[dict]:
        """홈페이지에서 승인해 메타에 반영한 변경(되돌린 것 빼고, 최근 30일). 효과 재기에 씀."""
        return (self.call("GET", f"/ads/api/meta/actions/{acct_id.removeprefix('act_')}") or {}).get("actions", [])

    def put_idle(self, acct_id: str, start: dict | None = None) -> dict:
        """최근 28일 광고가 없는 계정: 분석이 안 된 것이 아니라 쉬는 중이라고 알림. start 는 다시 시작 계획(restart.py)."""
        return self.call("PUT", f"/ads/api/meta/reports/{acct_id.removeprefix('act_')}/idle", {"start": start} if start else {}) or {}

    def put_fail(self, acct_id: str, why: str, code: str) -> dict:
        """오늘 분석하지 못한 까닭: 운영사 콘솔과 아침 점검 메일에 계정 이름과 함께 보임 (공개 로그에는 안 남김)."""
        return self.call("PUT", f"/ads/api/meta/reports/{acct_id.removeprefix('act_')}/fail", {"why": why, "code": code}) or {}

    def put_monthly(self, acct_id: str, ym: str, m: dict) -> dict:
        return self.call("PUT", f"/ads/api/meta/reports/{acct_id.removeprefix('act_')}/monthly/{ym}", m) or {}

    def put_report(self, acct_id: str, report: dict) -> dict:
        return self.call("PUT", f"/ads/api/meta/reports/{acct_id.removeprefix('act_')}", report) or {}


def tell_fail(dash, acct: str, e: Exception) -> None:
    """실패한 까닭을 홈페이지에 남김. 못 남겨도 다른 계정 분석은 그대로."""
    c, why = getattr(e, "code", 0), "other"
    if isinstance(e, MetaAdsError):
        why = ("login" if c in TOKEN_CODES else "key" if c in PERMISSION_CODES or (c == 100 and e.subcode == 33)
               else "busy" if c in RETRY_CODES or e.status >= 500 else "other")
    elif isinstance(e, (TimeoutError, urllib.error.URLError)):
        why = "busy"
    try:
        dash.put_fail(acct, why, str(c or type(e).__name__))
    except Exception:      # noqa: BLE001
        pass


def token_expired(api: "MetaAds") -> bool:
    try:
        api.me()
    except MetaAdsError as e:
        return e.code in TOKEN_CODES
    except Exception:      # noqa: BLE001  인터넷 문제 등은 만료로 보지 않음
        return False
    return False


def meta_from(dash: "Dashboard | None") -> "MetaAds | None":
    """GitHub Secret 에 토큰이 있으면 그것, 없거나 만료됐으면 홈페이지 운영사 콘솔 '열쇠 칸'의 값.
    (만료된 Secret 이 콘솔에 새로 넣은 토큰을 가로막지 않게)"""
    env = {k: os.environ.get(k, "") for k in ("META_ACCESS_TOKEN", "META_APP_SECRET")}
    if env["META_ACCESS_TOKEN"].strip() and dash and token_expired(MetaAds.from_env(env)):
        old = dict(env)
        env = dict.fromkeys(env, "")      # 앱 시크릿도 짝이 다를 수 있어 함께 콘솔 값으로
        try:
            got = dash.credentials()
        except Exception:      # noqa: BLE001
            got = {}
        if not str(got.get("META_ACCESS_TOKEN") or "").strip():
            summary("⚠️ GitHub 에 넣어 둔 메타 토큰이 만료됐고, 홈페이지 열쇠 칸에도 메타 토큰이 없습니다. "
                    "운영사 콘솔 → 설정 · 보안 → 열쇠 칸에 새 토큰을 넣어 주세요.")
            return MetaAds.from_env(old)
        summary("ℹ️ GitHub 의 메타 토큰이 만료돼, 홈페이지 열쇠 칸의 토큰을 씁니다")
        env = {k: str(got.get(k) or "") for k in env}
    elif not env["META_ACCESS_TOKEN"].strip() and dash:
        try:
            got = dash.credentials()
            for k in env:
                if not env[k].strip() and got.get(k):
                    env[k] = str(got[k])
        except Exception as e:      # noqa: BLE001
            summary(f"⚠️ 홈페이지에서 메타 토큰을 받지 못했습니다 ({type(e).__name__})")
    return MetaAds.from_env(env) if env["META_ACCESS_TOKEN"].strip() else None


def args_for(base, s: dict):
    """홈페이지 계정 설정(settingsOut)을 분석 옵션으로."""
    a = argparse.Namespace(**vars(base))
    a.margin = float(s.get("margin", a.margin))
    a.margin_confirmed = s.get("marginConfirmed", True) is not False
    a.organic = float(s.get("organic", a.organic))
    a.min_clicks = int(s.get("minClicks", a.min_clicks))
    a.lead_value = float(s.get("leadValue", a.lead_value))
    a.no_vat = not s.get("vat", True)
    a.basis = "all" if s.get("basis") == "all" else "click"
    return a


def finish(rep: dict) -> dict:
    text = ai_comment(rep)
    rep["comment"] = text.splitlines() if text else rule_comment(rep)
    rep["aiComment"] = bool(text)
    rep["generatedAt"] = dt.datetime.now(dt.timezone.utc).isoformat()
    return rep


def send_found(api, dash) -> None:
    """토큰으로 볼 수 있는 계정 목록을 홈페이지에 (읽기만). 실패해도 분석은 그대로."""
    try:
        rows = [{"id": str(a.get("id", "")).removeprefix("act_"), "name": a.get("name", ""), "status": a.get("account_status") or 0,
                 "currency": a.get("currency", ""), **({"active": a["active"]} if "active" in a else {})} for a in api.ad_accounts()][:100]
        dash.put_found(rows)
        summary(f"ℹ️ 토큰으로 볼 수 있는 광고 계정 {len(rows)}곳을 홈페이지에 알렸습니다")
    except MetaAdsError as e:
        summary(f"⚠️ 볼 수 있는 광고 계정 목록을 읽지 못했습니다 (코드 {e.code}) → {e.hint}")
    except Exception as e:     # noqa: BLE001
        summary(f"⚠️ 볼 수 있는 광고 계정 목록을 홈페이지에 알리지 못했습니다 ({type(e).__name__})")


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


def cmd_sync(args) -> int:
    dash = Dashboard.from_env()
    if not dash:
        summary("❌ DASHBOARD_URL · DASHBOARD_TOKEN 이 없습니다. GitHub → Settings → Secrets 에 넣어 주세요.")
        return 1
    try:
        accounts = [a for a in dash.accounts() if a.get("managed", True)]
    except Exception as e:     # noqa: BLE001
        summary(f"❌ 홈페이지에서 메타 계정 목록을 받지 못했습니다: {e}")
        return 1
    api = meta_from(dash)
    if api is not None:
        send_found(api, dash)
    if not accounts:
        summary("ℹ️ 홈페이지에 등록된 메타 광고 계정이 없습니다. 운영사 콘솔 → 메타 광고에서 계정을 추가하면 다음 실행부터 분석합니다.")
        return 0
    if api is None:
        summary("ℹ️ 메타 토큰이 아직 없어 건너뜁니다 (운영사 콘솔 → 설정 · 보안 → 열쇠 칸의 META_ACCESS_TOKEN)")
        return 0
    accounts = [a for a in accounts if not done_today(a)]
    if not accounts:
        summary("ℹ️ 오늘 아침 분석이 이미 끝나 건너뜁니다 (예비 실행)")
        return 0
    ok = failed = n_plan = n_auto = n_month = n_idle = 0
    for a in accounts:
        acct = str(a.get("accountId", ""))
        try:
            aa = args_for(args, a.get("settings") or {})
            rep, info = fetch_report(api, acct, aa)
            if rep is None:
                n_idle += 1
                summary("ℹ️ 최근 28일 성과가 없는 계정 1곳은 건너뜁니다" + ("" if CI else f" (act_{acct})"))
                try:
                    dash.put_idle(acct, restart_plan(api, acct, info, a, aa))
                except Exception as e:     # noqa: BLE001  표시를 못 남겨도 다른 계정 분석은 그대로
                    summary(f"⚠️ 쉬는 계정 표시를 홈페이지에 남기지 못했습니다 ({type(e).__name__})")
                # 지금은 쉬어도 지난달 초에 썼으면 결산은 드림. 8일에 숫자를 다시 맞춘다고 적은 약속도 지킴
                n_month += add_monthly(api, dash, acct, {"account": info}, a, aa)
                continue
            rep["plan"] = make_plan(api, rep, info, aa)
            add_effects(api, dash, acct, rep, aa)
            add_ideas(api, acct, rep, str(a.get("ideasAt") or ""))
            res = dash.put_report(acct, finish(rep))
            if not res.get("ok"):
                raise RuntimeError(res.get("error", "홈페이지가 리포트를 받지 않음"))
            ok += 1
            n_plan += int(res.get("plan", 0))
            n_auto += int((res.get("auto") or {}).get("done", 0))      # 자동 운영을 켠 계정은 홈페이지가 바로 반영
            n_month += add_monthly(api, dash, acct, rep, a, aa)
            for al in rep.get("alerts", []):
                summary(alert_line(al) + ("" if CI else f" (act_{acct})"))
        except MetaAdsError as e:
            failed += 1
            tell_fail(dash, acct, e)
            summary(f"⚠️ 계정 1곳 실패 (코드 {e.code}) → {e.hint}" if CI else f"⚠️ act_{acct} 실패 (코드 {e.code}) → {e.hint}")
        except Exception as e:     # noqa: BLE001
            failed += 1
            tell_fail(dash, acct, e)
            summary(f"⚠️ 계정 1곳 실패 ({type(e).__name__})" if CI else f"⚠️ act_{acct} 실패: {e}")
    summary(f"✅ 메타 계정 {len(accounts)}곳 중 {ok}곳 분석 · 제안 {n_plan}건" + (f" · 쉬는 계정 {n_idle}곳" if n_idle else "") + (f" · 자동 운영 반영 {n_auto}건" if n_auto else "") + (f" · 월간 보고서 {n_month}곳" if n_month else "") + (f" · 실패 {failed}곳" if failed else ""))
    return 0 if ok or not failed else 1


def add_effects(api, dash, acct: str, rep: dict, args, today: dt.date | None = None) -> None:
    """승인해 반영한 변경이 도움이 됐는지(앞뒤 같은 날수 비교)를 리포트에 싣는다. 실패해도 리포트는 올림."""
    try:
        acts = dash.actions(acct) if hasattr(dash, "actions") else []
    except Exception:      # noqa: BLE001
        return
    if not acts:
        return
    tr = rep.get("tracking") or {}
    blind = list(tr.get("gaps") or []) + ([{"since": tr["since"], "until": "9999"}] if tr.get("suspect") else [])
    try:
        eff, sm = effects.measure(api, acts, settings(args), rep.get("mode") == "profit", today or dt.date.today(), basis=args.basis, blind=blind,
                                  per_lead=float((rep.get("leads") or {}).get("perLead") or 0), costs=lambda since, until: api.daily_spend(acct, since, until))
    except MetaAdsError as e:      # 쉰 날을 모르면 잘못 볼 수 있어 이번에는 재지 않음 (다음 날 다시)
        summary(f"⚠️ 하루 광고비를 읽지 못해 적용 효과는 건너뜁니다 (코드 {e.code})")
        return
    if eff:
        rep["effects"], rep["effectsSummary"] = eff, sm
        summary(f"📏 적용 효과: {sm['measured']}건 중 좋아짐 {sm['better']} · 나빠짐 {sm['worse']}")


def demo_effects(rep: dict) -> tuple[list[dict], dict]:
    """연습용 '적용 효과' 두 줄 (화면 모양을 보려고). 실제 반영 기록이 아니라 되돌리기는 붙지 않음."""
    sets = rep.get("adsets") or []
    if not sets:
        return [], {}
    done = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=10)).isoformat()
    eff = [{"actionId": 0, "kind": "budget", "level": "adset", "name": sets[0]["name"], "from": 30000, "to": 36000, "doneAt": done, "days": 9,
            "before": {"cost": 270000, "sales": 1150000, "clk": 900}, "after": {"cost": 324000, "sales": 1420000, "clk": 1060}, "gain": 54000, "verdict": "좋아짐"}]
    if len(sets) > 1:
        eff.append({"actionId": 0, "kind": "pause", "level": "adset", "name": sets[-1]["name"], "from": "ACTIVE", "to": "PAUSED", "doneAt": done, "days": 9,
                    "before": {"cost": 120000, "sales": 150000, "clk": 400}, "after": {"cost": 0, "sales": 0, "clk": 0}, "gain": 60000, "verdict": "좋아짐"})
    return eff, {"measured": len(eff), "better": len(eff), "worse": 0, "profitGain": sum(e["gain"] for e in eff)}


def demo_plan(rep: dict) -> list[dict]:
    """가상 리포트용 적용 목록: 모든 광고세트 · 소재가 켜져 있고 하루 예산이 있다고 보고 계획을 짬.
    어드밴티지+ 캠페인만 예산이 캠페인에 걸려 있다고 봄 (캠페인 예산 줄의 모양을 보려고)."""
    live = {}
    cbo = {c["id"] for c in rep.get("campaigns") or [] if "어드밴티지+" in c["name"]}
    for c in cbo:
        live[c] = {"status": "ACTIVE", "effective_status": "ACTIVE", "daily_budget": "50000"}
    for i, a in enumerate(rep["adsets"]):
        live[a["id"]] = {"status": "ACTIVE", "effective_status": "ACTIVE", "daily_budget": None if a.get("campaignId") in cbo else str(30000 + 10000 * (i % 4))}
    for a in rep["ads"]:
        live[a["id"]] = {"status": "ACTIVE", "effective_status": "ACTIVE"}
    applier.fit_moves(rep, live)
    plan = applier.build_plan(rep, live, cooldown_days=0)
    for x in plan:      # 가상 번호(s123…)를 메타 번호 모양(숫자)으로: 홈페이지가 숫자 번호만 받음
        x["id"] = "".join(ch for ch in str(x["id"]) if ch.isdigit()).rjust(5, "0")
    return plan


def cmd_demo(args) -> int:
    daily, recent, prior, acct = demo_data.generate(until=dt.date.today() - dt.timedelta(days=1))
    rep = analyze(daily, recent, prior, settings(args), basis=args.basis, account=acct)
    rep["pages"] = demo_data.PAGES
    rep["diagnosis"] = diagnose.diagnose(rep, recent, prior, basis=args.basis, vat=settings(args).vat, daily=daily, **demo_data.expert(daily))
    add_creatives(rep, *demo_data.creative(rep))
    rep["ideas"] = {**demo_data.IDEAS, "at": dt.datetime.now(dt.timezone.utc).isoformat()}
    if args.push:
        dash = Dashboard.from_env()
        if not dash:
            summary("❌ DASHBOARD_URL · DASHBOARD_TOKEN 이 없어 홈페이지에 올리지 못합니다.")
            return 1
        acc = [a for a in dash.accounts()]
        if not acc:
            summary("ℹ️ 홈페이지에 메타 계정이 없습니다. 운영사 콘솔 → 메타 광고에서 연습용 계정(아무 번호)을 하나 추가한 뒤 다시 실행하세요.")
            return 1
        rep["plan"] = demo_plan(rep)
        rep["effects"], rep["effectsSummary"] = demo_effects(rep)
        rep["account"] = {**rep.get("account", {}), "demo": True}
        res = dash.put_report(str(acc[0]["accountId"]), finish(rep))
        summary("✅ 홈페이지에 가상 리포트를 올렸습니다. 운영사 콘솔 → 메타 광고에서 승인 화면을 볼 수 있습니다."
                if res.get("ok") else f"❌ 올리기 실패: {res.get('error', '알 수 없음')}")
        return 0 if res.get("ok") else 1
    page, ai_used = save(rep, Path(args.out))
    t = rep["totals"]
    summary(f"✅ 가상 데이터 리포트 완료: 소재 {len(rep['ads'])}개 · 광고세트 {len(rep['adsets'])}개 · "
            f"지친 소재 {len(rep['fatigue'])}개 · 예산 옮기기 {len(rep['budgetMoves'])}건 · AI 코멘트 {'사용' if ai_used else '없음(기본 요약)'}")
    if not CI:
        summary(f"   메타 표시 ROAS {t['metaRoas']:.0%} → 실제 ROAS {t['realRoas']:.0%} · 실제 이익 {t['profit']:,}원")
    summary(f"   결과 파일: {page}")
    return 0


def cmd_check(args) -> int:
    ok = True
    token = os.environ.get("META_ACCESS_TOKEN", "").strip()
    if not token:
        summary("❌ META_ACCESS_TOKEN 이 없습니다. → metaads/README.md 의 '3단계 토큰 받기'를 따라 넣어 주세요.")
        return 1
    api = MetaAds.from_env()
    try:
        api.me()
        summary("✅ 토큰이 살아 있습니다.")
    except MetaAdsError as e:
        summary(f"❌ 토큰 확인 실패 (코드 {e.code}) → {e.hint}")
        return 1
    accts: list[dict] = []
    try:
        accts = api.ad_accounts()
        summary(f"✅ 이 토큰으로 볼 수 있는 광고 계정: {len(accts)}개")
        if not accts:
            summary("⚠️ 볼 수 있는 광고 계정이 없습니다. 샌드박스 계정을 만들었다면 토큰을 다시 받아 보세요.")
    except MetaAdsError as e:
        ok = False
        summary(f"⚠️ 광고 계정 목록 실패 (코드 {e.code}) → {e.hint}")
    acct_id = args.account or os.environ.get("META_AD_ACCOUNT_ID", "").strip()
    visible = [a for a in accts if a.get("id")]
    if acct_id and visible and not any(_same_account(a["id"], acct_id) for a in visible):
        summary("⚠️ 넣어 둔 광고 계정 번호(META_AD_ACCOUNT_ID)는 이 토큰으로 볼 수 없는 계정입니다. "
                "대신 이 토큰으로 보이는 첫 광고 계정으로 점검합니다. (번호를 바꾸려면 시크릿을 고쳐 주세요)")
        acct_id = _pick_account(visible)
    elif not acct_id and visible:
        summary("⚠️ 광고 계정 번호(META_AD_ACCOUNT_ID)가 없어, 이 토큰으로 보이는 첫 광고 계정으로 점검합니다.")
        acct_id = _pick_account(visible)
    if not acct_id:
        summary("⚠️ 점검할 광고 계정 번호(META_AD_ACCOUNT_ID)가 없습니다. 넣으면 성과 조회까지 확인합니다.")
        check_pages(api, "", visible)
        return 0 if ok else 1
    try:
        info = api.account(acct_id)
        status = {1: "사용 중", 2: "사용 중지", 3: "결제 문제", 101: "닫힘"}.get(info.get("account_status"), "확인 필요")
        summary(f"✅ 광고 계정 접근 가능 · 상태: {status} · 통화: {info.get('currency', '?')}")
        p = periods(dt.date.today())
        rows = api.window_ad_rows(acct_id, p["recent"][0].isoformat(), p["recent"][1].isoformat())
        if rows:
            summary(f"✅ 최근 7일 성과 조회 성공: 광고 {len(rows)}개")
        else:
            summary("✅ 성과 조회는 되지만 최근 7일 성과가 0건입니다. 샌드박스(연습용) 계정이면 정상입니다 "
                    "— 광고가 실제로 나가지 않아 숫자가 없습니다. 리포트 모양은 `demo` 로 확인하세요.")
    except MetaAdsError as e:
        ok = False
        summary(f"❌ 광고 계정 확인 실패 (코드 {e.code}) → {e.hint}")
    check_pages(api, acct_id, visible)
    try:
        from ai import ai_ready
        summary("✅ AI 연결 설정 있음" if ai_ready() else "⚠️ AI 연결 설정이 없어 기본 요약으로 나갑니다 (선택 사항).")
    except ImportError:
        summary("⚠️ anthropic 패키지가 없어 AI 코멘트 없이 기본 요약으로 나갑니다.")
    return 0 if ok else 1


def _same_account(a: str, b: str) -> bool:
    return str(a).removeprefix("act_") == str(b).strip().removeprefix("act_")


def _pick_account(accts: list[dict]) -> str:
    """사용 중(상태 1)인 계정을 먼저, 없으면 첫 계정."""
    live = [a for a in accts if a.get("account_status") == 1]
    return (live or accts)[0]["id"]


def check_pages(api: MetaAds, acct_id: str, accts: list[dict] | None = None) -> None:
    """광고하는 페이지 표시용 권한 점검 (pages_show_list · pages_read_engagement). 실패해도 경고만."""
    try:
        mine = api.managed_pages()
        summary(f"✅ 직원 토큰으로 맡은 페이지: {len(mine)}개 (pages_show_list)")
        if not mine:
            summary("   → 0개면 토큰을 받을 때 '페이지 선택' 창에서 페이지를 체크하지 않은 경우가 많습니다. "
                    "Generate Access Token 을 다시 눌러 광고하는 페이지를 체크해 주세요.")
    except MetaAdsError as e:
        summary(f"⚠️ 페이지 목록 실패 (코드 {e.code}) → 토큰에 pages_show_list 권한이 있는지 확인하세요.")
        mine = []
    promoted: list[dict] = []
    ids = [acct_id] if acct_id else []
    ids += [a["id"] for a in accts or [] if a.get("id") and not _same_account(a["id"], acct_id or "-")]
    for aid in ids[:10]:
        try:
            promoted = api.promoted_pages(aid)
        except MetaAdsError:
            promoted = []
        if promoted:
            break
    target = (promoted or mine)[:1]
    if not target:
        summary("⚠️ 읽어 볼 페이지가 없어 페이지 정보 읽기는 건너뜁니다.")
        return
    try:
        info = api.page_info(target[0]["id"])
        fol = int(info.get("followers_count") or info.get("fan_count") or 0)
        summary("✅ 페이지 정보 읽기 성공 (pages_read_engagement)" + ("" if CI else f": {info.get('name', '')} · 팔로워 {fol:,}명"))
    except MetaAdsError as e:
        summary(f"⚠️ 페이지 정보 읽기 실패 (코드 {e.code}) → 토큰에 pages_read_engagement 권한이 있는지 확인하세요.")


def _account_id(args) -> str:
    acct_id = args.account or os.environ.get("META_AD_ACCOUNT_ID", "").strip()
    if not acct_id:
        summary("❌ 광고 계정 번호가 없습니다. --account 또는 META_AD_ACCOUNT_ID 를 넣어 주세요.")
    return acct_id


def account_pages(api: MetaAds, acct_id: str) -> list[dict]:
    """이 광고 계정이 광고하는 페이지 — 이름 · 팔로워 수 · 직원이 맡은 페이지인지.
    페이지 권한이 없거나 실패해도 리포트는 그대로 만들고 페이지 줄만 뺍니다."""
    try:
        promoted = list(api.promoted_pages(acct_id) or [])
        mine = {p.get("id") for p in api.managed_pages() or []}
        out = []
        for p in promoted[:5]:
            info = api.page_info(p["id"])
            out.append({"id": info.get("id", p["id"]), "name": info.get("name") or p.get("name", ""),
                        "followers": int(info.get("followers_count") or info.get("fan_count") or 0),
                        "managed": p["id"] in mine})
        return out
    except (MetaAdsError, KeyError, TypeError, ValueError):
        return []


def fetch_report(api: MetaAds, acct_id: str, args):
    """(리포트, 계정 정보). 성과가 없으면 (None, 정보). 실패하면 MetaAdsError."""
    p = periods(dt.date.today())
    info = api.account(acct_id)
    daily = api.daily_ad_rows(acct_id, p["since"].isoformat(), p["until"].isoformat())
    if not daily:
        return None, info
    recent = api.window_ad_rows(acct_id, *(d.isoformat() for d in p["recent"]))
    prior = api.window_ad_rows(acct_id, *(d.isoformat() for d in p["prior"]))
    rep = analyze(daily, recent, prior, settings(args), basis=args.basis,
                  since=p["since"].isoformat(), until=p["until"].isoformat(),
                  account={"id": info.get("id"), "name": info.get("name", ""), "currency": info.get("currency")})
    rep["pages"] = account_pages(api, acct_id)
    add_diagnosis(api, acct_id, rep, recent, prior, p, args, daily)
    add_health(api, acct_id, rep, info, recent)
    return rep, info


def add_health(api: MetaAds, acct_id: str, rep: dict, info: dict, recent: list[dict]) -> None:
    """결제 · 지출 한도 · 거절된 광고 (blocked.py). 광고 상태를 못 읽어도 계정 상태는 말하고, 리포트는 늘 올림."""
    try:
        ads = api.blocked_ads(acct_id, blocked.STATES)
    except Exception:      # noqa: BLE001
        ads = []
    try:
        blocked.attach(rep, blocked.find(info, ads, spent_ids=[r["ad_id"] for r in recent], per_day=sum(r["spend"] for r in recent) / 7))
    except Exception as e:     # noqa: BLE001
        summary(f"⚠️ 거절 · 결제 점검 1곳을 만들지 못해 빼고 올립니다 ({type(e).__name__})")


def add_diagnosis(api: MetaAds, acct_id: str, rep: dict, recent: list[dict], prior: list[dict], p: dict, args, daily: list[dict] = ()) -> None:
    """왜 그런지 · 무엇부터 할지 (diagnose.py). 읽기 넷 중 하나가 실패해도 나머지로 만들고, 리포트는 늘 올림."""
    def soft(f, *x):
        try:
            return list(f(*x))
        except Exception:      # noqa: BLE001
            return []
    since, until, r = p["since"].isoformat(), p["until"].isoformat(), [d.isoformat() for d in p["recent"]]
    try:
        rep["diagnosis"] = diagnose.diagnose(
            rep, recent, prior, basis=args.basis, vat=settings(args).vat, daily=daily, states=soft(api.adset_states, acct_id), ranks=soft(api.ad_rankings, acct_id, *r),
            place=soft(api.segment_rows, acct_id, since, until, "publisher_platform,platform_position"),
            people=soft(api.segment_rows, acct_id, since, until, "age,gender"))
    except Exception as e:     # noqa: BLE001
        summary(f"⚠️ 전문가 진단을 만들지 못해 빼고 올립니다 ({type(e).__name__})")
        return
    top = sorted((a for a in rep.get("ads") or [] if a.get("cost")), key=lambda a: -a["cost"])[:creatives.MAX_ADS]
    add_creatives(rep, soft(api.creative_views, acct_id, since, until), soft(api.creative_kinds, acct_id, [str(a["id"]) for a in top]))


def add_creatives(rep: dict, views: list[dict], made: list[dict]) -> None:
    """소재 성적표 (creatives.py). 실패해도 진단과 리포트는 그대로."""
    try:
        c = creatives.build(rep, views, made)
        if c:
            rep["diagnosis"]["creative"] = c
            rep["diagnosis"]["todo"] = list(rep["diagnosis"].get("todo") or []) + ([] if diagnose.quiet(rep) else creatives.todo(c))
    except Exception as e:     # noqa: BLE001
        summary(f"⚠️ 소재 성적표 1곳을 만들지 못했습니다 ({type(e).__name__})")


def add_ideas(api, acct: str, rep: dict, at: str = "") -> None:
    """새 소재 문구 (copy_ideas.py, 일주일에 한 번). 실패해도 리포트는 그대로."""
    try:
        got = copy_ideas.make(api, acct, *copy_ideas.pick(rep), at)
        rep["ideas"] = got or {"keep": True}         # 이번에 못 만들었으면 지난 제안을 이어 보여 줌
    except Exception as e:     # noqa: BLE001
        rep["ideas"] = {"keep": True}
        summary(f"⚠️ 새 소재 문구 1곳을 만들지 못했습니다 ({type(e).__name__})")


def restart_plan(api, acct: str, info: dict, a: dict, args) -> dict | None:
    """쉬는 계정의 다시 시작 계획 (일주일에 한 번). 못 만들면 '쉬는 중' 표시만 남김."""
    if copy_ideas.fresh(str(a.get("startAt") or "")):
        return None
    try:
        p = restart.fetch(api, acct, info or {}, settings(args).vat)
        p["at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        try:
            p["ideas"] = copy_ideas.make(api, acct, p["best"], [], "가장 잘됐던 소재의 메시지를 새 모양으로 바꾼 것입니다.")
        except Exception:      # noqa: BLE001  문구를 못 써도 계획은 올림
            p["ideas"] = None
        return p
    except Exception as e:     # noqa: BLE001
        summary(f"⚠️ 다시 시작 계획 1곳을 만들지 못했습니다 ({type(e).__name__})")
        return None


def add_monthly(api, dash, acct: str, rep: dict, a: dict, args, today: dt.date | None = None) -> bool:
    """지난달 보고서가 없거나 숫자를 다시 맞추는 날(8일)이면 만들어 올림. 실패해도 매일 리포트는 이미 올라간 뒤."""
    today = today or dt.date.today()
    ym = month_report.due(today, str(a.get("month") or ""))
    if not ym or not hasattr(dash, "put_monthly"):
        return False
    try:
        m = month_report.fetch(api, acct, ym, settings(args), args.basis, rep.get("account") or {}, (rep.get("diagnosis") or {}).get("todo") or [])
        return bool(m and dash.put_monthly(acct, ym, month_report.finish(month_report.settle(m, today, a.get("monthNext") if a.get("month") == ym else None))).get("ok"))
    except Exception as e:     # noqa: BLE001
        summary(f"⚠️ 월간 보고서 1곳을 만들지 못했습니다 ({type(e).__name__}). 내일 아침 다시 만듭니다")
        return False


def make_plan(api: MetaAds, rep: dict, info: dict, args, cooldown: int | None = None) -> list[dict]:
    ids = [a["id"] for k in ("campaigns", "adsets", "ads") for a in rep.get(k) or []]
    live = api.objects(info["id"], ids, applier.LIVE_FIELDS)
    applier.fit_moves(rep, live)
    return applier.build_plan(rep, live, currency=info.get("currency") or "KRW",
                              min_budget=int(info.get("min_daily_budget") or 0), max_changes=args.max_changes,
                              cooldown_days=applier.COOLDOWN_DAYS if cooldown is None else cooldown)


def apply_mode(args) -> str:
    m = (args.apply_mode or os.environ.get("META_APPLY_MODE", "") or "approve").strip().lower()
    return m if m in applier.MODES else "approve"


def plan_summary(plan: list[dict]) -> str:
    n = sum(1 for x in plan if not x["skip"])
    return f"바꿀 것 {n}건 (끄기 {sum(1 for x in plan if not x['skip'] and x['kind'] == 'pause')} · " \
           f"예산 {sum(1 for x in plan if not x['skip'] and x['kind'] == 'budget')}) · 건너뜀 {len(plan) - n}건"


def save_log(done: list[dict], out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"applied-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def cmd_plan(args, do_apply: bool = False) -> int:
    acct_id = _account_id(args)
    if not acct_id:
        return 1
    mode = apply_mode(args)
    if do_apply and mode == "off":
        summary("⛔ 이 계정은 적용 방식이 '제안만(off)'이라 바꾸지 않습니다.")
        return 1
    if do_apply and not args.yes:
        summary("⛔ 실제로 바꾸려면 --yes 를 붙이세요 (사람이 확인했다는 표시). 바뀔 목록만 보려면 plan.")
        return 1
    api = MetaAds.from_env()
    try:
        rep, info = fetch_report(api, acct_id, args)
        if rep is None:
            summary("⚠️ 최근 28일 성과가 없어 적용할 제안이 없습니다. 샌드박스면 `sandbox-test` 를 쓰세요.")
            return 0
        plan = make_plan(api, rep, info, args)
    except MetaAdsError as e:
        summary(f"❌ 메타 조회 실패 (코드 {e.code}) → {e.hint}")
        return 1
    done = applier.execute(api, plan) if do_apply else []
    rep["plan"], rep["applyMode"], rep["applied"] = plan, mode, do_apply
    for al in rep.get("alerts", []):
        summary(alert_line(al))
    head = f"✅ {'적용 완료' if do_apply else '적용 계획'} ({mode}): {plan_summary(plan)}"
    if do_apply:
        fails = sum(1 for x in plan if str(x.get("result", "")).startswith("실패"))
        head += f" · 적용 {len(done)}건 · 실패 {fails}건"
    summary(head)
    if CI:     # 공개 로그 — 개수만. 되돌리기 기록도 남기지 않으니, 되돌릴 일이 생기면 메타 광고 관리자 '기록'에서 확인
        return 0
    for x in plan:
        print("   " + applier.describe(x) + (f" → {x['result']}" if x.get("result") else ""))
    page, _ = save(rep, Path(args.out))
    if done:
        summary(f"   되돌리기 기록: {save_log(done, Path(args.out))} (run.py undo --log 이 파일)")
    summary(f"   리포트: {page}")
    return 0


def cmd_undo(args) -> int:
    if not args.log:
        summary("❌ --log 에 적용 기록 파일(applied-....json)을 넣어 주세요.")
        return 1
    log = json.loads(Path(args.log).read_text(encoding="utf-8"))
    for line in applier.undo(MetaAds.from_env(), log):
        summary("   " + line)
    return 0


def cmd_sandbox_test(args) -> int:
    """샌드박스는 성과가 0이라, 가상 성과(demo)를 샌드박스의 같은 이름 광고세트에 붙여 적용 · 되돌리기를 시험."""
    acct_id = _account_id(args)
    if not acct_id:
        return 1
    api = MetaAds.from_env()
    daily, recent, prior, _ = demo_data.generate(until=dt.date.today() - dt.timedelta(days=1))
    rep = analyze(daily, recent, prior, settings(args), basis=args.basis, account={"name": "샌드박스", "demo": True})
    try:
        info = api.account(acct_id)
        mine = {a["name"]: a["id"] for a in api.pages(f"act_{acct_id.removeprefix('act_')}/adsets",
                                                       {"fields": "id,name", "limit": 200})}
    except MetaAdsError as e:
        summary(f"❌ 샌드박스 조회 실패 (코드 {e.code}) → {e.hint}")
        return 1
    rep["adsets"] = [{**a, "id": mine[a["name"]]} for a in rep["adsets"] if a["name"] in mine]
    rep["ads"], rep["campaigns"] = [], []
    if not rep["adsets"]:
        summary("⚠️ 샌드박스에 가상 데이터와 같은 이름의 광고세트가 없습니다 (예: 관심사_2030여성).")
        return 1
    try:
        plan = make_plan(api, rep, info, args, cooldown=0)     # 방금 만든 시험용이라 학습 대기 없이
        ids = [x["id"] for x in plan]
        before = api.objects(info["id"], ids, applier.LIVE_FIELDS)
        done = applier.execute(api, plan)
        after = api.objects(info["id"], ids, applier.LIVE_FIELDS)
    except MetaAdsError as e:
        summary(f"❌ 샌드박스 적용 시험 실패 (코드 {e.code}) → {e.hint}")
        return 1
    summary(f"✅ 샌드박스 적용 시험: {plan_summary(plan)} · 적용 {len(done)}건")
    for x in plan:
        b, a = before.get(x["id"], {}), after.get(x["id"], {})
        summary(f"   {x['name']}: 상태 {b.get('status')} → {a.get('status')} · "
                f"하루 예산 {int(b.get('daily_budget') or 0):,} → {int(a.get('daily_budget') or 0):,}"
                + (f" ({x['skip']})" if x["skip"] else ""))
    rep["plan"], rep["applyMode"], rep["applied"] = plan, apply_mode(args), True
    page, _ = save(rep, Path(args.out))
    summary(f"   리포트: {page}")
    if args.keep:
        summary(f"   되돌리기 기록: {save_log(done, Path(args.out))}")
        return 0
    for line in applier.undo(api, done):
        summary("   " + line)
    return 0


def cmd_report(args) -> int:
    acct_id = _account_id(args)
    if not acct_id:
        return 1
    api = MetaAds.from_env()
    try:
        rep, info = fetch_report(api, acct_id, args)
    except MetaAdsError as e:
        summary(f"❌ 메타 성과 조회 실패 (코드 {e.code}) → {e.hint}")
        return 1
    if rep is None:
        summary("⚠️ 최근 28일 성과가 없습니다. 샌드박스(연습용) 계정이면 정상입니다. 리포트 모양은 `demo` 로 확인하세요.")
        return 0
    if CI:     # 공개 로그 — 개수만. 결과 파일도 올리지 않음 (워크플로에서 업로드 안 함)
        summary(f"✅ 분석 완료: 소재 {len(rep['ads'])}개 · 판정 {rep['byVerdict']} · 지친 소재 {len(rep['fatigue'])}개")
        for al in rep.get("alerts", []):
            summary(alert_line(al))
        return 0
    page, ai_used = save(rep, Path(args.out))
    summary(f"✅ 리포트 완료 ({'AI 코멘트' if ai_used else '기본 요약'}): {page}")
    return 0


def cmd_warmup(args) -> int:
    """앱 검수용: 읽기만 하는 가벼운 호출을 천천히 여러 번 (Marketing API Access Tier 는 500회 · 실패 15% 미만 요구).
    아무것도 바꾸지 않습니다. 개발 단계 호출 한도(5분에 약 60회)를 넘지 않게 간격을 둡니다."""
    if not os.environ.get("META_ACCESS_TOKEN", "").strip():
        summary("❌ META_ACCESS_TOKEN 이 없습니다.")
        return 1
    api = MetaAds.from_env()
    try:
        accts = [a["id"] for a in api.ad_accounts() if a.get("id")]
    except MetaAdsError as e:
        summary(f"❌ 광고 계정 목록 실패 (코드 {e.code}) → {e.hint}")
        return 1
    calls = [lambda: api.me()]
    for a in accts[:4]:
        calls += [lambda a=a: api.account(a),
                  lambda a=a: api.get(f"{a}/campaigns", {"fields": "id,status", "limit": 25})]
    ok = fail = 0
    for i in range(max(1, args.calls)):
        try:
            calls[i % len(calls)]()
            ok += 1
        except MetaAdsError as e:
            fail += 1
            if e.code in RETRY_CODES:
                time.sleep(120)          # 한도에 걸리면 쉬었다 이어감
        if i >= 30 and fail > (ok + fail) * 0.1:
            summary(f"❌ 실패가 많아 멈춤: 성공 {ok} · 실패 {fail}")
            return 1
        if (i + 1) % 100 == 0:
            print(f"진행: {i + 1}/{args.calls} (성공 {ok} · 실패 {fail})", flush=True)
        time.sleep(args.interval)
    summary(f"✅ 읽기 호출 끝: 성공 {ok} · 실패 {fail} (메타 검수 화면 반영까지 최대 하루)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="메타 광고 AI 리포트")
    ap.add_argument("mode", choices=["demo", "check", "report", "plan", "apply", "undo", "sandbox-test", "warmup", "sync"])
    ap.add_argument("--account", default="")
    ap.add_argument("--margin", type=float, default=30.0)
    ap.add_argument("--organic", type=float, default=0.0)
    ap.add_argument("--min-clicks", type=int, default=30)
    ap.add_argument("--lead-value", type=float, default=0.0,
                    help="상담 신청 1건이 평균 얼마의 매출이 되는지(원) = 계약률 × 계약 금액. 0 이면 평균 신청 단가와 비교")
    ap.add_argument("--no-vat", action="store_true", help="광고비에 부가세 10%%를 더하지 않음")
    ap.add_argument("--basis", choices=["click", "all"], default="click",
                    help="click = 누르고 산 구매만 인정(기본), all = 메타 화면처럼 보기만 한 구매도 포함")
    ap.add_argument("--out", default="metaads-out")
    ap.add_argument("--yes", action="store_true", help="apply: 사람이 확인했으니 실제로 바꿈")
    ap.add_argument("--apply-mode", default="", help="off | approve | auto (기본: META_APPLY_MODE 또는 approve)")
    ap.add_argument("--max-changes", type=int, default=applier.MAX_CHANGES)
    ap.add_argument("--log", default="", help="undo: 적용 기록 파일")
    ap.add_argument("--keep", action="store_true", help="sandbox-test: 시험 뒤 되돌리지 않음")
    ap.add_argument("--calls", type=int, default=550, help="warmup: 읽기 호출 횟수")
    ap.add_argument("--interval", type=float, default=5.5, help="warmup: 호출 사이 초")
    ap.add_argument("--push", action="store_true", help="demo: 가상 리포트를 홈페이지(운영사 콘솔 → 메타 광고)에 올림")
    args = ap.parse_args(argv)
    return {"demo": cmd_demo, "check": cmd_check, "report": cmd_report, "plan": cmd_plan,
            "apply": lambda a: cmd_plan(a, do_apply=True), "undo": cmd_undo,
            "sandbox-test": cmd_sandbox_test, "warmup": cmd_warmup, "sync": cmd_sync}[args.mode](args)


if __name__ == "__main__":
    sys.exit(main())
