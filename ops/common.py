"""AI 없이 도는 점검들이 같이 쓰는 것: GitHub 읽기 · 내부 알림 메일.

이 저장소는 공개라 실행 기록(로그)도 누구나 볼 수 있다. 그래서 점검 결과의 숫자 · 내용은 로그에 남기지 않고
대표님 메일(REPORT_TO, 내부 주소)로만 보낸다. 로그에는 한 줄 판정만 남긴다.
메일까지 못 보내면 실행을 '실패'로 끝내 GitHub 가 저장소 주인에게 실패 메일을 보내게 한다(두 번째 연락 길).
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid

KST = dt.timezone(dt.timedelta(hours=9))
SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465


def log(msg: str) -> None:
    print(f"[{dt.datetime.now(KST):%H:%M:%S}] {msg}", flush=True)


def when(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: D401 - 리다이렉트는 직접 따라감(열쇠를 다른 서버로 보내지 않으려고)
        return None


def _open(url: str, headers: dict, timeout: int = 60):
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        return opener.open(urllib.request.Request(url, headers=headers), timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
            # 실행 기록 파일은 다른 저장소 주소로 넘어간다. 그쪽엔 GitHub 열쇠를 보내지 않는다.
            return urllib.request.urlopen(urllib.request.Request(e.headers["Location"], headers={"User-Agent": headers["User-Agent"]}), timeout=timeout)
        raise


def gh_raw(path: str) -> bytes:
    """GitHub API 읽기 (잠깐 오류면 두 번 더)."""
    repo = os.environ["GITHUB_REPOSITORY"]
    headers = {"Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": "application/vnd.github+json",
               "User-Agent": "ops-check-bot"}
    for attempt in range(3):
        try:
            with _open(f"https://api.github.com/repos/{repo}/{path}", headers) as r:
                return r.read()
        except Exception:  # noqa: BLE001
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))
    return b""


def gh(path: str):
    return json.loads(gh_raw(path) or b"{}")


def runs(workflow: str, since: dt.datetime) -> list[dict]:
    q = urllib.parse.quote(f">={since.astimezone(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ}")
    return gh(f"actions/workflows/{workflow}/runs?per_page=100&created={q}").get("workflow_runs") or []


def jobs(run_id) -> list[dict]:
    return gh(f"actions/runs/{run_id}/jobs?per_page=100").get("jobs") or []


def job_log(job_id) -> str:
    return gh_raw(f"actions/jobs/{job_id}/logs").decode("utf-8", "replace")


def mail(subject: str, text: str) -> None:
    """내부 주소(REPORT_TO)로만 보냄. 설정이 없거나 못 보내면 실행을 실패로 끝냄."""
    user, pw = os.environ.get("SMTP_USER", "").strip(), os.environ.get("SMTP_PASS", "")
    to = [a.strip() for a in os.environ.get("REPORT_TO", "").split(",") if a.strip()]
    if not (user and pw and to):
        sys.exit("알릴 문제가 있는데 메일 설정(SMTP_USER · SMTP_PASS · REPORT_TO)이 없습니다 (GitHub 실패 알림으로 대신 알림)")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, user, ", ".join(to)
    msg["Date"], msg["Message-ID"] = format_datetime(dt.datetime.now(KST)), make_msgid(domain=user.split("@")[-1])
    msg.set_content(text)
    msg.add_alternative(f'<pre style="font-family:inherit;white-space:pre-wrap;font-size:14px">{html.escape(text)}</pre>', subtype="html")
    try:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ssl.create_default_context(), timeout=60) as s:
            s.login(user, pw)
            s.send_message(msg, to_addrs=to)
    except Exception as e:  # noqa: BLE001
        sys.exit(f"알릴 문제가 있는데 메일을 보내지 못했습니다: {type(e).__name__} (GitHub 실패 알림으로 대신 알림)")
    log(f"알림 메일 보냄 ({len(to)}곳)")
