"""구글 광고 갱신 토큰(GOOGLE_ADS_REFRESH_TOKEN) 받기. 내 컴퓨터에서 한 번만 실행합니다.

  python googleads/get_refresh_token.py

1. OAuth 클라이언트 ID · 보안 비밀을 물어봅니다 (구글 클라우드 → 사용자 인증 정보, 유형 '데스크톱 앱').
2. 브라우저가 열리면 **대행사 관리자 계정(MCC)에 접근할 수 있는 구글 계정**으로 로그인하고 허용을 누릅니다.
3. 화면에 갱신 토큰이 나옵니다. 운영사 콘솔 → 설정 · 보안 → 열쇠 칸의 '구글 광고 갱신 토큰'에 붙여 넣습니다.

토큰은 이 컴퓨터 화면에만 나오고 어디에도 보내지 않습니다 (구글 로그인 서버 말고는).
표준 라이브러리만 씁니다 (설치할 것 없음).
"""

from __future__ import annotations

import getpass
import hashlib
import base64
import http.server
import json
import secrets
import socket
import urllib.parse
import urllib.request
import webbrowser

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/adwords"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main() -> None:
    client_id = input("OAuth 클라이언트 ID (….apps.googleusercontent.com): ").strip()
    client_secret = getpass.getpass("OAuth 클라이언트 보안 비밀 (입력해도 화면에 안 보임): ").strip()
    port = free_port()
    redirect = f"http://127.0.0.1:{port}"
    state = secrets.token_urlsafe(16)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    got: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<p>완료했습니다. 이 창을 닫고 터미널로 돌아가세요.</p>".encode())

        def log_message(self, *a):
            pass

    print("\n브라우저를 엽니다. 안 열리면 아래 주소를 직접 여세요:\n" + url + "\n")
    webbrowser.open(url)
    with http.server.HTTPServer(("127.0.0.1", port), Handler) as srv:
        while "code" not in got and "error" not in got:
            srv.handle_request()
    if got.get("error"):
        raise SystemExit(f"구글이 거절했습니다: {got['error']}")
    if got.get("state") != state:
        raise SystemExit("요청 확인 값이 맞지 않습니다. 다시 실행해 주세요.")
    data = urllib.parse.urlencode({"code": got["code"], "client_id": client_id, "client_secret": client_secret,
                                   "redirect_uri": redirect, "grant_type": "authorization_code",
                                   "code_verifier": verifier}).encode()
    with urllib.request.urlopen(urllib.request.Request(TOKEN_URL, data=data, method="POST")) as r:
        body = json.loads(r.read().decode())
    token = body.get("refresh_token")
    if not token:
        raise SystemExit("갱신 토큰이 오지 않았습니다. 구글 계정 → 보안 → 타사 액세스에서 이 앱을 지우고 다시 실행해 주세요.")
    print("\n갱신 토큰 (GOOGLE_ADS_REFRESH_TOKEN):\n\n" + token + "\n")
    print("운영사 콘솔 → 설정 · 보안 → 열쇠 칸 '구글 광고 갱신 토큰'에 붙여 넣으세요. 다른 곳에 저장하지 마세요.")


if __name__ == "__main__":
    main()
