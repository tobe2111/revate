#!/usr/bin/env python3
"""하루 두 번(10:40 · 18:40) 광고 자동화가 제대로 돌았는지 GitHub 실행 기록으로 확인, 문제가 있을 때만 대표님께 메일.

확인하는 것
  - 오늘 아침 광고 리포트가 돌았는지, 묶음 중 실패한 것이 있는지, 결과 메일이 실패했는지
  - 구글 · 메타 아침 분석이 돌았는지, 마지막 실행이 실패로 끝났는지
  - 1시간 점검(긴급 알림)이 3시간 넘게 멈췄는지, 지난 24시간에 실패한 적이 있는지
같은 문제는 하루 한 번만 알림 (HEALTH_STATE 파일, 워크플로가 캐시로 보관).
메일까지 못 보내면 이 실행을 '실패'로 끝내 GitHub 가 저장소 주인에게 실패 메일을 보내게 함 (두 번째 연락 길).
홈페이지 · 네이버에는 접속하지 않음, 광고 설정을 바꾸지 않음. 로그에 고객 이름 · 주소를 남기지 않음.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

KST = dt.timezone(dt.timedelta(hours=9))
BAD = ("failure", "timed_out", "cancelled", "startup_failure")
WATCH_GAP_HOURS = 3          # 1시간 점검은 매시 10분 (아침 8시대만 쉼), 3시간 넘게 없으면 멈춘 것
REPORT_START = dt.time(7, 30)  # 아침 리포트는 8시 시작 (예비 9시), 그보다 앞선 실행은 어제 몫


def log(msg: str) -> None:
    from analyze import public_text
    print(f"[{dt.datetime.now(KST):%H:%M:%S}] {public_text(msg)}", flush=True)


def when(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def gh(path: str):
    """GitHub API 읽기 (잠깐 오류면 두 번 더)."""
    repo = os.environ["GITHUB_REPOSITORY"]
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/{path}", headers={
        "Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": "application/vnd.github+json",
        "User-Agent": "ads-health-bot"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception:  # noqa: BLE001
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))


def runs(workflow: str, since: dt.datetime) -> list[dict]:
    q = urllib.parse.quote(f">={since.astimezone(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ}")
    return gh(f"actions/workflows/{workflow}/runs?per_page=100&created={q}").get("workflow_runs") or []


def jobs(run_id) -> list[dict]:
    return gh(f"actions/runs/{run_id}/jobs?per_page=100").get("jobs") or []


def report_problems(now: dt.datetime, report_runs: list[dict], jobs_of) -> dict[str, str]:
    """오늘 아침 리포트. jobs_of(run_id) → 그 실행의 작업 목록."""
    start = dt.datetime.combine(now.astimezone(KST).date(), REPORT_START, KST)
    if now < start + dt.timedelta(hours=2):        # 8시 실행이 끝나기 전엔 판단하지 않음
        return {}
    today = sorted((r for r in report_runs if when(r["created_at"]) >= start), key=lambda r: r["created_at"], reverse=True)
    out: dict[str, str] = {}
    pending = False
    latest_ran = None
    for r in today:
        js = jobs_of(r["id"])
        if any(j.get("name") == "finish" and j.get("conclusion") in BAD for j in js):
            out["finish_failed"] = "오늘 아침 광고 리포트의 결과 메일(대표님께 가는 요약)을 보내지 못했습니다."
        if r.get("status") != "completed":
            pending = True
            continue
        ran = [j for j in js if str(j.get("name", "")).startswith("report") and j.get("conclusion") not in (None, "skipped")]
        if ran and latest_ran is None:
            latest_ran = ran
    if latest_ran is None and not pending:
        out["report_missing"] = ("오늘 아침 광고 리포트가 돌지 않았습니다. 홈페이지가 8시에 시작하지 못했고 "
                                 "GitHub 예비 실행도 아직 오지 않았습니다.")
    elif latest_ran:
        bad = [j for j in latest_ran if j.get("conclusion") in BAD]
        if bad:
            out["report_failed"] = (f"오늘 아침 광고 리포트 묶음 {len(latest_ran)}개 중 {len(bad)}개가 실패했습니다. "
                                    "그 묶음 고객은 오늘 분석 · 자동 운영이 빠졌을 수 있습니다.")
    return out


def media_problems(now: dt.datetime, name: str, key: str, media_runs: list[dict]) -> dict[str, str]:
    """구글 · 메타 아침 분석 (7시 40분 · 50분 시작, 예비는 GitHub 예약). 마지막으로 끝난 실행을 기준으로 봄."""
    start = dt.datetime.combine(now.astimezone(KST).date(), REPORT_START, KST)
    if now < start + dt.timedelta(hours=2):
        return {}
    today = sorted((r for r in media_runs if when(r["created_at"]) >= start), key=lambda r: r["created_at"], reverse=True)
    if not today:
        return {f"{key}_missing": f"오늘 아침 {name} 광고 분석이 돌지 않았습니다. {name} 화면의 숫자가 어제 것 그대로일 수 있습니다."}
    done = [r for r in today if r.get("status") == "completed"]
    if done and len(done) == len(today) and done[0].get("conclusion") in BAD:
        return {f"{key}_failed": f"오늘 {name} 광고 분석이 실패로 끝났습니다. 일부 계정은 어제 숫자 그대로이거나 자동 운영이 빠졌을 수 있습니다."}
    return {}


def watch_problems(now: dt.datetime, watch_runs: list[dict]) -> dict[str, str]:
    """1시간 점검(긴급 알림), 지난 24시간."""
    out: dict[str, str] = {}
    recent = [r for r in watch_runs if when(r["created_at"]) >= now - dt.timedelta(hours=24)]
    last = max((when(r["created_at"]) for r in recent), default=None)
    if last is None or now - last > dt.timedelta(hours=WATCH_GAP_HOURS):
        h = "24시간 넘게" if last is None else f"{(now - last).total_seconds() / 3600:.0f}시간째"
        out["watch_gap"] = (f"1시간 점검(긴급 알림)이 {h} 돌지 않았습니다. "
                            "광고비 급증 · 클릭 0 · 비즈머니 부족을 지금은 알 수 없습니다.")
    bad = [r for r in recent if r.get("status") == "completed" and r.get("conclusion") in BAD]
    if bad:
        out["watch_failed"] = (f"지난 24시간 1시간 점검이 {len(bad)}번 실패했습니다 "
                               "(메일 서버 거절 · 홈페이지 오류 · 네이버 연결 문제 중 하나). "
                               "못 보낸 알림은 다음 시간에 다시 보냅니다.")
    return out


def main() -> None:
    from mailer import Mailer, message

    now = dt.datetime.now(KST)
    state_path = Path(os.environ.get("HEALTH_STATE", ".health-state.json"))
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        state = {}
    today = now.date().isoformat()
    told = set(state.get(today, []))

    found = {}
    found.update(report_problems(now, runs("naver-ads-report.yml", now - dt.timedelta(hours=30)), jobs))
    for name, key, file in (("구글", "google", "google-ads.yml"), ("메타", "meta", "meta-ads.yml")):
        found.update(media_problems(now, name, key, runs(file, now - dt.timedelta(hours=30))))
    found.update(watch_problems(now, runs("naver-ads-watch.yml", now - dt.timedelta(hours=25))))
    log(f"문제 {len(found)}건 ({', '.join(sorted(found)) or '없음'})")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("".join(f"- {v}\n" for v in found.values()) or "- 모두 정상\n")

    new = {k: v for k, v in found.items() if k not in told}
    state_path.write_text(json.dumps({today: sorted(told)}))      # 캐시 저장 단계가 늘 파일을 찾도록
    if not new:
        return
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    body = (f"{now:%m/%d %H:%M} 광고 자동화 상태 점검에서 문제를 찾았습니다.\n\n"
            + "\n\n".join(f"- {v}" for v in new.values())
            + f"\n\n실행 기록: https://github.com/{repo}/actions\n"
            "광고 설정은 바꾸지 않았습니다. 같은 문제는 오늘 다시 알리지 않습니다.")
    to = os.environ.get("REPORT_TO", "").strip()
    sent = False
    if to and os.environ.get("SMTP_USER"):
        try:
            m = Mailer(os.environ["SMTP_USER"], os.environ.get("SMTP_PASS", ""))
            m.send(message(to, f"[광고 자동화 점검] {now:%m/%d}, 문제 {len(new)}건", f"<pre>{html.escape(body)}</pre>", body), [to])
            m.close()
            sent = True
            log("대표님께 점검 메일 보냄")
        except Exception as e:  # noqa: BLE001, 받는 주소가 공개 로그에 찍히지 않게 종류만
            log(f"점검 메일 실패 {type(e).__name__}")
    if sent:
        state_path.write_text(json.dumps({today: sorted(told | set(new))}))
    else:
        print(body)
        sys.exit("문제를 찾았는데 메일을 보내지 못했습니다 (GitHub 실패 알림으로 대신 알림)")


if __name__ == "__main__":
    main()
