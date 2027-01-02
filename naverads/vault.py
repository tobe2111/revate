"""실행 사이에 넘기는 파일(GitHub 캐시 · 결과 파일)을 잠가서 저장하고, 공개 실행 기록에 오류를 안전하게 남김.

저장소가 공개라 캐시 · 결과 파일에 고객 자료를 그대로 두지 않음. 열쇠는 이미 있는 연동 키(DASHBOARD_TOKEN)에서 파일 종류마다 따로 만듦.
보고서 보관함(naver_api.seal)과 같은 방식이라 표준 라이브러리만 있으면 됨 (1시간 점검은 따로 설치하는 것이 없음).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from naver_api import seal, unseal


def key() -> str:
    return os.environ.get("DASHBOARD_TOKEN", "").strip()


def read(path, label: str) -> tuple[object, str]:
    """(내용, 상태). 상태: new(파일 없음) · ok · plain(잠그기 전에 저장된 옛 파일) · bad(열쇠가 다르거나 깨짐, 내용은 None)."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None, "new"
    state = "ok"
    try:
        if raw[:1] in (b"{", b"["):
            state = "plain"
        else:
            raw = unseal(raw, key(), label) if key() else None
        return (json.loads(raw), state) if raw else (None, "bad")
    except ValueError:
        return None, "bad"


def write(path, data, label: str) -> bool:
    """잠가서 저장. 열쇠가 없으면 저장하지 않고, 잠기지 않은 옛 파일이 캐시로 다시 올라가지 않게 지움."""
    if not key():
        Path(path).unlink(missing_ok=True)
        return False
    Path(path).write_bytes(seal(json.dumps(data, ensure_ascii=False).encode(), key(), label))
    return True


def relock(path, label: str) -> None:
    """옛 파일(잠기지 않음)이면 내용은 그대로 두고 바로 잠금. 실행이 도중에 멈춰도 그대로 다시 올라가지 않게."""
    data, state = read(path, label)
    if state == "plain":
        write(path, data, label)


def public_trace(e: BaseException) -> str:
    """공개 기록에 남길 오류: 종류와 코드 위치만. 오류 문구에는 응답 본문 · 주소가 섞일 수 있음."""
    import traceback
    at = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(e.__traceback__)]
    return f"오류로 멈춤: {type(e).__name__} ({' → '.join(at[-6:]) or '위치 모름'})"
