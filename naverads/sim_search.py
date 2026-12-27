"""매주 저절로 더 나은 판단 기준 찾기 (가상 계정만, 고객 계정 · 광고는 건드리지 않음).

1) 후보(판단 기준값 하나씩 위아래로)마다 가상 계정 8종 × 시장 2 × 시드 16 으로 8주 운영 → 지금 기준과 같은 시드끼리 비교
2) 어디서도 확실히 나빠지지 않고 한 곳 이상 확실히 좋아진 후보만, 처음 보는 시드 16개로 다시 확인
3) 다시 확인해도 그러면 '채택 후보'로 결과에 적고, REPORT_TO(내부 주소)로 알림 메일. 코드는 바꾸지 않음
   (채택은 사람이 SIMULATION.md 에 적고 값 바꾸고 sim_gate --update 로 기준을 갱신해 PR 로, 판단 품질 지킴이가 다시 확인)
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sim_gate as G  # noqa: E402

SEEDS = int(os.environ.get("SIM_SEARCH_SEEDS", "16"))
# 후보를 여러 대가 나눠 돌림. 12-27: 후보 18개를 한 대가 다 돌리면 2시간 반 제한을 넘겨 결과 없이 끊겼음
PART, PARTS = int(os.environ.get("SIM_SEARCH_PART", "0")), max(1, int(os.environ.get("SIM_SEARCH_PARTS", "1")))


def note(notes: list[str], line: str) -> None:
    """한 줄 나올 때마다 바로 찍음, 도중에 끊겨도 어디까지 했는지 남게."""
    notes.append(line)
    print(line, flush=True)


def candidates() -> list[dict]:
    """지금 값에서 한 칸씩 움직인 후보. 값은 코드에서 읽어 오므로 기준이 바뀌어도 늘 '지금' 근처를 찾음."""
    import analyze as A
    base = A.Settings()
    out = []
    def around(name, cur, steps, lo=None, hi=None, s_=False, rnd=3):
        for st in steps:
            v = round(cur + st, rnd) if isinstance(cur, float) else int(cur + st)
            if (lo is not None and v < lo) or (hi is not None and v > hi) or v == cur:
                continue
            out.append({("s_" if s_ else "") + name: v})
    around("TARGET_CPC_SHARE", A.TARGET_CPC_SHARE, (-0.05, 0.05), 0.5, 0.95)
    around("MIN_UP_CONV", A.MIN_UP_CONV, (-1, 1), 1, 6)
    around("HISTORY_WEIGHT", A.HISTORY_WEIGHT, (-0.2, 0.2), 0.0, 1.0)
    around("EFF_DOWN_MIN_CLICKS", A.EFF_DOWN_MIN_CLICKS, (-5, 5), 10, 40)
    if A.LONGTAIL_MIN_CLICKS:
        around("LONGTAIL_MIN_CLICKS", A.LONGTAIL_MIN_CLICKS, (-5, 5), 10, 29)
    around("up_ratio", base.up_ratio, (-0.1, 0.1), 1.05, 2.0, s_=True)
    around("down_ratio", base.down_ratio, (-0.1, 0.1), 0.4, 0.95, s_=True)
    around("prior_clicks", base.prior_clicks, (-15, 20), 10, 120, s_=True)
    around("min_clicks", base.min_clicks, (-5, 10), 15, 60, s_=True)
    return out


def judge(base: dict, cand: dict) -> tuple[list[str], list[str], list[str]]:
    lines, worse = G.compare(base, cand)
    better = [ln.split("|")[1].strip() + " " + ln.split("|")[2].strip() for ln in lines if "확실히 좋아짐" in ln]
    return lines, worse, better


def main() -> int:
    first2 = 1001                              # 다시 확인용 시드 (판단 품질 지킴이 · 1차와 겹치지 않게)
    base1 = G.run_all(SEEDS, None, 101)
    found, notes = [], []
    base2 = None
    for c in candidates()[PART::PARTS][: int(os.environ.get("SIM_SEARCH_LIMIT", "999"))]:
        name = json.dumps(c, ensure_ascii=False)
        _, worse, better = judge(base1, G.run_all(SEEDS, c, 101))
        if worse or not better:
            note(notes, f"- {name}: 1차 {'나빠짐 ' + str(len(worse)) + '곳' if worse else '차이 없음'}")
            continue
        base2 = base2 or G.run_all(SEEDS, None, first2)
        lines2, worse2, better2 = judge(base2, G.run_all(SEEDS, c, first2))
        if worse2 or not better2:
            note(notes, f"- {name}: 1차 좋아짐 {len(better)}곳, 다시 확인에서 {'나빠짐' if worse2 else '차이 없음'} → 우연으로 봄")
            continue
        found.append((name, better, better2, lines2))
        note(notes, f"- **{name}: 채택 후보** (1차 {', '.join(better)} / 다시 확인 {', '.join(better2)})")
    report = [f"## 매주 판단 기준 찾기 {PART + 1}/{PARTS} (가상 계정, 고객 계정은 그대로)", "", *notes, ""]
    for name, _, _, lines2 in found:
        report += [f"### {name} 다시 확인 결과", "", *lines2, ""]
    if not found:
        report.append("확실히 나은 후보 없음, 지금 기준 유지.")
    text = "\n".join(report)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text + "\n")
    to = os.environ.get("REPORT_TO", "").strip()
    if found and to and os.environ.get("SMTP_USER"):
        import html
        from mailer import Mailer, message
        m = Mailer(os.environ["SMTP_USER"], os.environ.get("SMTP_PASS", ""))
        try:
            m.send(message(to, f"[광고 AI] 더 나은 판단 기준 후보 {len(found)}개", f"<pre>{html.escape(text)}</pre>", text), [to])
        except Exception as e:  # noqa: BLE001, 받는 주소가 공개 로그에 남지 않게 종류만
            print(f"알림 메일 실패 {type(e).__name__}")
        finally:
            m.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
