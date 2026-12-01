#!/usr/bin/env python3
"""연결 점검 — 키를 넣은 뒤 가장 먼저 돌립니다. 아무것도 바꾸거나 보내지 않습니다.

  Actions → '네이버 광고 AI 리포트' → Run workflow → mode: check

항목마다 ✅/⚠️/❌ 와 '고칠 방법'을 GitHub 실행 화면(Summary)에 한국어로 적습니다.
키 값·고객 이름·금액은 어디에도 적지 않습니다 (오류도 종류·번호만).
"""

from __future__ import annotations

import datetime as dt
import os
import smtplib
import ssl
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from accounts import dashboard_accounts, load_accounts  # noqa: E402
from naver_api import NaverAds, NaverAdsError           # noqa: E402

KST = dt.timezone(dt.timedelta(hours=9))
OK, WARN, FAIL = "✅", "⚠️", "❌"

REQUIRED = {
    "DASHBOARD_URL": "https://website.tobe211167.workers.dev",
    "DASHBOARD_TOKEN": "홈페이지 /super/ads 에서 '연동 키 발급'",
    "SMTP_USER": "보내는 메일 계정 (제휴 메일과 같은 다음/카카오 메일 계정)",
    "SMTP_PASS": "그 메일 계정의 SMTP 비밀번호 (제휴 메일과 같은 값)",
    "REPORT_TO": "리포트를 받아볼 내 메일",
}


def naver_hint(e: NaverAdsError) -> str:
    if e.status in (401, 403):
        return ("키가 틀렸거나, NAVER_CUSTOMER_ID 가 그 키를 받은 광고 계정 번호가 아닙니다. "
                "SA API 사용 관리 화면의 세 값을 공백 없이 다시 넣어 주세요.")
    if e.status == 0:
        return "네이버 서버에 연결하지 못했습니다. 잠시 뒤 다시 돌려 주세요."
    if e.status == 429:
        return "호출이 너무 많다고 합니다. 10분 뒤 다시 돌려 주세요."
    return "네이버가 거절했습니다. 이 화면을 캡처해서 보여 주세요."


def check_secrets(env) -> list[tuple[str, str, str]]:
    rows = []
    for name, how in REQUIRED.items():
        keys = name.split(" / ")
        have = any(env.get(k, "").strip() for k in keys)
        rows.append((OK if have else FAIL, f"설정값 {name}", "들어 있음" if have else f"비어 있음 — {how}"))
    url = env.get("DASHBOARD_URL", "")
    if "homepage.ur-team.com" in url:
        rows.append((FAIL, "DASHBOARD_URL", "homepage.ur-team.com 은 광고 화면이 막혀 있습니다. workers.dev 주소를 넣어 주세요."))
    return rows


def check_naver(env, make=NaverAds, today: dt.date | None = None, max_accounts: int = 5,
                extra: list[dict] | None = None) -> list[tuple[str, str, str]]:
    rows = []
    if extra is None:
        extra, note = dashboard_accounts(env)
        if note:
            rows.append((WARN, "홈페이지 저장 키", note))
    if any(a.get("agency") for a in extra or []):
        rows.append((OK, "홈페이지 저장 키", "운영사 콘솔에 넣은 대행사 키를 받아옴"))
    per_acct = [a for a in extra or [] if not a.get("agency")]
    if per_acct:
        rows.append((OK, "홈페이지 저장 키", f"광고 계정 {len(per_acct)}개의 키를 받아옴"))
    try:
        acc = load_accounts(env, make=make, extra=extra)
    except SystemExit as e:
        return [(FAIL, "네이버 키", str(e))]
    except NaverAdsError as e:
        return [(FAIL, "네이버 키", f"HTTP {e.status} — {naver_hint(e)}")]
    rows.append((OK, "네이버 키", f"광고 계정 {len(acc.clients)}개를 볼 수 있음"))
    for n in acc.notes:
        rows.append((WARN, "네이버 계정 설정", n))
    today = today or dt.datetime.now(KST).date()
    since, until = (today - dt.timedelta(days=7)).isoformat(), (today - dt.timedelta(days=1)).isoformat()
    for i, c in enumerate(acc.clients[:max_accounts], 1):
        label = f"광고 계정 {i}"
        try:
            api = acc.api_for(c["id"])
            camps = api.campaigns(c["id"])
        except NaverAdsError as e:
            rows.append((FAIL, f"{label} 캠페인 목록", f"HTTP {e.status} — {naver_hint(e)}"))
            continue
        live = [x["nccCampaignId"] for x in camps if str(x.get("status", "")).upper() != "DELETED"]
        if not live:
            rows.append((WARN, f"{label} 캠페인", "캠페인이 없습니다 (리포트에 나올 것이 없음)"))
            continue
        rows.append((OK, f"{label} 캠페인", f"{len(live)}개"))
        try:
            st = api.stats(c["id"], live[:100], since, until)
            cost = sum(float(v.get("salesAmt") or 0) for v in st.values())
            conv = sum(float(v.get("ccnt") or 0) for v in st.values())
            rows.append((OK if cost > 0 else WARN, f"{label} 지난 7일 성과",
                         "광고비·클릭을 받아옴" if cost > 0 else "지난 7일 광고비가 0입니다 (광고가 꺼져 있나요?)"))
            if cost > 0 and conv == 0:
                rows.append((WARN, f"{label} 전환 추적", "지난 7일 전환이 0건 — 네이버 전환 추적(프리미엄 로그분석)이 "
                                                    "안 깔렸으면 이익 대신 클릭 효율로만 판단합니다"))
            if api.no_conv_amt:
                rows.append((WARN, f"{label} 전환매출", "네이버가 전환매출 항목을 주지 않아 매출 없이 계산합니다"))
        except NaverAdsError as e:
            rows.append((FAIL, f"{label} 성과 조회", f"HTTP {e.status} — {naver_hint(e)}"))
        try:
            day = (today - dt.timedelta(days=2)).isoformat()
            got = api.stat_reports(c["id"], "AD_CONVERSION_DETAIL", [day], wait=60)
            rows.append((OK, f"{label} 전환 상세 보고서", "받아옴 (구매만 골라 계산 가능)" if got else
                         "아직 준비 안 됨 — 매일 리포트에서는 다시 시도하고, 안 되면 모든 전환으로 계산"))
        except Exception as e:  # noqa: BLE001
            rows.append((WARN, f"{label} 전환 상세 보고서", f"받지 못함({type(e).__name__}) — 모든 전환 기준으로 계산합니다"))
        biz = api.bizmoney(c["id"])
        rows.append((OK if biz is not None else WARN, f"{label} 비즈머니",
                     "잔액 조회 됨" if biz is not None else "잔액 조회 안 됨 — 잔액 부족 알림만 빠집니다"))
    if len(acc.clients) > max_accounts:
        rows.append((OK, "나머지 광고 계정", f"{len(acc.clients) - max_accounts}개는 같은 키라 점검 생략"))
    return rows


def check_dashboard(env) -> list[tuple[str, str, str]]:
    url, token = env.get("DASHBOARD_URL", "").strip(), env.get("DASHBOARD_TOKEN", "").strip()
    if not (url and token):
        return []
    from run import Dashboard
    try:
        Dashboard(url, token).actions(dt.date.today().isoformat())      # 읽기만 함
        return [(OK, "홈페이지 연동", "연동 키가 맞습니다")]
    except RuntimeError as e:
        msg = str(e)
        return [(FAIL, "홈페이지 연동", "연동 키가 틀렸습니다 — /super/ads 에서 새로 발급해 DASHBOARD_TOKEN 에 넣어 주세요"
                 if "401" in msg else f"홈페이지가 거절했습니다 ({msg.split('→')[-1].strip()})")]
    except Exception as e:  # noqa: BLE001
        return [(FAIL, "홈페이지 연동", f"홈페이지에 연결하지 못함({type(e).__name__}) — DASHBOARD_URL 주소를 확인해 주세요")]


def check_mail(env) -> list[tuple[str, str, str]]:
    user, pw = env.get("SMTP_USER", "").strip(), env.get("SMTP_PASS", "").strip()
    if not (user and pw):
        return []
    try:
        from mailer import SMTP_HOST, SMTP_PORT                # 실제 발송과 같은 서버로 확인
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ssl.create_default_context(), timeout=30) as s:
            s.login(user, pw)                       # 로그인만, 보내지 않음
        return [(OK, "메일 로그인", "됩니다")]
    except smtplib.SMTPAuthenticationError:
        return [(FAIL, "메일 로그인", "거절됨 — 보내는 메일 계정(SMTP_USER)과 비밀번호(SMTP_PASS)를 확인해 주세요. "
                                     "다음 메일은 설정 → IMAP/SMTP 사용이 켜져 있어야 합니다.")]
    except Exception as e:  # noqa: BLE001
        return [(FAIL, "메일 로그인", f"연결 실패({type(e).__name__})")]


def check_ai(env) -> list[tuple[str, str, str]]:
    """AI 연결 확인 (글을 쓰지 않는 조회라 비용 없음). 없어도 리포트는 나갑니다."""
    import ai
    fed = ai.federation_ready() and not env.get("ANTHROPIC_API_KEY", "").strip()
    name = "AI 연결 (ID 페더레이션)" if fed else "AI 키"
    if not ai.ai_ready():
        half = [v for v in ai.FED_VARS if env.get(v, "").strip()]
        if half:
            miss = [v for v in ai.FED_VARS if v not in half]
            return [(FAIL, "AI 연결 (ID 페더레이션)", f"{', '.join(miss)} 가 비어 있습니다 — GitHub Variables 에 넣어 주세요")]
        return [(WARN, "AI 연결", "없음 — 리포트는 AI 코멘트·제안 없이 나갑니다")]
    try:
        ai.client().models.list(limit=1)
        return [(OK, name, "됩니다")]
    except Exception as e:  # noqa: BLE001
        kind = type(e).__name__
        if fed and ("Authentication" in kind or "WorkloadIdentity" in kind or "IdentityToken" in kind):
            why = " ".join(str(e).split())[:160]
            return [(FAIL, name, "Anthropic 이 출입증을 거절했습니다 — 콘솔 워크로드 ID → 인증 기록에서 이유를 보세요. "
                                 "흔한 원인: 규칙의 '허용된 이벤트'가 '푸시만'(매일 실행은 예약·수동 실행), 저장소·브랜치 이름 불일치. "
                                 f"(받은 답: {why})")]
        if "Authentication" in kind:
            return [(FAIL, name, "키가 틀렸습니다 — console.anthropic.com 에서 새로 만들어 넣어 주세요")]
        return [(FAIL, name, f"확인 실패({kind}) — 리포트는 AI 코멘트 없이도 나갑니다")]


def render(rows: list[tuple[str, str, str]]) -> str:
    fails = sum(r[0] == FAIL for r in rows)
    warns = sum(r[0] == WARN for r in rows)
    head = ("## 🎉 모두 준비됐습니다 — 이제 mode: test 로 돌려 보세요" if not fails else
            f"## ❌ 고칠 것 {fails}개 — 아래 '❌' 줄의 방법대로 고친 뒤 다시 check 로 돌려 주세요")
    lines = [head, "", f"(주의 {warns}개는 리포트는 나가지만 일부 기능이 빠진다는 뜻)" if warns else "", "",
             "| | 항목 | 결과 |", "|---|---|---|"]
    lines += [f"| {s} | {name} | {msg.replace('|', '/')} |" for s, name, msg in rows]
    return "\n".join(lines) + "\n"


def main() -> int:
    env = os.environ
    rows = check_secrets(env)
    rows += check_naver(env)
    rows += check_dashboard(env)
    rows += check_mail(env)
    rows += check_ai(env)
    text = render(rows)
    print(text)
    if env.get("GITHUB_STEP_SUMMARY"):
        with open(env["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text)
    return 1 if any(r[0] == FAIL for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
