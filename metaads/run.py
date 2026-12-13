"""메타 광고 AI 리포트 실행.

  python metaads/run.py demo                  가상 데이터로 리포트 만들기 (메타 연결 없이)
  python metaads/run.py check                 토큰 · 광고 계정 연결 점검 (아무것도 바꾸지 않음)
  python metaads/run.py report --account 123  실제 광고 계정 리포트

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
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "naverads"))

from analyze import Settings                       # noqa: E402
from analyze_meta import analyze                   # noqa: E402
from meta_api import MetaAds, MetaAdsError         # noqa: E402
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


def periods(today: dt.date) -> dict:
    until = today - dt.timedelta(days=1)         # 오늘 치는 아직 집계 중
    return {"since": until - dt.timedelta(days=PERIOD_DAYS - 1), "until": until,
            "recent": (until - dt.timedelta(days=6), until),
            "prior": (until - dt.timedelta(days=13), until - dt.timedelta(days=7))}


def settings(args) -> Settings:
    return Settings.from_dict({"margin": args.margin, "organic": args.organic, "vat": not args.no_vat,
                               "minClicks": args.min_clicks, "leadValue": args.lead_value})


def save(rep: dict, out: Path) -> tuple[Path, bool]:
    text = ai_comment(rep)
    lines = text.splitlines() if text else rule_comment(rep)
    rep["comment"] = lines
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    page = out / "report.html"
    page.write_text(build_html(rep, lines, bool(text)), encoding="utf-8")
    return page, bool(text)


def cmd_demo(args) -> int:
    daily, recent, prior, acct = demo_data.generate(until=dt.date.today() - dt.timedelta(days=1))
    rep = analyze(daily, recent, prior, settings(args), basis=args.basis, account=acct)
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
    try:
        accts = api.ad_accounts()
        summary(f"✅ 이 토큰으로 볼 수 있는 광고 계정: {len(accts)}개")
        if not accts:
            summary("⚠️ 볼 수 있는 광고 계정이 없습니다. 샌드박스 계정을 만들었다면 토큰을 다시 받아 보세요.")
    except MetaAdsError as e:
        ok = False
        summary(f"⚠️ 광고 계정 목록 실패 (코드 {e.code}) → {e.hint}")
    acct_id = args.account or os.environ.get("META_AD_ACCOUNT_ID", "").strip()
    if not acct_id:
        summary("⚠️ 점검할 광고 계정 번호(META_AD_ACCOUNT_ID)가 없습니다. 넣으면 성과 조회까지 확인합니다.")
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
    try:
        from ai import ai_ready
        summary("✅ AI 연결 설정 있음" if ai_ready() else "⚠️ AI 연결 설정이 없어 기본 요약으로 나갑니다 (선택 사항).")
    except ImportError:
        summary("⚠️ anthropic 패키지가 없어 AI 코멘트 없이 기본 요약으로 나갑니다.")
    return 0 if ok else 1


def cmd_report(args) -> int:
    acct_id = args.account or os.environ.get("META_AD_ACCOUNT_ID", "").strip()
    if not acct_id:
        summary("❌ 광고 계정 번호가 없습니다. --account 또는 META_AD_ACCOUNT_ID 를 넣어 주세요.")
        return 1
    api = MetaAds.from_env()
    p = periods(dt.date.today())
    try:
        info = api.account(acct_id)
        daily = api.daily_ad_rows(acct_id, p["since"].isoformat(), p["until"].isoformat())
        recent = api.window_ad_rows(acct_id, *(d.isoformat() for d in p["recent"]))
        prior = api.window_ad_rows(acct_id, *(d.isoformat() for d in p["prior"]))
    except MetaAdsError as e:
        summary(f"❌ 메타 성과 조회 실패 (코드 {e.code}) → {e.hint}")
        return 1
    if not daily:
        summary("⚠️ 최근 28일 성과가 없습니다. 샌드박스(연습용) 계정이면 정상입니다. 리포트 모양은 `demo` 로 확인하세요.")
        return 0
    rep = analyze(daily, recent, prior, settings(args), basis=args.basis,
                  since=p["since"].isoformat(), until=p["until"].isoformat(),
                  account={"id": info.get("id"), "name": info.get("name", ""), "currency": info.get("currency")})
    if CI:     # 공개 로그 — 개수만. 결과 파일도 올리지 않음 (워크플로에서 업로드 안 함)
        summary(f"✅ 분석 완료: 소재 {len(rep['ads'])}개 · 판정 {rep['byVerdict']} · 지친 소재 {len(rep['fatigue'])}개")
        return 0
    page, ai_used = save(rep, Path(args.out))
    summary(f"✅ 리포트 완료 ({'AI 코멘트' if ai_used else '기본 요약'}): {page}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="메타 광고 AI 리포트")
    ap.add_argument("mode", choices=["demo", "check", "report"])
    ap.add_argument("--account", default="")
    ap.add_argument("--margin", type=float, default=30.0)
    ap.add_argument("--organic", type=float, default=0.0)
    ap.add_argument("--min-clicks", type=int, default=30)
    ap.add_argument("--lead-value", type=float, default=0.0,
                    help="상담 신청 1건이 평균 얼마의 매출이 되는지(원) = 계약률 × 계약 금액. 0 이면 평균 신청 단가와 비교")
    ap.add_argument("--no-vat", action="store_true", help="광고비에 부가세 10%를 더하지 않음")
    ap.add_argument("--basis", choices=["click", "all"], default="click",
                    help="click = 누르고 산 구매만 인정(기본), all = 메타 화면처럼 보기만 한 구매도 포함")
    ap.add_argument("--out", default="metaads-out")
    args = ap.parse_args(argv)
    return {"demo": cmd_demo, "check": cmd_check, "report": cmd_report}[args.mode](args)


if __name__ == "__main__":
    sys.exit(main())
