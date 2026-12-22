#!/usr/bin/env python3
"""홈페이지의 '보낼 편지함'(확인 메일 · 새 문의 알림)을 가져와 회사 메일로 보냅니다.

홈페이지에는 메일 발송 설정이 없어서, 보낼 것이 생기면 홈페이지가 이 실행을 시작합니다(5분마다 확인).
한 통 보낼 때마다 바로 '보냄'을 알려, 도중에 끊겨도 이미 보낸 메일이 또 가지 않게 합니다.
로그는 누구나 볼 수 있으므로 통수와 오류 종류만 남깁니다 (주소 · 제목 · 내용은 남기지 않음).
"""
from __future__ import annotations

import html
import re
import smtplib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mailer import Mailer, message, temporary      # noqa: E402
from run import Dashboard, env, log                # noqa: E402

ROUNDS = 5      # 한 번에 20통씩, 한 실행에 많아야 100통


def plain(body: str) -> str:
    """HTML 메일의 글자만 (링크는 주소를 같이 적음)."""
    s = re.sub(r'<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', r"\2 (\1)", body, flags=re.S)
    s = re.sub(r"</(p|div|h1)>|<br\s*/?>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    return re.sub(r"\n\s*\n+", "\n\n", "\n".join(x.strip() for x in s.splitlines())).strip() + "\n"


def refused(e: BaseException) -> bool:
    """받는 주소가 없거나 메일 서버가 아예 거절함: 다시 보내도 같음."""
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return all(code >= 500 for code, _ in e.recipients.values())
    return isinstance(e, ValueError)               # 메일 머리글에 넣을 수 없는 주소


def send_all(dash, mailer) -> tuple[int, int]:
    sent = failed = 0
    for _ in range(ROUNDS):
        mails = (dash.call("POST", "/ads/api/outbox/claim", {}) or {}).get("mails") or []
        if not mails:
            break
        stop = False
        for m in mails:
            try:
                mailer.send(message(m["to"], m["subject"], m["html"], plain(m["html"])), [m["to"]])
                ok, final = True, False
                sent += 1
            except Exception as e:  # noqa: BLE001
                ok, final = False, refused(e)
                failed += 1
                stop = stop or not (final or temporary(e))      # 로그인 실패 · 한도 초과면 이번엔 더 가져오지 않음
                log(f"메일 한 통 실패 ({type(e).__name__})")
            dash.call("POST", "/ads/api/outbox/done", {"id": m["id"], "ok": ok, "final": final})
        if stop or failed:
            break
    return sent, failed


def main() -> None:
    dash = Dashboard(env("DASHBOARD_URL"), env("DASHBOARD_TOKEN"))
    sent, failed = send_all(dash, Mailer(env("SMTP_USER"), env("SMTP_PASS")))
    log(f"보낸 메일 {sent}통 · 실패 {failed}통")
    if failed and not sent:
        sys.exit(1)


if __name__ == "__main__":
    main()
