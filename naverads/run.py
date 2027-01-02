#!/usr/bin/env python3
"""네이버 광고 AI 리포트, 매일 자동 실행 (GitHub Actions).

  1) 대행사 API 키로 관리 중인 광고주 목록을 가져와 대시보드(관리자 페이지)에 등록
  2) 관리자 페이지에서 '발송 켜짐'인 고객사마다 최근 14일 성과를 모아 분석
  3) Claude 가 쉬운 말로 코멘트 작성 (분석·추천만, 광고는 바꾸지 않음)
  4) 고객사 전용 대시보드에 올리고, 아침 메일 발송
  5) 대표님께 결과 보고 메일

필요한 GitHub Secrets
  NAVER_API_KEY, NAVER_SECRET_KEY, NAVER_CUSTOMER_ID   네이버 광고시스템 → 도구 → API 사용 관리 (대행사 계정)
  DASHBOARD_URL      유어팀 홈페이지 주소 (예: https://ur-team.com)
  DASHBOARD_TOKEN    홈페이지 운영사 콘솔 → 광고 자동화(/super/ads) 에서 발급한 연동 키
  SMTP_USER, SMTP_PASS, REPORT_TO   (제휴 메일과 같은 값)
  AI 연결: ANTHROPIC_FEDERATION_RULE_ID + ANTHROPIC_ORGANIZATION_ID (ID 페더레이션) 또는 ANTHROPIC_API_KEY
                     (없으면 AI 코멘트 없이 기본 요약만)
선택
  MODE   send(기본) | dry-run(분석만, 업로드·메일 없음) | test(메일을 모두 REPORT_TO 로)
  ONLY   특정 고객 번호만 실행 (쉼표로 여러 개)

공개 저장소이므로 로그에는 고객사 이름·번호·금액을 남기지 않습니다(순번과 개수만).
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import sys
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import dashhttp                                    # noqa: E402
import vault                                       # noqa: E402
from ai import _payload, weekly_memo, write_comment   # noqa: E402
from calibrate import tune                         # noqa: E402
from channels import attach as attach_channels, fetch_store   # noqa: E402
from analyze import Settings, eff_tracked, eff_why, public_text, rule_summary, won    # noqa: E402
from collect import PERIOD_DAYS, add_baseline, build_monthly, build_report, code_faults, weekly_past, previous_month   # noqa: E402
from monthly import SETTLE_DAY, next_todos, settle_note   # noqa: E402
from mailer import (Mailer, build_html, build_monthly_html, build_monthly_text,  # noqa: E402
                    build_text, message, monthly_subject, stop_url, subject_line)
from naver_api import NaverAds, NaverAdsError      # noqa: E402
from accounts import dashboard_accounts, load_accounts, nothing_enabled   # noqa: E402

KST = dt.timezone(dt.timedelta(hours=9))
CLIENT_BUDGET_S = 20 * 60  # 고객 한 곳에 쓸 수 있는 시간 (넘으면 그 고객만 실패로 두고 다음 고객으로)
PARTIAL_EXIT = 3          # 일부 고객만 실패, 예비 실행이 다시 돌게 하되 '멈춤' 비상 메일은 보내지 않음


def log(msg: str) -> None:
    print(f"[{dt.datetime.now(KST):%H:%M:%S}] {public_text(msg)}", flush=True)      # 누구나 볼 수 있는 기록


def env(name: str, required: bool = True) -> str:
    v = os.environ.get(name, "").strip()
    if required and not v:
        sys.exit(f"환경변수 {name} 가 없습니다. GitHub → Settings → Secrets 에 넣어주세요.")
    return v


def link_base(dash) -> str:
    """메일 · 알림톡에 넣는 고객 링크의 앞부분. REPORT_LINK_BASE(예: https://ads.ur-team.com)가 있으면 그 주소로,
    자동 실행이 홈페이지와 주고받는 길(DASHBOARD_URL)은 그대로 두고 고객에게 보이는 주소만 바꿈."""
    v = (os.environ.get("REPORT_LINK_BASE") or "").strip().rstrip("/")
    return v if v.startswith("https://") else dash.url


class Dashboard:
    """유어팀 홈페이지의 광고 자동화 연동 API (/ads/api)."""

    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token

    def call(self, method: str, path: str, body=None):
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
            "User-Agent": "ads-report-bot",
        })
        # 돈이 드는 알림톡 보내기는 다시 부르지 않음 (홈페이지가 이미 보냈는데 응답만 끊겼으면 두 번 감)
        retry_ok = not (method == "POST" and "/notify/" in path)
        for attempt in range(3):
            try:
                with dashhttp.urlopen(req, timeout=60) as r:      # 홈페이지가 주소를 옮겨도 같은 요청으로 따라감
                    raw = r.read().decode()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code >= 500 and attempt < 2 and retry_ok:
                    time.sleep(3)
                    continue
                raise RuntimeError(f"홈페이지 {method} {path.split('/')[3] if path.count('/') > 2 else path} → HTTP {e.code}"
                                   + (" (연동 키를 확인하세요)" if e.code == 401 else "")) from None
            except urllib.error.URLError:
                if attempt < 2 and retry_ok:
                    time.sleep(3)
                    continue
                raise

    def sync_clients(self, clients: list[dict], mode: str = "", agency: dict | None = None) -> dict:
        # 실제 발송(send) 실행이면 홈페이지에 그렇다고 알림, 홈페이지가 '오늘 발송 실행이 다녀갔나'를 이것으로 판단
        return self.call("POST", "/ads/api/clients/sync" + ("?mode=send" if mode == "send" else ""),
                         {"clients": clients, **({"agency": agency} if agency else {})})

    def put_report(self, cid: str, report: dict) -> None:
        res = self.call("PUT", f"/ads/api/reports/{cid}", report) or {}
        carry_plan(report, res.get("plan") if isinstance(res, dict) else None)
        mc = res.get("modeChanged") if isinstance(res, dict) else None
        if isinstance(mc, dict):
            # 판단 기준이 바뀐 날 (12-19 한 고객처럼 전환이 잡히기 시작하면 효율 → 이익), 매일 점검이 이 줄을 봄
            log(f"  ⚠ 판단 기준 바뀜: {str(mc.get('fromName', ''))[:20]} → {str(mc.get('toName', ''))[:20]}")

    def notify(self, cid: str, payload: dict) -> dict:
        """알림톡 (홈페이지의 알림톡 기능으로 발송). 템플릿 승인 전이면 {ok: False, reason}."""
        return self.call("POST", f"/ads/api/notify/{cid}", payload) or {}

    def actions(self, since: str) -> list[dict]:
        return (self.call("GET", f"/ads/api/actions?since={since}") or {}).get("actions", [])

    def put_tuning(self, cid: str, tuning: dict) -> None:
        self.call("PUT", f"/ads/api/clients/{cid}/tuning", tuning)

    def put_run_summary(self, data: dict) -> None:
        """실제 실행 결과(묶음별 분석 · 실패 · 자동 운영 수), 콘솔 맨 위 '오늘 아침 실행 결과' 한 줄."""
        self.call("PUT", "/ads/api/run-summary", data)

    def mark_sent(self, cid: str, day: str) -> None:
        self.call("PUT", f"/ads/api/clients/{cid}/sent", {"date": day})

    def leads(self, cid: str, since: str, until: str) -> dict:
        """우리 문의 추적(홈페이지 코드)의 키워드별 문의 요약."""
        return self.call("GET", f"/ads/api/leads/{cid}?since={since}&until={until}") or {}

    def put_monthly(self, cid: str, month: str, report: dict) -> None:
        self.call("PUT", f"/ads/api/reports/{cid}/monthly/{month}", report)


FREQUENCIES = ("daily", "weekly", "monthly")


def carry_plan(report: dict, carried) -> None:
    """홈페이지가 어제 저장본과 맞춰 준 '처음 나온 날 · 며칠째'를 메일용 리포트에도 붙임."""
    if not isinstance(carried, dict):
        return
    for p in report.get("plan") or []:
        c = carried.get(p.get("id"))
        if isinstance(c, dict):
            p["firstSeen"] = c.get("firstSeen", p.get("firstSeen"))
            p["pendingDays"] = int(c.get("pendingDays") or 0)


def mark_sent_safely(dash, cid: str, day: str) -> bool:
    """'오늘 보냄' 기록, 한 번 다시 해 보고, 그래도 안 되면 False."""
    for i in range(2):
        try:
            dash.mark_sent(cid, day)
            return True
        except Exception:  # noqa: BLE001
            time.sleep(2 * (i + 1))
    return False


def unmark_sent_safely(dash, cid: str) -> None:
    """메일을 못 보냈을 때 '오늘 보냄'을 되돌림 (오래된 날짜로 덮어 다음 실행이 다시 보내게)."""
    try:
        dash.mark_sent(cid, "2000-01-01")
    except Exception:  # noqa: BLE001
        pass


def is_mail_day(freq: str, today: dt.date, alerts: list[dict]) -> bool:
    """매일 / 주 1회(월요일) / 월 1회(월말 보고서만). 급한 이상 신호(높음)는 주기와 상관없이 바로 보냅니다."""
    if freq not in FREQUENCIES or freq == "daily":
        return True
    if any(a.get("level") == "높음" for a in alerts):
        return True
    return freq == "weekly" and today.weekday() == 0


def resting_now(conf: dict, report: dict) -> bool:
    """콘솔에서 '쉬는 중'으로 표시한 고객이고 어제도 광고비가 안 나갔으면 True, 매일 '멈췄다'는 메일을 보내지 않게."""
    daily = report.get("daily") or []
    return bool(conf.get("resting")) and not (daily and float(daily[-1].get("cost") or 0) > 0)


def monthly_target(today: dt.date) -> tuple[int, int] | None:
    """매월 1일에 지난달 보고서. MONTH=YYYY-MM 이나 MONTHLY=1 로 강제할 수 있습니다."""
    forced = os.environ.get("MONTH", "").strip()
    if forced:
        import re
        mt = re.fullmatch(r"(20\d\d)-(0[1-9]|1[0-2])", forced)
        if not mt:
            sys.exit(f"MONTH 는 2026-11 처럼 '연도-월' 로 넣어주세요: {forced[:20]}")
        return int(mt.group(1)), int(mt.group(2))
    if today.day == 1 or os.environ.get("MONTHLY", "").strip() in ("1", "true"):
        return previous_month(today)
    return None


ZERO_WARN = ("⚠️ 오늘 아침 분석한 광고 계정이 0곳입니다, 자동 운영도 아무 고객에게 돌지 않았습니다. "
             "홈페이지 광고 화면에서 고객 카드의 'AI 관리'가 켜져 있는지, 고객별 네이버 키 · 대행사 키가 있는지 확인해 주세요.")


def report_zero(today: dt.date) -> None:
    """분석할 계정이 하나도 없는 날, 조용히 끝내지 않고 운영사 결과 메일 · 콘솔에 경고 (첫 묶음만)."""
    shard, shards = shard_of(os.environ)
    if shard != 0:
        return
    text = f"{ZERO_WARN}\n네이버 광고 리포트 {today}, 대상 0곳"
    if os.environ.get("SUMMARY_FILE"):
        write_summary_file(os.environ["SUMMARY_FILE"], text, text)
    url, token = os.environ.get("DASHBOARD_URL", "").strip(), os.environ.get("DASHBOARD_TOKEN", "").strip()
    if url and token:
        try:
            Dashboard(url, token).put_run_summary({"date": today.isoformat(), "shard": 0, "shards": shards, "total": 0, "targets": 0})
        except Exception as e:  # noqa: BLE001
            log(f"실행 결과 알리기 실패 ({type(e).__name__})")


def apply_learning(configs: dict, learning: dict | None) -> str:
    """그림자 운영 채점(모든 업체)으로 홈페이지가 계산한 조정값을 이번 실행의 판단 기준(tuning)에 더함, 저장하지 않음."""
    if not isinstance(learning, dict):
        return ""
    import analyze
    up, down = float(learning.get("upAdj") or 0), float(learning.get("downAdj") or 0)
    got = []
    if learning.get("effDownStrict"):         # 매출 모르는 계정의 '감액'이 자주 틀림 → 클릭 30번부터만, 묶어서 판단하지 않음
        analyze.EFF_DOWN_MIN_CLICKS, analyze.EFF_GROUP_POOL = 0, 0
        got.append("효율 감액 엄격하게")
    if learning.get("effUpOff"):              # '증액'이 자주 틀림 → 쉼
        analyze.EFF_UP = False
        got.append("효율 증액 쉼")
    if not (up or down):
        return " · ".join(got)
    for conf in configs.values():
        t = dict(conf.get("tuning") or {}) if isinstance(conf.get("tuning"), dict) else {}
        t["upRatio"] = round(min(2.0, max(1.05, float(t.get("upRatio") or 1.3) + up)), 3)
        t["downRatio"] = round(min(0.95, max(0.4, float(t.get("downRatio") or 0.7) + down)), 3)
        conf["tuning"] = t
    return " · ".join([f"증액 문턱 {up:+.2f} · 감액 문턱 {down:+.2f}", *got])


def drop_text(pulse: dict) -> str:
    return ", ".join(f"{x.get('name')} {x.get('usual')}곳 → {x.get('left')}곳" for x in pulse.get("dropped") or [])


def pulse_line(pulse: dict | None) -> str:
    """작동 점검(홈페이지 featurePulse): 기능마다 최근 리포트에서 결과가 나온 업체 수. 오류 없이 조용히 안 도는 기능을 찾음 (개수만)."""
    if not isinstance(pulse, dict) or not isinstance(pulse.get("list"), list):
        return f"작동 점검: 읽지 못함 {(pulse or {}).get('error', '') if isinstance(pulse, dict) else ''}".rstrip()
    dead = pulse.get("dead") or []
    return (f"작동 점검 (업체 {pulse.get('clients')}곳): " + (f"⚠ 한 곳도 안 나옴: {', '.join(dead)}" if dead else "조용히 멈춘 기능 없음")
            + (" · ⚠ 일부 업체에서 사라짐: " + drop_text(pulse) if pulse.get("dropped") else "")
            + " · " + " ".join(f"{x.get('name')} {x.get('n')}/{x.get('of')}" + "," for x in pulse["list"]).rstrip(","))


def fail_why(e: BaseException) -> str:
    """고객 한 곳이 실패한 까닭: key(열쇠 · 권한) · busy(네이버가 바쁨 · 응답 늦음) · other. 홈페이지 콘솔에 고객 이름과 함께 보임 (공개 로그에는 안 남김)."""
    status = e.status if isinstance(e, NaverAdsError) else 0
    if status in (401, 403):
        return "key"
    return "busy" if status == 429 or status >= 500 or isinstance(e, TimeoutError) else "other"


def is_managed(conf: dict) -> bool:
    """'AI 관리'(매일 아침 분석 · 자동 운영 대상). 홈페이지가 아직 이 칸을 안 주면(예전 판) 메일 발송 켜짐으로 대신."""
    conf = conf or {}
    return bool(conf.get("managed")) if "managed" in conf else bool(conf.get("enabled"))


RUN_STARTED = time.time()
RUN_BUDGET_S = int(os.environ.get("RUN_BUDGET_S", str(150 * 60)))   # 묶음 하나의 작업 시간 한도 (GitHub 은 3시간에 끊음)


def main() -> None:
    mode = os.environ.get("MODE", "send").strip() or "send"
    if mode not in ("send", "dry-run", "test"):
        sys.exit(f"MODE 는 send / dry-run / test 중 하나여야 합니다: {mode}")
    today = dt.datetime.now(KST).date()
    log(f"시작, 모드 {mode}, 기준일 {today}")
    for name, label in (("HOURLY_PROFILE_FILE", "hourly"), ("AI_CACHE_FILE", "ai-cache")):
        if os.environ.get(name):
            vault.relock(os.environ[name], label)

    web_accounts, web_note = dashboard_accounts(everyone=mode == "test")
    if web_note:
        log(web_note)
    if nothing_enabled(os.environ, web_accounts, web_note):
        msg = "AI 관리가 켜진 광고 계정이 없습니다, 홈페이지 광고 화면의 고객 카드에서 'AI 관리 켜기'를 눌러 주세요. (할 일 없음)"
        log(msg)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
                f.write(msg + "\n")
        if mode == "send":
            report_zero(today)
        return
    try:
        accounts = load_accounts(make=NaverAds, extra=web_accounts)
    except NaverAdsError as e:
        sys.exit(f"네이버 API 접속 실패 ({e.status}). API 키·비밀키·고객번호를 확인해주세요.")
    clients = [{k: c[k] for k in ("id", "name", "loginId")} for c in accounts.clients]
    for note in accounts.notes:
        log(note)
    log(f"관리 중인 광고주 {len(clients)}곳")
    from naver_api import load_report_store
    n_store = load_report_store(os.environ.get("REPORT_STORE_FILE", ""), os.environ.get("DASHBOARD_TOKEN", ""))
    if n_store:
        log(f"지난날 네이버 보고서 보관함 {n_store}개")
    ag = getattr(accounts, "agency", {}) or {}
    if ag and not ag.get("loginId"):
        # 대행사 아이디가 안 왔을 때, 네이버가 준 칸 이름만 남김 (값은 남기지 않음 · 공개 로그)
        log(f"모양 관리 중인 광고주 목록 칸={','.join(ag.get('keys') or []) or '없음'}")

    dash = None
    configs: dict[str, dict] = {}
    no_key: list[dict] = []          # 열 열쇠가 없어 시작도 못 하는 고객
    manual_ids: set[str] = set()     # 홈페이지에서 직접 추가한 계정 (대행사 키로 못 열 수도 있음)
    if mode != "dry-run":
        dash = Dashboard(env("DASHBOARD_URL"), env("DASHBOARD_TOKEN"))
        res = dash.sync_clients(clients, mode, accounts.agency) or {}
        configs = res.get("clients", {})
        log(f"대시보드 등록: 새 고객 {res.get('added', 0)}곳 · AI 관리 {sum(1 for c in configs.values() if is_managed(c))}곳 · 메일 발송 켜짐 {sum(1 for c in configs.values() if c.get('enabled'))}곳")
        # 홈페이지 '고객 추가'로 손으로 넣은 광고 계정, 네이버 목록에 안 떠도, 발송을 켰고 대행사 키가 있으면 그 키로 봄
        known = {c["id"] for c in clients}
        manual = [cid for cid, conf in configs.items() if (is_managed(conf) or mode == "test") and cid not in known and cid.isdigit()]
        manual_ids.update(manual)
        if manual and accounts.has_default:
            clients += [{"id": cid, "name": configs[cid].get("name") or cid, "loginId": ""} for cid in manual]
            log(f"직접 추가한 광고 계정 {len(manual)}곳도 대행사 키로 봅니다")
        elif manual:
            log(f"직접 추가한 광고 계정 {len(manual)}곳은 키가 없어 건너뜀, 고객 링크 ⚙ 설정에서 그 계정의 키를 넣어 주세요")
            no_key = [{"id": cid, "why": "key"} for cid in manual if is_managed(configs[cid])]
        # 시험 실행은 발송을 켜지 않은 고객까지 모두 (메일은 전부 REPORT_TO 로만, 광고는 안 바꿈), 발송부터 켜지 않아도 미리 보게
        # 매일 아침은 'AI 관리'가 켜진 모든 고객을 분석 · 자동 운영, 메일은 '리포트 · 메일 발송'이 켜진 고객에게만
        # 콘솔에서 삭제한 고객은 네이버 목록에 남아 있어도 설정이 오지 않음, 시험 실행에서도 뺌
        targets = [c for c in clients if c["id"] in configs] if mode == "test" else [c for c in clients if is_managed(configs.get(c["id"], {}))]
    else:
        targets = clients[:3]   # 미리보기: 앞의 3곳만 분석

    acts: list[dict] = []
    if dash:
        mine = {c["id"] for c in pick_shard(clients, *shard_of(os.environ))}   # 기준값 조정도 내 묶음 고객만 (겹쳐 쓰지 않게)
        if mode == "send":     # 시험 실행이 다음 날 자동 운영 기준값을 바꾸지 않게
            acts = auto_tune(dash, {k: v for k, v in configs.items() if k in mine}, today, all_configs=configs)
        else:                  # 시험은 조치 기록만 읽음 (주간 보고 미리보기용)
            try:
                acts = dash.actions((today - dt.timedelta(days=120)).isoformat())
            except Exception:  # noqa: BLE001
                acts = []
        # 업체 간 학습 조정은 기준값 저장(auto_tune) 뒤에 이번 실행에만 더함, 먼저 더하면 저장돼 매일 쌓였음
        learned = apply_learning(configs, res.get("learning"))
        lb = (res.get("learning") or {}).get("basis") or {}
        log(f"업체 간 학습: 기록 {int((res.get('learning') or {}).get('recorded') or 0)}개 · 채점 "
            + (" · ".join(f"{k} {int(v or 0)}" for k, v in lb.items()) or "없음") + f" · 반영: {learned or '아직 없음 (종류마다 채점 20개부터)'}")

    total_targets = len(targets)          # 묶음으로 나누기 전 전체, 0곳이면 경고 (예전엔 '할 일 없음'으로 조용히 끝남)
    only = {x.strip() for x in os.environ.get("ONLY", "").split(",") if x.strip()}
    if only:
        targets = [c for c in targets if c["id"] in only]
    shard, shards = shard_of(os.environ)
    if shards > 1:
        targets = pick_shard(targets, shard, shards)
        log(f"묶음 {shard + 1}/{shards}: {len(targets)}곳")

    mailer = None
    if mode != "dry-run":
        mailer = Mailer(env("SMTP_USER"), env("SMTP_PASS"))
    report_to = env("REPORT_TO", required=False)

    month = monthly_target(today)
    if month:
        log(f"월말 보고서도 만듭니다: {month[0]}-{month[1]:02d}")
    results = []             # 운영사 결과 메일에 넣는 줄
    shown: dict[int, str] = {}      # 그중 공개 기록에는 다르게 적을 줄 (results 의 자리: 글)
    fails: list[dict] = []      # 분석하지 못한 고객과 까닭 (건너뜀도 넣음: 권한이 끊긴 고객이 아무 데도 안 보이던 것)
    failed = 0
    done_n = auto_n = skip_n = 0
    failed_partial = 0      # 일일 처리는 됐지만 일부(월간 보고서)가 실패
    force = os.environ.get("FORCE_RESEND", "").strip() in ("1", "true")    # 사람이 손으로 돌린 send, 다시 보내려는 것
    probed = False
    shapes_logged: set[str] = set()
    for n, client in enumerate(targets, 1):
        # 묶음 하나는 3시간에 끊김, 2시간 반이 넘으면 남은 고객은 예비 실행(1시간 뒤)이 이어서 하게 깔끔히 멈춤
        if time.time() - RUN_STARTED > RUN_BUDGET_S:
            rest = len(targets) - n + 1
            results.append(f"{n}번째부터 {rest}곳: 시간이 모자라 이번엔 멈춤, 예비 실행이 이어서 처리")
            log(f"시간 한도, 남은 {rest}곳은 예비 실행으로")
            failed_partial += 1
            break
        conf = configs.get(client["id"], {})
        if mode == "send" and not force and conf.get("sentOn") == today.isoformat():
            # 앞 실행이 도중에 멈춰 예비 실행이 다시 돌 때 두 번 안 가게. 다만 month 칸으로 월말 보고서를 다시 만들라고 했으면 그것만 함
            line = f"{n}번째: 오늘 이미 보냄, 건너뜀"
            if dash and os.environ.get("BACKTEST") in ("1", "true"):      # 손으로 learn 을 켠 실행, 메일 없이 학습만
                try:
                    lapi = accounts.api_for(client["id"])
                    lapi.deadline = time.time() + CLIENT_BUDGET_S
                    lrep = build_report(lapi, client, Settings.from_dict(conf), today, use_ai=False, backtest_today=True)
                    if apply_sim_tune(dash, client["id"], conf, lrep.get("simTune")):
                        line += " · 학습으로 기준 조정"
                    else:
                        line += " · 학습 (기준 그대로)"
                except Exception as e:  # noqa: BLE001
                    line += f" · 학습 실패({type(e).__name__})"
            # month 칸으로 월말 보고서를 다시 만들 때, 이미 오늘 받은 고객에게는 ONLY 로 고른 고객만 다시 보냄
            # (예전: 한 곳만 실패해도 다시 돌리면 이미 받은 모든 고객에게 월말 보고서가 또 감)
            if month and os.environ.get("MONTH", "").strip() and client["id"] in only:
                try:
                    mapi = accounts.api_for(client["id"])
                    mapi.deadline = time.time() + CLIENT_BUDGET_S
                    mnote = send_monthly(dash, mailer, mapi, {**client, "name": conf.get("name") or client["name"]},
                                         conf, Settings.from_dict(conf), month,
                                         customer_emails(conf), stop=True)   # 발송을 끈 고객은 보고서만 다시 만들고 메일은 안 보냄
                except Exception as e:  # noqa: BLE001
                    mnote = f" · 월간 보고서 실패({type(e).__name__})"
                line += " (일일 메일)" + mnote
                if "실패" in mnote:
                    failed_partial += 1
            results.append(line)
            skip_n += 1
            continue
        s = Settings.from_dict(conf)
        client = {**client, "name": conf.get("name") or client["name"]}
        try:
            api = accounts.api_for(client["id"])
            api.deadline = time.time() + CLIENT_BUDGET_S       # 여러 고객이 같은 키(같은 연결)를 쓰므로 고객마다 새로 정함
            before = api.calls
            api.report_wait_s, api.report_jobs, api.report_late, api.report_hits = 0.0, 0, 0, 0
            api.call_kinds = {}
            t0 = time.time()                                  # 고객 한 곳에 걸린 시간 (느린 날 어디서 늦는지 보이게)
            pre_diags: list[str] = []
            side_failed: list[str] = []                       # 빠진 곁가지 계산 이름
            # 리포트 판정 기간(어제까지 PERIOD_DAYS 일)과 같은 기간으로, 기간이 다르면 실매출 비교가 틀어짐
            store = fetch_store(client["id"], today - dt.timedelta(days=PERIOD_DAYS), today - dt.timedelta(days=1),
                                pre_diags)
            if store and store.get("cancelRate") and conf.get("refundRate") in (None, ""):
                s.refund = round(store["cancelRate"] * 100, 1)   # 스마트스토어 실제 취소·반품률 자동 반영
            lead_fetch = ((lambda a, b, _c=client["id"]: dash.leads(_c, a, b)) if dash and conf.get("track") else None)
            report = build_report(api, client, s, today, use_ai=mode != "dry-run",
                                  backtest_today=today.weekday() == 0 or os.environ.get("BACKTEST") in ("1", "true"),
                                  leads=lead_fetch,
                                  # AI 새 문구 · 홍보 문구 · 새 키워드 찾기는 확장 운영이 켜진 업체만 (시험 실행은 그대로 보여 줌)
                                  creative_ai=mode == "test" or bool(conf.get("autopilot") and conf.get("autopilotPlus")))
            report.setdefault("diagnostics", []).extend(pre_diags)
            hourly = report.pop("hourlyRaw", None)
            side(report, side_failed, "시간대별 평소 값 저장", lambda: save_hourly(client["id"], hourly))
            side(report, side_failed, "점검 메모 기록", lambda: log_diagnostics(report, shapes_logged))
            report["settings"]["refund"] = s.refund
            side(report, side_failed, "다른 채널 합치기", lambda: attach_channels(report, conf, s, store=store, store_fetched=True))   # 메타·구글·스마트스토어
            if conf.get("startedAt"):
                side(report, side_failed, "서비스 전 성과 비교", lambda: add_baseline(api, report, conf["startedAt"], s))
            report.pop("_campaign_ids", None)
            if conf.get("autopilot"):
                past = side(report, side_failed, "성적표용 지난 기록", lambda: weekly_past(api, client["id"], conf.get("autopilotOnAt"), today, s.vat))
                if past is not None:
                    report["weeklyPast"] = past
                    log(f"  성적표: 켜기 전 {len(past)}주 읽음 (평소 흔들리는 폭)")
            if mode == "send":
                side(report, side_failed, "학습한 기준 저장", lambda: apply_sim_tune(dash, client["id"], conf, report.get("simTune")))
            if os.environ.get("NAVER_DATALAB_ID"):   # 수요 예측, 매일 (예전엔 월요일만이라 리포트의 안내가 화요일이면 사라졌음)
                try:
                    from demand import demand_for
                    dm = demand_for(report, today)
                    if dm:
                        report["demand"] = dm
                        if dm.get("advice"):
                            report.setdefault("insights", []).append({"type": "budget", "title": "검색 수요 예측", "detail": dm["advice"]})
                except Exception as e:  # noqa: BLE001
                    report.setdefault("diagnostics", []).append(f"수요 예측 실패: {type(e).__name__}")
                    if getattr(e, "code", 0) in (401, 403):
                        log("  수요 예측: 네이버가 열쇠를 거절함, " + (
                            "네이버 클라우드 NAVER API HUB 의 Application 에 '검색어 트렌드' 가 선택됐는지와 콘솔 열쇠 칸의 값을 확인해야 함"
                            if os.environ.get("NAVER_DATALAB_HUB") == "1" else
                            "운영사 콘솔 열쇠 칸에 '네이버 API HUB' 키(네이버 클라우드)를 넣어야 함"))
            brief = conf.get("setupBrief") if isinstance(conf.get("setupBrief"), dict) else None
            if brief and brief.get("business") and (mode == "test" or str(brief.get("at", ""))[:10] >= (today - dt.timedelta(days=2)).isoformat()
                                                   or not report.get("campaigns")):
                try:          # 세팅안, 운영사가 업종 · 지역을 적은 고객만 (적은 뒤 이틀 동안 · 시험 실행 · 캠페인이 없는 계정)
                    from plan_setup import build_setup_draft
                    have = {str(i.get("name", "")).replace(" ", "").lower() for i in report.get("items") or []}
                    draft = build_setup_draft(api, client["id"], brief, have)
                    if draft:
                        report["setupDraft"] = draft
                except Exception as e:  # noqa: BLE001
                    report.setdefault("diagnostics", []).append(f"세팅안 실패: {type(e).__name__}")
            # API 모양 확인은 손으로 켤 때만 (PROBE=1), 공개 로그에 한 계정의 작은 숫자(입찰가 등)가 찍혀서 기본은 끔.
            # 매일 필요한 모양 확인은 운영사만 보는 점검 메모(collect.shape_probe)로 옮겼음
            if mode in ("test", "send") and not probed and os.environ.get("PROBE", "0") == "1" and not os.environ.get("GITHUB_ACTIONS"):
                probed = True
                try:
                    import json as _json
                    from probe import probe
                    camp = next((c for c in report.get("campaigns") or [] if c.get("id")), None)
                    grp = next((i.get("adgroupId") for i in report.get("items") or [] if i.get("adgroupId")), None)
                    if camp and grp:
                        for label, sh in probe(api, client["id"], camp["id"], grp):
                            log(f"API 모양 · {label}: {_json.dumps(sh, ensure_ascii=False)[:3000]}")
                except Exception as e:  # noqa: BLE001
                    log(f"API 모양 읽기 실패 ({type(e).__name__})")
            if not report.get("summary"):
                report["summary"] = side(report, side_failed, "요약 글", lambda: rule_summary({**report, "items": _items(report)}, s, "키워드")) or []
            # 메일 발송이 꺼진 고객은 AI 글(코멘트 · 주간 우선순위)을 쓰지 않음, 읽을 사람이 없는 글에 매일 AI 비용을 쓰지 않게.
            # 판단 · 자동 운영 · 제외 키워드 같은 분석용 AI 는 그대로 (숫자 요약은 남김)
            writes = mode == "test" or (mode == "send" and bool(conf.get("enabled")))
            comment = side(report, side_failed, "AI 코멘트", lambda: write_comment(report)) if writes else None
            report["aiComment"] = comment or ""
            lines = comment.splitlines() if comment else report["summary"]
            if today.weekday() == 0 and writes:                    # 월요일: AI 마케터의 '이번 주 우선순위 3가지'
                memo = side(report, side_failed, "주간 우선순위", lambda: weekly_memo(_payload(report)))
                if memo:
                    report["weeklyMemo"] = memo
                    lines = ["📌 이번 주 우선순위 (AI 마케터)"] + memo.splitlines() + [""] + list(lines)
            log(f"{n}번째: 분석 완료 (항목 {report['itemCount']}개, API {api.calls - before}회, AI {'O' if comment else 'X'})"
                + f" · 걸린 시간 {elapsed_label(time.time() - t0)}"
                + top_calls(api.call_kinds)
                + (f" · 네이버 보고서 {api.report_jobs}개 기다림 {int(api.report_wait_s)}초" if api.report_jobs else "")
                + (f" · 못 받은 보고서 {api.report_late}개" if api.report_late else "")
                + (f" · 보관함에서 꺼낸 보고서 {api.report_hits}개" if getattr(api, "report_hits", 0) else ""))
            side(report, side_failed, "판정 개수 기록", lambda: log_counts(report, conf))

            if mode == "dry-run":
                results.append(f"{n}번째: 미리보기 OK, 항목 {report['itemCount']}개")
                if n == 1:
                    Path("dry-run-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
                continue

            dash.put_report(client["id"], report)
            auto_line, auto_faults = "", []
            # 자동 운영(마케터 모드), 실제 발송 때만(test 는 계정을 안 바꿈). '다시 보내기'(resend)는 메일만 다시, 계정은 또 바꾸지 않음
            stage = side(report, side_failed, "자동 운영 며칠째", lambda: autopilot_stage(conf, today, report.get("mode") or ""), "") if conf.get("autopilot") else ""
            if mode == "send" and conf.get("autopilot") and not force:
                auto_line = run_autopilot(dash, client["id"], auto_faults)
                if auto_line:
                    lines = [auto_line] + list(lines)
            if stage == "start":
                lines = [f"🚀 오늘부터 AI 마케터가 손해 줄이기만 하던 {warmup_days(report.get('mode') or '') // 7}주를 마치고, 잘 되는 광고에 광고비를 더 싣는 일도 시작합니다. "
                         "바꾼 것은 모두 리포트의 조치 기록에 남고, 거기서 되돌리거나 담당자에게 말씀하시면 됩니다."] + list(lines)
            elif stage.startswith("warm"):
                lines = [f"자동 운영 첫 {warmup_days(report.get('mode') or '') // 7}주 ({stage[4:]}일째 / {warmup_days(report.get('mode') or '')}일), 이 기간엔 손해 나는 광고를 줄이는 일만 하고, 광고비를 늘리는 조치는 하지 않습니다."] + list(lines)
            if today.weekday() == 0:                               # 월요일: 주간 마케터 보고를 맨 위에
                wk = side(report, side_failed, "주간 보고 줄", lambda: weekly_lines(acts, client["id"], today, report.get("mode") or "profit"))
                if wk:
                    lines = wk + list(lines)
            link = f"{link_base(dash)}/ads/r/{conf.get('token', '')}"
            emails = [e.strip() for e in str(conf.get("email", "")).replace(";", ",").split(",") if e.strip()]
            mail_off = mode == "send" and not conf.get("enabled")      # 분석 · 관리는 하되 고객 메일은 발송을 켠 고객만
            if mail_off:
                emails = []
            if mode == "test":
                emails = [report_to] if report_to else []
            freq = conf.get("frequency", "daily")
            alert_n = len(report.get("alerts", []))
            mail_day = mode == "test" or is_mail_day(freq, today, report.get("alerts", []))
            note = ""
            rest = mode == "send" and resting_now(conf, report)
            will_mail = bool(emails and report["totals"]["cost"] > 0 and mail_day and not rest)
            # 메일 · 알림톡을 보내기 '전에' 오늘 보냄을 먼저 남김, 보낸 뒤 기록이 실패하면 예비 실행이 같은 메일 · 유료 알림톡을 또 보냄.
            # 기록을 못 하면 이번엔 보내지 않음(다음 실행이 보냄). 보내다 실패하면 기록을 되돌림.
            reserved = False
            if will_mail and mode == "send" and dash:
                reserved = mark_sent_safely(dash, client["id"], today.isoformat())
                if not reserved:
                    will_mail = False
                    note = "보냄 기록 실패로 이번엔 메일을 보내지 않음 (다음 실행이 보냄) · "
                    failed_partial += 1
            if will_mail:
                weekly = freq == "weekly" and not any(a.get("level") == "높음" for a in report.get("alerts", []))
                subj = subject_line(report, client["name"], today, weekly)
                try:
                    mailer.send(message(", ".join(emails), subj,
                                        build_html(report, link, lines, "weekly" if weekly else "daily", bool(conf.get("autopilot"))),
                                        build_text(report, link, lines),
                                        stop_url(link) if mode == "send" else ""), emails)   # 시험 메일은 운영사가 받으므로 넣지 않음
                except Exception:
                    if reserved:
                        unmark_sent_safely(dash, client["id"])     # 못 보냈으니 다음 실행이 다시 보내게
                    raise
                note = f"메일 {len(emails)}통" + (" (주간)" if weekly else "")
                note += send_alimtalk(dash, client["id"], conf, mode,
                                      "alert" if alert_n else ("weekly" if weekly else "daily"),
                                      subj, alimtalk_lines(report, lines), link)
                time.sleep(3)
            elif mail_off and not note and dash and today.weekday() == 0 and conf.get("alimtalk") and conf.get("phone"):
                # 메일 발송을 끈 고객 중 알림톡에 동의한 사장님께만, 월요일 '이번 주 AI 가 한 일' 한 통.
                # (메일을 켰는데 주기 · 광고비 0 · 주소 없음으로 건너뛴 고객에겐 안 감.) 유료 알림톡이라 '오늘 보냄'을 먼저 남김
                wk = weekly_lines(acts, client["id"], today, report.get("mode") or "profit")
                if wk:
                    reserved = mark_sent_safely(dash, client["id"], today.isoformat())
                    if reserved:
                        note = "메일 생략(발송 꺼짐) · 주간 카톡 요약" + send_alimtalk(
                            dash, client["id"], conf, mode, "weekly", f"[이번 주 AI 마케터 보고] {client['name']} 님",
                            alimtalk_lines(report, [x.replace("[주간 보고] ", "") for x in wk]), link)
                    else:
                        note = "보냄 기록 실패로 이번엔 주간 카톡을 보내지 않음 (다음 실행이 보냄) · "
                        failed_partial += 1
            if not note:
                note = ("메일 생략: " + ("발송 꺼짐" if mail_off else "주소 없음" if not emails else "쉬는 중" if rest else "광고비 0" if report["totals"]["cost"] <= 0
                                       else f"발송 주기({freq})가 아님"))

            # 메일을 안 보내는 날도 '오늘 처리함'을 남김 (예비 실행이 같은 고객을 다시 처리하지 않게)
            if mode == "send" and dash and not reserved and not note.startswith("보냄 기록 실패"):
                if not mark_sent_safely(dash, client["id"], today.isoformat()):
                    log(f"{n}번째: 보냄 기록 실패")

            due = month or missed_month(today, conf)
            if due:   # 월말 보고서, 실패해도 이 고객의 일일 처리는 성공으로 둠 (실패는 따로 세어 알림)
                mnote = send_monthly(dash, mailer, api, client, conf, s, due, emails, stop=mode == "send", tracking=report.get("tracking"),
                                     todos=next_todos(report, due, today), today=today)
                note += mnote
                if "실패" in mnote:
                    failed_partial += 1
            elif mode == "send" and dash and (old := redo_month(today, report["totals"].get("conv") or 0)):
                note += send_monthly(dash, mailer, api, client, conf, s, old, [], tracking=report.get("tracking"), todos=next_todos(report, old, today), today=today).replace("월간 보고서", f"{old[1]}월 보고서 다시")   # 메일은 안 보냄
            done_n += 1
            if auto_line.startswith("자동 운영이 오늘 한 일"):
                auto_n += 1
            # 운영사 요약 메일에 자동 운영이 한 일을 그대로 (개수 · 종류만, 고객 이름 · 키워드는 넣지 않음). 첫 고객부터 매일 아침 눈으로 확인
            def result_line(note, auto, why):
                return (f"{n}번째: 대시보드 갱신 · {note}" + (f" · ⚠ 빠진 계산: {', '.join(side_failed)}" if side_failed else "")
                        + (f" · ⚠ 자동 운영 중 못 한 일: {', '.join(auto_faults)}" if auto_faults else "") + (" · 🚀 오늘부터 자동 운영 실제 적용 시작, 첫 주는 조치 기록을 같이 봐 주세요" if stage == "start" else "") + (f" · {auto}" if auto else "")
                        + (f" · 이상 신호 {alert_n}건" if alert_n else "")
                        + (f" · 클릭 효율로 판단{why}" if eff_tracked(report) else " · 전환 추적 없음" if report.get("mode") == "efficiency" else " · 문의 기준" if report.get("mode") == "leads" else ""))
            auto = auto_line.split(" 대시보드의")[0]
            line, open_line = result_line(note, auto, f" ({eff_why(report)})"), result_line(*public_parts(note, auto), "")
            shown[len(results)] = open_line
            results.append(line)
        except Exception as e:  # 한 고객 실패가 전체를 멈추지 않게
            log(f"{n}번째: 실패 {type(e).__name__}")
            # 공개 저장소 로그라 오류 내용(네이버 응답 본문에 계정·ID 가 들어 있을 수 있음)은 남기지 않음
            naver = isinstance(e, NaverAdsError)             # 네이버 오류만 상태 · 코드를 붙임 (홈페이지 등 다른 오류와 헷갈리지 않게)
            status = e.status if naver else ""
            import traceback
            ours = [f for f in traceback.extract_tb(e.__traceback__) if "/naverads/" in f.filename.replace("\\", "/")
                    and not f.filename.endswith("naver_api.py")]
            at = f"{ours[-1].filename.rsplit('/', 1)[-1]}:{ours[-1].lineno}" if ours else ""   # 어느 단계에서 (코드 위치만)
            where = " · ".join(x for x in (e.where if naver else "", f"네이버 코드 {e.code}" if naver and e.code else "", at) if x)
            fails.append({"id": client["id"], "why": fail_why(e)})
            if client["id"] in manual_ids and status in (401, 403):
                # 직접 추가한 계정을 대행사 키로 열 수 없음, 매일 실패로 세어 예비 실행을 반복시키지 않게 '건너뜀'으로
                results.append(f"{n}번째: 건너뜀, 대행사 키로 열 수 없는 계정 (그 계정 주인이 만든 키를 고객 설정에 넣어 주세요)")
                continue
            results.append(f"{n}번째: 실패 ({type(e).__name__}{f' {status}' if status else ''}{f' · {where}' if where else ''})")
            failed += 1

    label = f" (묶음 {shard + 1}/{shards})" if shards > 1 else ""
    head = f"네이버 광고 리포트 {today}{label}, 대상 {len(targets)}곳\n"
    if mode == "send" and not only and total_targets == 0 and shard == 0:
        head = ZERO_WARN + "\n\n" + head
    summary = head + "\n".join(results)
    public = public_text(head + "\n".join(shown.get(i, x) for i, x in enumerate(results)))     # 공개 기록 · 실행 요약 칸용
    if mode == "send" and dash and not only:
        try:
            dash.put_run_summary({"date": today.isoformat(), "shard": shard, "shards": shards, "total": total_targets,
                                  "targets": len(targets), "ok": done_n, "failed": failed, "auto": auto_n, "skipped": skip_n, "fails": (fails + (no_key if shard == 0 else []))[:200]})
        except Exception as e:  # noqa: BLE001
            log(f"실행 결과 알리기 실패 ({type(e).__name__})")
    try:                                     # 보관함 저장이 실패해도 리포트는 그대로 (다음 날 다시 받을 뿐)
        from naver_api import save_report_store
        save_report_store(os.environ.get("REPORT_STORE_FILE", ""), os.environ.get("DASHBOARD_TOKEN", ""))
    except Exception as e:  # noqa: BLE001
        log(f"보고서 보관함 저장 실패 ({type(e).__name__})")
    print("\n" + public)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("```\n" + public + "\n```\n")
    if os.environ.get("SUMMARY_FILE"):        # 여러 묶음으로 나눠 돌 때: 결과 메일은 마지막에 한 통으로 (summarize)
        write_summary_file(os.environ["SUMMARY_FILE"], summary, public)
    elif mailer and report_to and mode == "send":
        try:
            body = summary + (f"\n\n관리 화면: {dash.url}/super/ads" if dash else "")
            mailer.send(message(report_to, f"[광고 리포트 결과] {today}", f"<pre>{html.escape(body)}</pre>", body), [report_to])
        except Exception as e:
            log(f"보고 메일 실패 {type(e).__name__}")
    if mailer:
        mailer.close()
    # 한 곳이라도 실패하면 이 묶음을 '실패'로 끝냄 → 오늘 보냄 표시를 남기지 않아 08:20 예비 실행이 다시 돎.
    # 이미 보낸 고객은 고객별 기록(sentOn)으로 건너뛰므로 실패한 고객만 다시 처리됨. (글자 '실패'로 세지 않음)
    if targets and (failed or failed_partial):
        # 일부 고객 실패: 예비 실행이 그 고객만 다시 하도록 실패 코드로 끝내되, '실행이 멈췄다'는 비상 메일은 보내지 않음
        # (실패한 고객은 결과 메일에 줄마다 나옴, 한 곳이 매일 실패해도 비상 메일이 매일 두 번씩 쌓이지 않게)
        sys.exit(PARTIAL_EXIT)


def customer_emails(conf: dict) -> list[str]:
    """고객 메일 주소들. '리포트 · 메일 발송'이 꺼져 있으면(운영사가 끔 · 고객이 '그만 받기') 빈 목록."""
    if not conf.get("enabled"):
        return []
    return [e.strip() for e in str(conf.get("email", "")).replace(";", ",").split(",") if e.strip()]


# 예전 오류로 숫자가 빠진 채 저장된 월간 보고서를 한 번 다시 만드는 날 (첫날 실패하면 다음 날 한 번 더).
# 2026-11: 12-01 에 만들 때 파워링크 캠페인과 확장 검색에서 나간 돈이 빠졌음 (12-06 · 12-25 에 고침)
MONTHLY_REDO = {(2026, 11): ("2026-12-26", "2026-12-27")}


def missed_month(today: dt.date, conf: dict) -> tuple[int, int] | None:
    """1일에 결산을 못 만든 고객: 7일까지 매일 아침 다시 만듦 (홈페이지가 noMonth 로 알려 줌). 예전엔 그날 실패하면 사람이 손으로 돌릴 때까지 없었음."""
    y, m = previous_month(today)
    return (y, m) if 2 <= today.day <= 7 and conf.get("noMonth") == f"{y}-{m:02d}" else None


def redo_month(today: dt.date, conv: float = 0) -> tuple[int, int] | None:
    """오늘 다시 만들 달. conv: 이 고객의 최근 전환 수, 전환을 세는 고객은 매달 8일(실패하면 9일)에 지난달 숫자를 다시 맞춤."""
    if conv and today.day in (SETTLE_DAY, SETTLE_DAY + 1):
        return previous_month(today)
    return next((m for m, days in MONTHLY_REDO.items() if today.isoformat() in days), None)


def send_monthly(dash, mailer, api, client, conf, s, month, emails, stop: bool = False, tracking: dict | None = None, todos: list[dict] | None = None,
                 today: dt.date | None = None) -> str:
    """월말 보고서를 만들어 올리고(메일 주소가 있으면 보냄) 결과 한 마디를 돌려줌. 실패해도 예외를 밖으로 내지 않음."""
    try:
        mrep = build_monthly(api, client, s, *month,
                             leads=(lambda a, b, _c=client["id"]: dash.leads(_c, a, b)) if conf.get("track") else None,
                             started_at=conf.get("startedAt") or "", tracking=tracking)
        if not mrep.get("summary"):
            mrep["summary"] = rule_summary({**mrep, "items": _items(mrep)}, s, "키워드")
        if todos:
            mrep["next"], mrep["autopilot"] = todos, bool(conf.get("autopilot"))
        mrep.update(settle_note(mrep, month, today or dt.datetime.now(KST).date()))
        dash.put_monthly(client["id"], mrep["month"], mrep)
        mlink = f"{link_base(dash)}/ads/r/{conf.get('token', '')}/m/{mrep['month']}"
        if emails and mrep["totals"]["cost"] > 0:
            mailer.send(message(", ".join(emails),
                                monthly_subject(mrep, client["name"]),
                                build_monthly_html(mrep, mlink), build_monthly_text(mrep, mlink),
                                stop_url(f"{link_base(dash)}/ads/r/{conf.get('token', '')}") if stop else ""), emails)
            time.sleep(3)
            return " · 월간 보고서 메일"
        return " · 월간 보고서 저장"
    except Exception as e:  # noqa: BLE001
        return f" · 월간 보고서 실패({type(e).__name__}), Actions 의 month 칸과 only 칸(이 고객 번호)으로 다시 만들 수 있음"


def top_calls(kinds: dict) -> str:
    """가장 많이 부른 네이버 주소 3가지: ' · 많이 부른 곳 stats 300 · stat-reports 200 · keywords 40'."""
    top = sorted(((v, k) for k, v in (kinds or {}).items() if v), reverse=True)[:3]
    return (" · 많이 부른 곳 " + " · ".join(f"{k} {v}" for v, k in top)) if top else ""


def elapsed_label(sec: float) -> str:
    """걸린 시간을 사람이 읽는 말로: 45초 · 3분 · 1시간 5분."""
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec}초"
    m = sec // 60
    return f"{m}분" if m < 60 else f"{m // 60}시간 {m % 60}분"


def shard_of(environ) -> tuple[int, int]:
    """SHARD · SHARDS (GitHub 이 여러 묶음을 동시에 돌릴 때). 잘못된 값이면 나누지 않음."""
    try:
        n = max(1, int(environ.get("SHARDS", "1") or 1))
        i = int(environ.get("SHARD", "0") or 0)
    except ValueError:
        return 0, 1
    return (i, n) if 0 <= i < n else (0, 1)


def pick_shard(targets: list[dict], shard: int, shards: int) -> list[dict]:
    """고객번호로 묶음을 나눔 (shard_index), 같은 고객은 언제나 같은 묶음."""
    if shards <= 1:
        return list(targets)
    return [c for c in targets if shard_index(c["id"], shards) == shard]


def shard_index(cid, shards: int) -> int:
    """고객번호만으로 묶음을 정함, 다른 고객을 켜고 꺼도, 걸러내도 이 고객의 묶음은 안 바뀜 (예비 실행이 겹치지 않게)."""
    import zlib
    s = str(cid)
    return (int(s) if s.isdigit() else zlib.crc32(s.encode())) % shards


def public_parts(note: str, auto: str) -> tuple[str, str]:
    """고객 한 곳의 결과 줄에서 공개 기록에 남길 것만: 홈페이지가 보내는 이유 글(숫자 · 문구가 섞일 수 있음)은 빼고 무슨 일이 있었는지만."""
    note = re.sub(r"(알림톡 안 보냄)\(.*?\)(?= · |$)", r"\1", note)
    return note, "⛔ 자동 브레이크로 멈춤" if auto.startswith("⛔") else auto


def write_summary_file(path: str, text: str, public: str) -> None:
    """묶음 결과 파일. 공개 저장소의 결과 파일은 누구나 받을 수 있어 메일용 글은 잠가 둠. 열쇠가 없으면 공개해도 되는 글만."""
    if not vault.write(path, {"text": text, "public": public}, "summary"):
        Path(path).write_text(public)


def read_summary_file(path: Path) -> tuple[str, str]:
    """(메일용, 공개용). 잠긴 파일을 못 열면 그 묶음만 못 읽었다고 적음. 워크플로가 직접 쓴 한 줄('오늘은 이미 보냄')은 그대로."""
    raw = path.read_bytes()
    if not raw.startswith(b"NRS1"):
        text = raw.decode(errors="replace")
        return text, text
    got = vault.read(path, "summary")[0]
    if not isinstance(got, dict):
        no = path.stem.rsplit("-", 1)[-1]
        bad = f"⚠️ 묶음 {int(no) + 1 if no.isdigit() else no} 의 결과 파일을 열지 못했습니다. GitHub Actions 화면에서 그 묶음을 확인해 주세요."
        return bad, bad
    return str(got.get("text", "")), str(got.get("public", ""))


def summarize(folder: str) -> None:
    """여러 묶음의 결과를 모아 대표님께 결과 메일 한 통."""
    parts = sorted(Path(folder).glob("**/ads-summary-*.txt"))
    # 결과가 없는 묶음 = 시작 전에 실패(설치 · 테스트)했거나 3시간을 넘겨 끊김 → 조용히 넘어가지 않고 메일에 적음
    shards = max(1, int(os.environ.get("SHARDS", "1") or 1))
    have = {p.stem.rsplit("-", 1)[-1] for p in parts}
    missing = [str(i + 1) for i in range(shards) if str(i) not in have]
    skipped_all = os.environ.get("REPORT_RESULT", "") == "success" and not parts
    if not parts and (skipped_all or not missing or os.environ.get("REPORT_RESULT", "") in ("", "skipped")):
        log("모을 결과가 없습니다")
        return
    pairs = [read_summary_file(p) for p in parts]
    texts = [x for x, _ in pairs]
    if texts and not missing and all("오늘은 이미 보냄" in x for x in texts):
        log("모든 묶음이 이미 보낸 날, 결과 메일 생략 (예비 실행)")
        return
    before = after = ""
    if missing and os.environ.get("REPORT_RESULT", "") not in ("", "skipped", "success"):
        before = (f"⚠️ 묶음 {', '.join(missing)} 의 결과가 없습니다, 시작 전에 실패했거나 시간(3시간)을 넘겨 끊겼습니다. "
                  "GitHub Actions 화면에서 그 묶음을 확인해 주세요. 그 묶음 고객은 오늘 리포트를 못 받았을 수 있습니다.\n\n")
    report_to = env("REPORT_TO", required=False)
    url = os.environ.get("DASHBOARD_URL", "").strip().rstrip("/")
    token = os.environ.get("DASHBOARD_TOKEN", "").strip()
    if url and token:            # 오류 없이 조용히 안 도는 기능 찾기: 모든 묶음이 리포트를 올린 뒤에 한 번. 실패해도 결과 메일은 그대로
        try:
            pulse = (Dashboard(url, token).call("GET", "/ads/api/configs") or {}).get("pulse")
            log(pulse_line(pulse))
            if isinstance(pulse, dict) and pulse.get("dead"):
                after += "\n\n⚠️ 오류는 없지만 한 곳에서도 결과가 안 나온 기능: " + ", ".join(map(str, pulse["dead"]))
            if isinstance(pulse, dict) and pulse.get("dropped"):
                after += "\n\n⚠️ 며칠 나오던 결과가 일부 업체에서 사라진 기능: " + drop_text(pulse)
        except Exception as e:  # noqa: BLE001
            log(f"작동 점검 실패 ({type(e).__name__})")
    if url:
        after += f"\n\n관리 화면: {url}/super/ads"
    body = before + "\n\n".join(texts) + after                         # 운영사 결과 메일
    print(public_text(before + "\n\n".join(x for _, x in pairs) + after))
    if report_to and os.environ.get("MODE", "send") == "send":
        today = dt.datetime.now(KST).date()
        m = Mailer(env("SMTP_USER"), env("SMTP_PASS"))
        try:
            m.send(message(report_to, f"[광고 리포트 결과] {today}", f"<pre>{html.escape(body)}</pre>", body), [report_to])
        except Exception as e:  # noqa: BLE001, 공개 로그에 받는 주소가 찍히지 않게 (종류만)
            print(f"결과 메일 실패 {type(e).__name__}")
            # 예전엔 여기서 조용히 '성공'으로 끝나 12/9 결과 메일이 사라진 걸 아무도 몰랐음, 실패로 끝내 하루 상태 점검이 알게
            sys.exit("결과 메일을 보내지 못했습니다")
        finally:
            m.close()


def apply_sim_tune(dash, cid: str, conf: dict, sim: dict | None) -> bool:
    """과거 데이터 시뮬레이션이 고른 기준을 저장. 실제 조치 결과로 다듬은 기준(더 강한 근거)이 있으면 건드리지 않음."""
    if not dash or not sim or not sim.get("suggest"):
        return False
    cur = conf.get("tuning") if isinstance(conf.get("tuning"), dict) else {}
    basis = cur.get("basis") or {}
    if basis and basis.get("source") not in ("sim", "industry"):
        return False
    from calibrate import DEFAULT as TUNE_DEFAULT       # 홈페이지는 upRatio · downRatio · step 셋 다 있어야 받음
    new = {**TUNE_DEFAULT, **{k: v for k, v in cur.items() if k != "basis"}, **sim["suggest"],
           "basis": {"source": "sim", "judged": sim.get("judged"), "gain": (sim.get("best") or {}).get("gain")}}
    try:
        dash.put_tuning(cid, new)
        conf["tuning"] = new
        return True
    except Exception as e:  # noqa: BLE001
        log(f"시뮬레이션 기준 저장 실패 ({type(e).__name__})")
        return False


# 조치 결과로 기준을 다듬는 학습을 실제로 적용할지. 가상 계정 240쌍 · 24주 시험(sim_tune.py)에서 이익 차이가 없고(−0.4만 원 [−9.0, +8.3]),
# 계정이 달라도 같은 끝값으로 밀려감(나빴던 때 줄인 키워드는 그냥 둬도 평균으로 돌아오는데 그것을 성공으로 셈) → 끔.
# 예전엔 '메일 발송' 스위치에 묶여 있어, 메일을 켜면 이 기능까지 함께 켜졌음. 업체 간 학습(apply_learning)은 이것과 별개로 켜져 있음.
AUTO_TUNE = False


def auto_tune(dash, configs: dict, today: dt.date, acts: list[dict] | None = None, all_configs: dict | None = None) -> list[dict]:
    """실행한 조치의 결과로 고객사별 판정 기준을 다듬습니다. 실패해도 리포트는 계속. 읽은 조치 목록을 돌려줌."""
    if acts is None:
        try:
            acts = dash.actions((today - dt.timedelta(days=120)).isoformat())
        except Exception as e:  # noqa: BLE001
            log(f"기준값 자동 조정 건너뜀 ({type(e).__name__})")
            return []
    if not AUTO_TUNE:
        log(f"조치 결과: 측정된 조치 {sum(1 for a in acts if a.get('after'))}건 (기준값 자동 조정은 꺼 둠, 시험에서 이득 없음)")
        return acts
    by_client: dict[str, list[dict]] = {}
    for a in acts:
        by_client.setdefault(str(a.get("customerId")), []).append(a)
    changed = 0
    for cid, conf in configs.items():
        if not is_managed(conf):
            continue
        new = tune(conf.get("tuning"), by_client.get(cid, []), acts)
        if new:
            try:
                dash.put_tuning(cid, new)
                conf["tuning"] = new
                changed += 1
            except Exception as e:  # noqa: BLE001
                log(f"기준값 저장 실패 ({type(e).__name__})")
    # 업종 출발점, 기준이 아직 없는 업체는 같은 업종 업체들이 다듬은 기준의 가운데 값으로 시작
    try:
        from industry import industry_seeds
        for cid, t in industry_seeds(all_configs or configs).items():      # 같은 업종 찾기는 모든 묶음에서, 쓰기는 내 묶음만
            if cid not in configs or not is_managed(configs[cid]):
                continue
            dash.put_tuning(cid, t)
            configs[cid]["tuning"] = t
            changed += 1
    except Exception as e:  # noqa: BLE001
        log(f"업종 기준 공유 건너뜀 ({type(e).__name__})")
    log(f"기준값 자동 조정: 측정된 조치 {sum(1 for a in acts if a.get('after'))}건, 조정된 고객 {changed}곳")
    return acts


OP_NAMES = {"bid_down": "입찰가 낮춤", "bid_up": "입찰가 올림", "off": "끄기", "negative": "제외 키워드", "add_keyword": "새 키워드",
            "add_ad": "새 문구", "budget_up": "예산 올림"}


def weekly_lines(acts: list[dict], cid: str, today: dt.date, mode: str = "profit") -> list[str]:
    """월요일 '주간 마케터 보고': 지난 7일 한 조치와, 효과를 잰 조치들의 실제 결과. 할 말이 없으면 []."""
    mine = [a for a in acts if str(a.get("customerId")) == str(cid)]
    since = (today - dt.timedelta(days=7)).isoformat()

    def kst_day(iso: str) -> str:      # doneAt 은 UTC, 월요일 아침 7시(한국) 조치가 UTC 로는 일요일이라 한국 날짜로 바꿔 비교
        try:
            return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(KST).date().isoformat()
        except ValueError:
            return iso[:10]
    week = [a for a in mine if kst_day(str(a.get("doneAt", ""))) >= since]
    out = []
    if week:
        cnt: dict[str, int] = {}
        for a in week:
            k = OP_NAMES.get(a.get("action"), "기타")
            cnt[k] = cnt.get(k, 0) + 1
        out.append(f"[주간 보고] 지난 7일 조치 {len(week)}개, " + ", ".join(f"{k} {v}" for k, v in sorted(cnt.items(), key=lambda kv: -kv[1])))
    # 같은 항목에 여러 번 조치했으면 한 번만: 가장 처음 조치 전 vs 지금 (조치마다 '지금'이 같아 더하면 부풀려짐)
    first: dict[str, dict] = {}
    for a in sorted((a for a in mine if a.get("after") and a.get("before")), key=lambda a: str(a.get("doneAt", ""))):
        first.setdefault(str(a.get("itemId") or id(a)), a)
    # 매출 0 → 0 항목은 '하루 이익'이 광고비 절약과 같아 효과를 부풀림, 이익 계정의 합계에서는 뺌 (광고비 절약은 아래 따로)
    measured = [a for a in first.values() if mode != "profit" or not (
        float(a["before"].get("salesPerDay", 1) or 0) <= 0 and float(a["after"].get("salesPerDay", 1) or 0) <= 0)]
    if measured:
        gain = sum(float(a["after"].get("profitPerDay", 0)) - float(a["before"].get("profitPerDay", 0)) for a in measured)
        saved = sum(float(a["before"].get("costPerDay", 0)) - float(a["after"].get("costPerDay", 0)) for a in measured)
        if mode == "profit":
            out.append(f"[주간 보고] 효과를 잰 항목 {len(measured)}개: 하루 이익 {'+' if gain >= 0 else '−'}{won(abs(gain))}"
                       f" (한 달이면 약 {won(abs(gain) * 30)} {'더 남음' if gain >= 0 else '줄어듦'})"
                       + (f", 하루 광고비 {won(saved)} 절약" if saved > 0 else ""))
        else:                         # 이익을 모르는 계정, 광고비 변화만 (이익이라고 말하지 않음)
            out.append(f"[주간 보고] 효과를 잰 항목 {len(measured)}개: 하루 광고비 "
                       + (f"{won(saved)} 절약 (한 달이면 약 {won(saved * 30)})" if saved > 0 else f"{won(-saved)} 늘어남 (클릭을 더 받으려 올린 몫)"))
    return out


AUTOPILOT_WARMUP_DAYS = 14            # 홈페이지(ads.js)의 AUTOPILOT_WARMUP_DAYS 와 같게
AUTOPILOT_WARMUP_DAYS_TRACKED = 7     # 매출 · 문의가 잡히는 계정은 1주 (ads.js 의 AUTOPILOT_WARMUP_DAYS_TRACKED)


def warmup_days(mode: str) -> int:
    """켠 뒤 '손해 줄이기만' 하는 날 수, ads.js 의 warmupDays 와 같은 규칙. 모르면 긴 쪽."""
    return AUTOPILOT_WARMUP_DAYS_TRACKED if mode and mode != "efficiency" else AUTOPILOT_WARMUP_DAYS


def autopilot_stage(conf: dict, today: dt.date, mode: str = "") -> str:
    """자동 운영을 켠 날부터 며칠째인지: 'warmN'(손해 줄이기만, N일째) · 'start'(오늘부터 실제 적용) · ''(그 뒤 · 모름)."""
    if conf.get("autopilotWarmEarly"):      # 운영사가 지켜보기를 일찍 끝낸 고객, '늘리지 않습니다'라고 하면 틀린 말
        return ""
    days = warmup_days(mode)
    try:
        on = dt.date.fromisoformat(str(conf.get("autopilotOnAt") or "")[:10])
    except ValueError:
        return ""
    d = (today - on).days
    if 0 <= d < days:
        return f"warm{d + 1}"
    return "start" if d == days else ""


AUTOPILOT_TASKS = (("undo", "역효과 난 조치 되돌림"), ("bids", "입찰가 조정"), ("abtest", "진 광고 문구 끔"),
                   ("negatives", "제외 키워드 등록"),
                   ("shift", "예산 옮김 (손해 캠페인 → 잘 되는 캠페인, 총액 그대로)"),
                   # 확장 운영 (홈페이지에서 따로 켠 고객만 실제로 함, 꺼져 있으면 홈페이지가 건너뜀)
                   ("copy", "AI 새 문구 추가"), ("expand", "새 키워드 시험 등록·정리"), ("budget", "잘 되는 캠페인 예산 올림"))


BIDS_ROUNDS = 6           # 입찰가 조정을 하루에 몇 번까지 이어서 부를지 (15개 × 6 = 90개)


def save_hourly(cid: str, prof: dict | None) -> None:
    """1시간 감지에 넘길 '평소 시간대별 광고비 · 클릭'(상세 보고서 14일 합)을 파일로 (GitHub 캐시로 넘어가므로 잠가서, 공개 로그엔 안 남음)."""
    path = os.environ.get("HOURLY_PROFILE_FILE", "")
    if not path or not prof:
        return
    cur = vault.read(path, "hourly")[0]
    # 이어받은 파일에서 일주일 넘은 값은 버림 (떠난 고객 · 다른 묶음으로 옮긴 고객이 쌓이지 않게)
    old = (dt.date.fromisoformat(prof["until"]) - dt.timedelta(days=7)).isoformat()
    cur = {k: v for k, v in cur.items() if isinstance(v, dict) and str(v.get("until", "")) >= old} if isinstance(cur, dict) else {}
    cur[str(cid)] = prof
    try:
        vault.write(path, cur, "hourly")
    except OSError:
        pass


def _public_reason(s: str, n: int = 90) -> str:
    """공개 기록에 남길 이유: 숫자는 가림. 네이버가 거절한 이유는 분류(title)와 오류 번호까지만, 자세한 말에는 키워드 · 문구가 섞일 수 있어 콘솔에서만."""
    m = re.search(r"거절했습니다: ([^·]*?)(?: · .*?)?\.?(?: \(코드 (\w+)\)|$)", s)
    if m:
        title = m[1].strip() if re.fullmatch(r"[\x20-\x7e]+", m[1].strip()) else "(콘솔에서 확인)"
        return f"네이버 거절: {re.sub(r'[0-9]+', '#', title)[:60]}" + (f" (코드 {m[2]})" if m[2] else "")
    s = re.sub(r"'[^']*'|\"[^\"]*\"|‘[^’]*’|“[^”]*”|「[^」]*」", "'…'", s)      # 따옴표 안은 키워드 · 문구 · 캠페인 이름
    return re.sub(r"[0-9][0-9,]*", "#", s)[:n]


def run_autopilot(dash, cid: str, faults: list[str] | None = None) -> str:
    """홈페이지의 자동 운영을 일마다 한 번씩 부름 (네이버 호출 한도 때문에 나눔). 한 일을 한 줄로 돌려줌.
    무엇을 할지·안전장치(±30%·7일·대조군·이상 신호 날 쉼)는 홈페이지가 판단. 로그에는 개수만."""
    done, rest = [], []
    held_names: set[str] = set()      # 광고비 안전 한도에 걸려 멈춘 조치 (같은 항목을 여러 번 부를 때 한 번만 셈)
    drift_names: set[str] = set()     # 네이버 값이 기록과 다르거나, 바꿨다는데 다시 읽어 보니 그대로인 조치
    why: dict[str, str] = {}          # 일마다 아무것도 안 한 이유 (실행 기록에서 '왜 안 했나'를 바로 알게)
    for task, label in AUTOPILOT_TASKS:
        # 입찰가는 홈페이지가 한 번에 15개까지만 바꿈(네이버 호출 한도), 남은 게 있고 진척이 있으면 몇 번 더 부름.
        # 키워드마다 7일 잠금이 있어 여러 번 불러도 한 키워드는 주 1회만 바뀜.
        rounds = BIDS_ROUNDS if task == "bids" else 1
        n, ext, r = 0, 0, {}
        for _ in range(rounds):
            try:
                r = dash.call("POST", f"/ads/api/autopilot/{cid}/{task}") or {}
                if r.get("fault") and r.get("retry"):       # 아무것도 바꾸기 전에 끊긴 것만 한 번 더
                    time.sleep(3)
                    r = dash.call("POST", f"/ads/api/autopilot/{cid}/{task}") or {}
            except Exception as e:  # noqa: BLE001, 한 가지가 실패해도 나머지는 계속
                log(f"  자동 운영 {task} 실패 {type(e).__name__}")
                if faults is not None:
                    faults.append(label)
                r = {}
                break
            if r.get("error"):                              # 예전엔 읽지 않아 '바꿀 것 없음'처럼 보였음
                why[task] = "⚠ 오류: " + _public_reason(str(r["error"]))
                if faults is not None:
                    faults.append(label)
                break
            if isinstance(r.get("skipped"), str) and r["skipped"]:
                # 그 일을 통째로 쉰 이유 (마진 확인 전 · 기준선 · 2주 · 확장 운영 꺼짐 등), 숫자는 가려서 공개 로그에 남김
                why[task] = _public_reason(r["skipped"])
            elif isinstance(r.get("skipped"), list) and r["skipped"] and not r.get("done"):
                reasons = sorted({_public_reason(str(x.get("reason", "")), 60) for x in r["skipped"] if isinstance(x, dict)})
                why[task] = " / ".join(reasons[:2])
            if isinstance(r.get("skipped"), list):
                # 네이버가 거절 · 반려한 것은 다른 것이 성공한 날에도 남김. 예전엔 하나라도 되면 나머지 거절이 기록에서 사라졌음
                no = [_public_reason(str(x.get("reason", ""))) for x in r["skipped"] if isinstance(x, dict) and re.search("거절했|반려", str(x.get("reason", "")))]
                if no:
                    why["거절:" + task] = f"⚠ {len(no)}개, " + " / ".join(sorted(set(no))[:3])
            if r.get("skipped") and "이상 신호" in str(r["skipped"]):
                # 예전엔 말없이 끝나, 며칠을 쉬어도 실행 기록에서 알 수 없었음 (12-28)
                log(f"  자동 운영: 쉼, {_public_reason(str(r['skipped']), 90)}")
                return "자동 운영: 오늘은 이상 신호가 있어 아무것도 바꾸지 않았습니다."
            if r.get("skipped") and str(r["skipped"]).startswith("자동 브레이크"):
                log("  자동 운영: 자동 브레이크 (광고비 급증)")
                return "⛔ " + str(r["skipped"])
            n += len(r.get("done") or [])
            # 확장소재(홍보문구 · 추가제목 · 추가설명)를 단 것은 새 광고 문구와 따로 셈 (12-24: 확장소재 6개가 'AI 새 문구 추가 6개'로 적힘)
            ext += sum(1 for x in r.get("done") or [] if isinstance(x, dict) and x.get("op") == "add_ext")
            if isinstance(r.get("stuck"), dict) and "stuck:" + task not in why:
                # 홈페이지가 '며칠째 같은 이유로 빈손'이라고 알려 준 일 (조건이 이 계정에 맞지 않아 조용히 멈춘 것), 매일 점검이 이 줄을 봄
                st = r["stuck"]
                why["stuck:" + task] = f"⚠ 멈춤 의심 {int(st.get('days') or 0)}일째: " + _public_reason(str(st.get("reason", "")), 80)
            if task == "bids" and isinstance(r.get("planned"), dict) and "bids_plan" not in why:
                # 판정 개수는 키워드 이름 · 금액이 아니라 공개 로그에 남겨도 됨 ('왜 오늘 아무것도 안 바꿨나'를 바로 보게)
                pl = r["planned"]
                why["bids_plan"] = f"판정 올림 {int(pl.get('up') or 0)}개 · 내림 {int(pl.get('down') or 0)}개"
            held_names |= {str(x.get("name")) for x in r.get("skipped") or [] if isinstance(x, dict) and x.get("guard")}
            drift_names |= {str(x.get("name")) for x in r.get("skipped") or [] if isinstance(x, dict)
                            and (x.get("drift") or "다시 읽어 보니" in str(x.get("reason", "")))}
            if not (r.get("remaining") and r.get("done")):
                break
        if n - ext:
            done.append(f"{label} {n - ext}개")
        if ext:
            done.append(f"확장소재 등록 {ext}개")
        if r.get("remaining"):
            rest.append(f"입찰가 {r['remaining']}개는 다음 실행 때")
    held = len(held_names)
    log(f"  자동 운영: {', '.join(done) or '바꿀 것 없음'}" + (f" · 한도로 멈춤 {held}개" if held else ""))
    for t, w in why.items():
        log(f"    {t}: {w}")
    hold_line = (f" 광고비 안전 한도에 걸려 멈춘 조치 {held}개는 하지 않았습니다, 늘리거나 줄이는 폭을 키우려면 "
                 "설정에서 한도를 바꾸거나 담당자에게 말씀해 주세요.") if held else ""
    if drift_names:
        hold_line += (f" ⚠️ 네이버의 실제 값이 기록과 다른 조치 {len(drift_names)}개, 사람이 직접 바꿨거나 적용이 안 된 것입니다. "
                      "대시보드의 조치 기록에서 확인해 주세요.")
    if not done:
        return ("자동 운영:" + hold_line) if (held or drift_names) else ""
    return "자동 운영이 오늘 한 일: " + ", ".join(done) + (f" ({', '.join(rest)})" if rest else "") \
        + ". 대시보드의 조치 기록에서 확인하고, 거기서 되돌리거나 담당자에게 말씀하시면 됩니다." + hold_line


def alimtalk_lines(report: dict, lines: list[str]) -> list[str]:
    """알림톡은 짧게: 이상 신호 → 핵심 숫자 → 코멘트 첫 줄."""
    out = [f"⚠️ {a['title']}" for a in report.get("alerts", [])][:2]
    t = report["totals"]
    out.append(f"광고비 {t['cost']:,}원" + (f" · 실제 남은 돈 {t['profit']:,}원" if report.get("mode") == "profit" and (report.get("settings") or {}).get("marginConfirmed") is not False
                                          else f" · 구매 매출 {t['sales']:,}원" if report.get("mode") == "profit"
                                          else f" · 광고 문의 {(report.get('leads') or {}).get('matched', 0):,}건" if report.get("mode") == "leads" else ""))
    out += [l for l in lines if l.strip()][:1]
    return [l[:120] for l in out][:5]


def send_alimtalk(dash, cid: str, conf: dict, mode: str, kind: str, title: str, lines: list[str], link: str) -> str:
    """고객사가 '알림톡도 보내기'를 켰을 때만. test 모드에서는 보내지 않음(메일만 대표님께)."""
    if mode != "send" or not conf.get("alimtalk") or not conf.get("phone"):
        return ""
    try:
        res = dash.notify(cid, {"kind": kind, "title": title, "lines": lines, "link": link})
    except Exception as e:  # noqa: BLE001, 알림톡 실패가 메일·리포트를 막지 않게
        return f" · 알림톡 실패({type(e).__name__})"
    if res.get("ok"):
        return " · 알림톡"
    return f" · 알림톡 안 보냄({res.get('reason', '알 수 없음')})"


def _quiet(fn):
    """실행 기록만 남기는 부분: 여기서 무슨 오류가 나도 고객 처리(리포트 올리기 · 자동 운영 · 메일)는 계속.
    12-14: 기록 한 줄의 오류로 한 고객 리포트가 통째로 실패했음."""
    def wrap(*a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:  # noqa: BLE001
            log(f"  (기록 남기기 실패 {fn.__name__}: {type(e).__name__}, 고객 처리는 계속)")
    wrap.__name__ = fn.__name__
    return wrap


@_quiet
def log_counts(report: dict, conf: dict) -> None:
    if report.get("mode") == "efficiency":    # 전환 추적 없는 계정: AI 검색 의도 판단이 실제로 돌았는지 (개수만)
        it = report.get("intent") or {}
        fail = any(isinstance(d, str) and d.startswith("검색 의도 점수 실패") for d in report.get("diagnostics") or [])
        n_sc = int(it.get("scored") or 0)
        log("  검색 의도: 실패" if fail else f"  검색 의도: {n_sc}개 점수")
    if conf.get("autopilot"):     # 자동 운영 업체: 판정 분포(개수만), '왜 바꿀 게 없나'를 숫자로 보려고
        log("  키워드 판정: " + verdict_counts(report))
        # 클릭 분포 · 문구 분포처럼 성과가 드러나는 숫자는 여기 찍지 않고 콘솔의 점검 메모로 (collect 의 '성과 메모')
        log(f"  성과 메모: {sum(1 for d in report.get('diagnostics') or [] if str(d).startswith('성과 메모'))}줄 (콘솔에서 봄)")
        log("  확장소재: " + str(report.get("extProfile") or "모름") + f" · AI 초안 {len(report.get('extensionIdeas') or [])}개")
        if report.get("extEffect"):       # 공개 기록이라 이름 없이 결과만
            log("  확장소재 효과: " + " · ".join(str(x["verdict"]) for x in report["extEffect"]))
        log("  소재 종류 " + str(report.get("adKinds") or "모름"))
        kws = [x for x in report.get("items") or [] if isinstance(x, dict) and str(x.get("id", "")).startswith("nkw-")]
        held = [x for x in kws if x.get("verdict") == "판단 보류"]
        grp = {x.get("adgroupId") for x in held if x.get("useGroupBid")}
        # 광고그룹 단위로 판단하면 바꿀 수 있는 키워드(그룹 입찰가를 쓰는 것) · 그 광고그룹 수
        log(f"  판단 보류 중 그룹 입찰가: {sum(1 for x in held if x.get('useGroupBid'))}/{len(held)}개 · 광고그룹 {len(grp)}곳")
        if conf.get("autopilotPlus"):   # 확장 운영: AI 가 새 문구 · 새 키워드를 실제로 만들었는지 (개수만, 안 보이면 조용히 실패한 것)
            copies = sum(len(a.get("suggestions") or []) for a in report.get("adCopy") or [] if isinstance(a, dict))
            log(f"  AI 새 문구 {copies}개 (대상 광고 {len(report.get('adCopy') or [])}개) · AI 새 키워드 {len(report.get('aiKeywords') or [])}개")
            ps = report.get("pos3Stat")
            log("  세 번째 자리 예상 입찰가: " + (f"윗자리 키워드 {ps['asked']}개 물어봄 · 답 {ps['got']}개 · 지금보다 싼 것 {ps['cheaper']}개 · 조금 낮추기로 한 것 {ps.get('eased', 0)}개" if ps else "조회 못 함"))
    eb = report.get("effBacktest")
    if eb:                        # 효율 모드 실제 계정 검증 (개수만): 최소 클릭 기준별 판정 수 · 다음 2주 적중
        log("  효율 판단 검증: " + " | ".join(
            f"{t} 판정 {v['judged']} 감액 {v['down_ok']}/{v['down']} 증액 {v['up_ok']}/{v['up']}" for t, v in eb.items()))


@_quiet
def side(report: dict, missed: list[str], name: str, fn, default=None):
    """리포트 본문이 아닌 곁가지 계산. 틀려도 그것만 빼고 리포트 저장 · 자동 운영은 그대로 이어 감.
    (12-27: '서비스 전 성과 비교' 하나가 오류 나 한 고객의 리포트와 자동 운영이 통째로 빠졌던 것). 빠진 것은 점검 메모와 실행 결과에 남김."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        report.setdefault("diagnostics", []).append(f"{name} 실패: {type(e).__name__}")
        missed.append(name)
        log(f"  ⚠ 곁가지 계산 실패, 이것만 빼고 이어 감: {name} ({type(e).__name__})")
        return default


def log_diagnostics(report: dict, shapes_logged: set) -> None:
    # 네이버 설정 '모양'(키 이름만, 값 없음)은 한 번만 실행 기록에, 시간대 가중치 · 확장소재 자동 적용을 만들 때 필요.
    # 고객 이름 · 번호 · 금액은 들어가지 않음 (collect.shape_probe 가 키 이름과 형식만 남김)
    for d in report.get("diagnostics") or []:
        if isinstance(d, str) and d.startswith("모양 ") and d not in shapes_logged:
            shapes_logged.add(d)
            # 보고서 줄 수 · 클릭 비율은 그 계정의 크기를 알려 줌, 있음 · 없음만
            log(re.sub(r"(상세 보고서 줄|클릭 맞춤|보고서 줄) ([\d.,]+)", lambda m: f"{m[1]} {'없음' if m[2] == '0' else '있음'}", d)[:300])
    # 부가 분석이 실패하면 리포트 안에만 적히고 실행 기록에는 안 남아, 며칠씩 조용히 빠져도 몰랐음.
    # 무엇이 · 어떤 오류로 실패했는지만 (업체 · 숫자는 가림)
    fails = sorted({re.sub(r"[0-9][0-9,]*", "#", d)[:80] for d in report.get("diagnostics") or []
                    if isinstance(d, str) and " 실패" in d and not d.startswith("모양 ")})
    if fails:
        log("  부가 분석 실패: " + " / ".join(fails[:5]))
    if code_faults(report):
        log("  ⚠ 코드 오류: 부가 분석이 자료 탓이 아니라 코드 탓에 빠짐, 고쳐야 함")


def verdict_counts(report: dict) -> str:
    """키워드 판정 분포 한 줄 (개수만). 기록용이라 어떤 모양이 와도 리포트를 멈추지 않음
    (12-14: 객체를 dict 처럼 읽어 한 고객 리포트가 통째로 실패했던 것)."""
    try:
        vc: dict[str, int] = {}
        for x in report.get("items") or []:
            if isinstance(x, dict) and str(x.get("id", "")).startswith("nkw-"):
                v = x.get("verdict") or "없음"
                vc[v] = vc.get(v, 0) + 1
        return " · ".join(f"{k} {v}" for k, v in sorted(vc.items(), key=lambda kv: -kv[1])) or "키워드 없음"
    except Exception as e:  # noqa: BLE001
        return f"셈 실패 {type(e).__name__}"


def _items(report: dict):
    """보고서 dict 의 items 를 rule_summary 가 쓰는 객체 형태로."""
    from analyze import Item
    out = []
    for d in report["items"]:
        it = Item(id=d["id"], name=d["name"], level=d["level"], campaign=d["campaign"])
        it.cost, it.verdict = d["cost"], d["verdict"]
        if d.get("marginHeld"):
            it.extra["marginHeld"] = True
        out.append(it)
    return out


def notify_crash(err: BaseException) -> None:
    """실행이 도중에 멈추면 대표님께 바로 알립니다 (고객 정보는 넣지 않음)."""
    to = os.environ.get("REPORT_TO", "").strip()
    user, pw = os.environ.get("SMTP_USER", "").strip(), os.environ.get("SMTP_PASS", "").strip()
    if not (to and user and pw) or os.environ.get("MODE", "send") == "dry-run":
        return
    run_url = ""
    if os.environ.get("GITHUB_RUN_ID"):
        run_url = (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/"
                   f"{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    body = (f"오늘 아침 네이버 광고 리포트가 중간에 멈췄습니다.\n\n오류: {type(err).__name__}: {str(err)[:300]}\n"
            + (f"\n실행 기록: {run_url}\n" if run_url else "")
            + "\n고객사에 메일이 일부만 나갔거나 하나도 안 나갔을 수 있습니다. "
              "원인을 고친 뒤 Actions 에서 send 로 다시 실행하면 오늘 아직 못 받은 고객에게만 보냅니다 "
              "(이미 받은 고객까지 다시 보내려면 resend 칸을 켜세요).")
    try:
        m = Mailer(user, pw)
        m.send(message(to, f"[광고 리포트 실패] {dt.datetime.now(KST):%m월 %d일} 자동 실행이 멈췄습니다",
                       f"<pre>{html.escape(body)}</pre>", body), [to])
        m.close()
    except Exception as e:
        log(f"실패 알림 메일도 보내지 못함 {type(e).__name__}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "summarize":      # 여러 묶음의 결과 메일을 한 통으로
        summarize(sys.argv[2])
        sys.exit(0)
    try:
        main()
    except SystemExit as e:
        if e.code not in (0, None, PARTIAL_EXIT):
            notify_crash(RuntimeError(str(e.code)))
        raise
    except Exception as e:
        notify_crash(e)
        if not os.environ.get("GITHUB_ACTIONS"):
            raise
        sys.exit(vault.public_trace(e))      # 공개 기록: 오류 문구에 응답 본문이 섞일 수 있어 종류와 위치만 (실패로 끝나는 것은 같음)
