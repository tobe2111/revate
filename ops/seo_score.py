#!/usr/bin/env python3
"""ur-team.com 검색 노출(SEO · AI 검색) 점수 확인. AI 없이 돌아감.

워크플로가 website 저장소(공개)를 받아 `node ur-team-site/build.mjs && node ur-team-site/tools/seo-audit.mjs` 를 돌린 뒤
이 스크립트가 만들어진 seo-report.json 을 읽어, 점수가 100 이 아니면 대표님(REPORT_TO)께 고칠 것 목록을 메일로 보냄.
100 이면 조용히 끝남. 사이트를 고치거나 올리지 않음(고치는 일은 AI 블로그 · SEO 루틴 몫).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import KST, log, mail  # noqa: E402

TOP = 15


def summarize(report: dict) -> dict:
    """돌려줌: {ok: bool, score, text}"""
    score = report.get("score")
    ok = score == 100
    lines = [f"검색 노출 점수 {score}/100 · 검색에 나오는 페이지 {report.get('pages')}개 · 문제 {len(report.get('all') or [])}건"]
    counts = report.get("counts") or {}
    if counts:
        lines.append("종류별: " + " · ".join(f"{k} {v}" for k, v in counts.items()))
    hubs = [h for h in report.get("hubs") or []
            if h.get("missing") or h.get("alsoMissing") or not (h.get("faq") and h.get("geo") and h.get("inLlms"))]
    if hubs:
        lines.append("\n대표 페이지에서 빠진 것:")
        for h in hubs[:10]:
            miss = []
            if h.get("missing"):
                miss.append("검색어 빠진 자리 " + "·".join(h["missing"]))
            if h.get("alsoMissing"):
                miss.append("비슷한 말 빠짐 " + "·".join(h["alsoMissing"]))
            for k, name in (("faq", "FAQ"), ("geo", "AI 검색 요약"), ("inLlms", "llms.txt")):
                if not h.get(k):
                    miss.append(f"{name} 없음")
            lines.append(f"- '{h.get('kw')}' {h.get('url')}: {', '.join(miss)}")
    todo = report.get("todo") or []
    if todo:
        lines.append(f"\n먼저 고칠 것 ({min(TOP, len(todo))}개):")
        for i in todo[:TOP]:
            lines.append(f"- [{i.get('sev')}] {i.get('kind')} · {i.get('url')} · {i.get('msg')}")
    return {"ok": ok, "score": score, "text": "\n".join(lines)}


def main() -> None:
    path = Path(os.environ.get("SEO_REPORT", "site/ur-team-site/tools/seo-report.json"))
    now = dt.datetime.now(KST)
    if not path.exists():
        mail(f"[검색 노출 점수] {now:%m/%d} 점검을 못 했어요",
             "홈페이지를 만들거나 점수를 매기는 단계에서 멈췄습니다. GitHub 'Ops checks (no AI)' 실행 기록을 확인해 주세요.")
        sys.exit(1)
    report = json.loads(path.read_text(encoding="utf-8"))
    res = summarize(report)
    log(f"검색 노출 점수 {res['score']}/100")   # 점수만 남김(사이트 자체가 공개라 괜찮은 수준)
    if res["ok"]:
        return
    mail(f"[검색 노출 점수] {now:%m/%d} {res['score']}/100",
         res["text"] + "\n\n다음 블로그 · 검색 노출 손질 때 위 목록부터 고치면 됩니다.\n"
                       "이 메일은 AI 없이 자동 점검 프로그램이 보낸 것입니다.")


if __name__ == "__main__":
    main()
