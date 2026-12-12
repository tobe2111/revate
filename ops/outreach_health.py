#!/usr/bin/env python3
"""제휴 메일 주간 건강 점검 (월요일 오전). AI 없이 GitHub 실행 기록만 읽음.

지난 7일 '제휴 제안 메일 자동 발송'(outreach.yml) 실행 기록에서
  - 실행이 실패했는지, 안전장치가 발송을 멈췄는지, 메일 서버 하루 한도에 걸렸는지
  - 안전장치 줄의 반송 · 수신거부 비율
  - 결과 요약의 성공 · 실패 통수, 중단 사유, 보고 메일 실패
를 읽어 좋음 / 주의 / 위험 으로 판정하고, 주의 · 위험일 때만 대표님(REPORT_TO)께 메일.
발송을 꺼 둔 주(모든 실행이 건너뜀)는 '멈춤'으로 보고 조용히 넘어감.
메일함 · 시트 · 고객에게는 접속하지 않고, 아무것도 보내거나 바꾸지 않음.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import KST, job_log, jobs, log, mail, runs, when  # noqa: E402

WORKFLOW = "outreach.yml"
DAYS = 7
BOUNCE_WARN, BOUNCE_BAD = 0.03, 0.05      # send.py 안전장치 멈춤 기준이 5%, 1%
UNSUB_WARN, UNSUB_BAD = 0.005, 0.01

SAFETY = re.compile(r"안전장치: 최근 \d+일 발송 (\d+)통 · 반송 (\d+)건\(([\d.]+)%\) · 수신거부 (\d+)건\(([\d.]+)%\)")
SAFETY_SKIP = re.compile(r"안전장치: 최근 \d+일 발송 (\d+)통 \(기준")
OK = re.compile(r"새 업체 성공: (\d+)통")
FAIL = re.compile(r"\| 실패: (\d+)통")
FUP = re.compile(r"후속 메일\(첫 메일 \d+일 뒤 무응답 업체\): (\d+)통")
STOP = re.compile(r"중단 사유: ([^|\n]+)")


def parse_log(text: str) -> dict:
    """작업 기록 한 개에서 필요한 것만 뽑음."""
    out: dict = {"ok": 0, "fail": 0, "fup": 0, "stops": [], "halted": False, "limit_hit": False, "report_failed": False}
    for m in SAFETY.finditer(text):
        out["safety"] = {"sent": int(m[1]), "bounce": int(m[2]), "br": float(m[3]) / 100,
                         "unsub": int(m[4]), "ur": float(m[5]) / 100}
    for m in SAFETY_SKIP.finditer(text):
        out.setdefault("sent7", int(m[1]))
    out["ok"] = sum(int(x) for x in OK.findall(text))
    out["fail"] = sum(int(x) for x in FAIL.findall(text))
    out["fup"] = sum(int(x) for x in FUP.findall(text))
    out["stops"] = [s.strip() for s in STOP.findall(text)]
    out["halted"] = "오늘은 발송하지 않았습니다" in text and "멈춘 이유" in text
    out["limit_hit"] = "sending limit exceeded" in text.lower()
    out["report_failed"] = "보고 메일 실패" in text
    return out


def short(why: str) -> str:
    """중단 사유에서 메일 서버 원문(영어 오류 · 주소)을 떼고 앞부분만."""
    why = re.split(r"[:(]\s*\(?\d{3},|\(\d{3},|b'", why)[0].strip().rstrip(":").strip()
    return why[:80]


def judge(run_list: list[dict], logs_of) -> dict:
    """run_list: 지난 7일 실행들. logs_of(run) → 그 실행의 작업 기록 글 목록.
    돌려줌: {grade: 좋음|주의|위험|멈춤, reasons: [..], lines: [..]}"""
    done = [r for r in run_list if r.get("status") == "completed"]
    real = [r for r in done if r.get("conclusion") not in ("skipped", "cancelled")]
    if not real:
        return {"grade": "멈춤", "reasons": ["지난 7일 발송 실행이 모두 건너뜀(자동 발송을 꺼 둔 상태)"], "lines": []}
    newest = max(done, key=lambda r: r["created_at"])
    if newest.get("conclusion") == "skipped":
        # 지금 발송을 꺼 둔 상태(대표님이 멈춤). 꺼지기 전 문제를 다시 알리지 않음.
        return {"grade": "멈춤", "reasons": ["가장 최근 발송 실행이 건너뜀(자동 발송을 꺼 둔 상태)"], "lines": []}
    bad, warn, lines = [], [], []
    ok = fail = fup = 0
    worst_br = worst_ur = 0.0
    for r in sorted(real, key=lambda r: r["created_at"]):
        day = when(r["created_at"]).astimezone(KST).strftime("%m/%d")
        if r.get("conclusion") in ("failure", "timed_out", "startup_failure"):
            bad.append(f"{day} 발송 실행이 실패로 끝남")
        for text in logs_of(r):
            p = parse_log(text)
            ok, fail, fup = ok + p["ok"], fail + p["fail"], fup + p["fup"]
            if p["halted"]:
                bad.append(f"{day} 안전장치가 발송을 멈춤(반송 · 수신거부 비율 초과)")
            if p["limit_hit"]:
                bad.append(f"{day} 메일 서버 하루 발송 한도에 걸림")
            if p["report_failed"]:
                warn.append(f"{day} 발송 결과 보고 메일을 못 보냄")
            for why in p["stops"]:
                if p["limit_hit"] and "한도" in why:
                    continue
                warn.append(f"{day} 중간에 멈춤: {short(why)}")
            s = p.get("safety")
            if s:
                worst_br, worst_ur = max(worst_br, s["br"]), max(worst_ur, s["ur"])
    if worst_br > BOUNCE_BAD:
        bad.append(f"반송 비율 {worst_br:.1%} (멈춤 기준 5% 초과)")
    elif worst_br >= BOUNCE_WARN:
        warn.append(f"반송 비율 {worst_br:.1%} (3% 이상, 주소 목록 점검 필요)")
    if worst_ur > UNSUB_BAD:
        bad.append(f"수신거부 비율 {worst_ur:.1%} (멈춤 기준 1% 초과)")
    elif worst_ur >= UNSUB_WARN:
        warn.append(f"수신거부 비율 {worst_ur:.1%} (0.5% 이상)")
    if ok + fail and fail / (ok + fail) > 0.10:
        warn.append(f"보낸 메일 중 실패 {fail}통 (10% 넘음)")
    lines.append(f"지난 7일 실행 {len(real)}번 (건너뜀 {len(done) - len(real)}번)")
    lines.append(f"새 업체 성공 {ok}통 · 실패 {fail}통 · 후속 메일 {fup}통")
    if worst_br or worst_ur:
        lines.append(f"가장 높았던 반송 비율 {worst_br:.1%} · 수신거부 비율 {worst_ur:.1%}")
    else:
        lines.append("반송 · 수신거부 비율은 아직 계산 전(최근 7일 발송이 300통 미만)")
    grade = "위험" if bad else "주의" if warn else "좋음"
    return {"grade": grade, "reasons": list(dict.fromkeys(bad + warn)), "lines": lines}


def main() -> None:
    now = dt.datetime.now(KST)
    since = now - dt.timedelta(days=DAYS)
    rs = runs(WORKFLOW, since)

    def logs_of(r):
        return [job_log(j["id"]) for j in jobs(r["id"]) if j.get("conclusion") not in ("skipped", None)]

    res = judge(rs, logs_of)
    log(f"제휴 메일 주간 건강: {res['grade']}")   # 공개 저장소라 숫자 · 사유는 로그에 남기지 않음
    if res["grade"] not in ("주의", "위험"):
        return
    body = (f"제휴 메일 주간 건강 점검 ({now:%m/%d})\n판정: {res['grade']}\n\n"
            + "\n".join(f"- {x}" for x in res["reasons"]) + "\n\n" + "\n".join(res["lines"])
            + "\n\n자세한 발송 내역은 시트의 '자동발송_로그' 탭에 있습니다.\n"
              "이 메일은 AI 없이 GitHub 실행 기록만 읽고 자동으로 보낸 것입니다.")
    mail(f"[제휴 메일 주간 점검] {now:%m/%d} {res['grade']}", body)


if __name__ == "__main__":
    main()
