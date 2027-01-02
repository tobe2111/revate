"""리허설: 코드를 합치기 전에 실제 고객 설정 · 실제 네이버 자료로 한 번 돌려 봄 (읽기만).

- 홈페이지에서 고객 설정을 읽기만 함 (/ads/api/configs), 리포트를 올리거나 메일을 보내거나 광고를 바꾸지 않음
- 자동 운영 고객 전부 + 그 밖의 AI 관리 고객 몇 곳을 실제 자료로 분석 (AI 글쓰기 없음)
- 자동 운영 고객은 홈페이지에 '이 리포트가 오면 자동 운영이 무엇을 쉬겠나'를 물음 (/ads/api/gate-preview, 저장 · 실행 없음)
  → 엔진과 홈페이지 조건이 어긋난 줄이 나오거나(12-19 · 12-21 같은 멈춤) 분석이 오류로 끝나면 실패
- 공개 저장소의 실행 기록에는 고객 이름 · 번호 · 금액을 남기지 않음 (순번 · 판단 기준 · 개수만)
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import naver_api  # noqa: E402
from accounts import dashboard_accounts, load_accounts  # noqa: E402
from analyze import Settings, exposure_profile, spend_profile, public_text  # noqa: E402
from demand import check_line, demand_for  # noqa: E402
from collect import add_baseline, build_report, code_faults, start_bids, weekly_past  # noqa: E402
from naver_api import NaverAds  # noqa: E402
from run import KST, Dashboard, _public_reason, is_managed, pulse_line  # noqa: E402
from vault import public_trace  # noqa: E402

EXTRA = int(os.environ.get("REHEARSAL_EXTRA", "2"))        # 자동 운영 고객 말고 더 돌려 볼 AI 관리 고객 수
CLIENT_S = 10 * 60
naver_api.STAT_WAIT_BUDGET = float(os.environ.get("REHEARSAL_REPORT_WAIT", "120"))   # 보고서는 짧게만 기다림 (판정엔 통계가 중요)


def pick(clients: list[dict], configs: dict) -> list[dict]:
    managed = [c for c in clients if is_managed(configs.get(c["id"], {}))]
    auto = [c for c in managed if configs.get(c["id"], {}).get("autopilot")]
    rest = [c for c in managed if c not in auto][:EXTRA]
    return auto + rest


def reg_read(profile) -> str:
    """문구 등록일을 읽었는지 (모두 · 일부 · 없음, 문구가 없거나 모르면 빈 글자). 없으면 문구 승패가 함께 나간 기간을 못 맞춤."""
    m = re.match(r"광고 (\d+)개 · 등록일 읽음 (\d+)개", str(profile or ""))
    n, got = (int(m[1]), int(m[2])) if m else (0, 0)
    return "" if not n else "모두" if got == n else "일부" if got else "없음"


def told(x: dict, *keys: str) -> str:
    """홈페이지가 돌려준 이유 글: 문구 · 키워드 · 숫자를 가리고 이어 붙임 (공개 기록)."""
    got = [y for k in keys for y in (x.get(k) if isinstance(x.get(k), list) else [x.get(k)]) if y]
    return " / ".join(_public_reason(str(y)) for y in got)


def main() -> int:
    url, token = os.environ.get("DASHBOARD_URL", "").strip(), os.environ.get("DASHBOARD_TOKEN", "").strip()
    if not (url and token):
        print("리허설 건너뜀: 홈페이지 연동 설정이 없음 (포크에서 온 PR 은 비밀 값을 못 씀)")
        return 0
    dash = Dashboard(url, token)
    res0 = dash.call("GET", "/ads/api/configs") or {}
    configs = res0.get("clients", {})
    lr = res0.get("learning") or {}
    print(f"업체 간 학습: 기록 {lr.get('recorded', '?')}개 · 채점 {lr.get('basis')} · 반영 "
          f"{ {k: v for k, v in lr.items() if k not in ('basis', 'recorded') and v} or '아직 없음' }")
    print(pulse_line(res0.get("pulse")))
    web, note = dashboard_accounts()
    accounts = load_accounts(make=NaverAds, extra=web)
    clients = [{k: c[k] for k in ("id", "name", "loginId")} for c in accounts.clients]
    targets = pick(clients, configs)
    today = dt.datetime.now(KST).date()
    print(check_line(today))          # 검색 수요 예측의 열쇠가 통하는지
    print(f"리허설: AI 관리 {sum(1 for c in clients if is_managed(configs.get(c['id'], {})))}곳 중 {len(targets)}곳 "
          f"(자동 운영 {sum(1 for c in targets if configs.get(c['id'], {}).get('autopilot'))}곳)")
    problems: list[str] = []
    for n, client in enumerate(targets, 1):
        conf = configs.get(client["id"], {})
        tag = f"{n}번째{' (자동 운영)' if conf.get('autopilot') else ''}"
        t0 = time.time()
        try:
            api = accounts.api_for(client["id"])
            api.deadline = time.time() + CLIENT_S
            rep = build_report(api, client, Settings.from_dict(conf), today, use_ai=False, creative_ai=False)
            if conf.get("startedAt"):              # 아침 실행이 이어서 하는 계산도 함께 (12-27: 여기서만 나는 오류를 못 봤음)
                add_baseline(api, rep, conf["startedAt"], Settings.from_dict(conf))
        except Exception as e:  # noqa: BLE001
            problems.append(f"{tag}: 분석 오류 {type(e).__name__}")
            print(f"{tag}: 분석 오류 {type(e).__name__}")
            continue
        problems.extend(f"{tag}: 코드 오류, {public_text(x)}" for x in code_faults(rep))
        items = rep.get("items") or []
        verdicts: dict[str, int] = {}
        for it in items:
            verdicts[it.get("verdict", "?")] = verdicts.get(it.get("verdict", "?"), 0) + 1
        line = (f"{tag}: 판단 기준 {rep.get('mode')} · 항목 {len(items)}개 · "
                + " · ".join(f"{k} {v}" for k, v in sorted(verdicts.items(), key=lambda kv: -kv[1]))
                + f" · {int(time.time() - t0)}초")
        line += f" · 클릭률 급락 신호 {sum(1 for a in rep.get('alerts') or [] if a.get('type') == 'ctrDrop')}개"
        line += f" · 노출 시간표 캠페인 {len((rep.get('runTimes') or {}).get('rows') or [])}개"
        hr = rep.get("hourlyRaw") or {}
        if hr:
            line += f" · 1시간 감시용 평소 값: 광고 나간 날 {hr.get('runDays')}/{hr.get('days')} · 늘 쉬는 요일 {len(hr.get('offWeekdays') or [])}개"
        if conf.get("autopilot"):
            line += f" · 성적표용 지난 {len(weekly_past(api, client['id'], conf.get('autopilotOnAt'), today))}주 읽음"
            g = dash.call("POST", "/ads/api/gate-preview", {"customerId": client["id"],
                                                             "adIds": [a.get("adId") for a in (rep.get("adCopy") or [])[:3]],
                                                             "report": {"mode": rep.get("mode"), "settings": rep.get("settings") or {}}}) or {}
            blocked = [t for t, why in (g.get("tasks") or {}).items() if why]
            # 성과가 드러나는 숫자(클릭률 · 광고비 몫 · 순위)는 공개 기록에 찍지 않음, 만들어졌는지만
            made = {"클릭 분포": rep.get("heldProfile"), "노출 분포": exposure_profile(items), "광고비 나눔": spend_profile(rep), "문구 분포": rep.get("adProfile")}
            line += " · 성과 메모 " + ", ".join(f"{k} {'있음' if v else '없음'}" for k, v in made.items())
            reg = reg_read(rep.get("adProfile"))
            line += f" · 문구 등록일 {reg or '볼 문구 없음'}"
            if reg == "없음":
                problems.append(f"{tag}: 네이버가 문구 등록일을 주지 않아 새 문구와 기존 문구를 같은 기간으로 비교하지 못함")
            line += f" | 새 문구 대상 {len(rep.get('adCopy') or [])}개 · 소재 종류 {rep.get('adKinds')}"
            line += f" | 확장소재: {rep.get('extProfile') or '모름'}"
            if rep.get("adShape"):
                print(f"{tag}: 못 읽는 소재 모양 {rep['adShape']}")
            line += f" · 자동 운영이 쉴 일 {', '.join(blocked) if blocked else '없음'}"
            c = g.get("copy") or {}
            if c:
                line += (f" | 새 문구 예행연습(보내지 않음): {c.get('ok')}/{c.get('checked')}개 만들 수 있음 · {told(c, 'shape')}"
                         f" {told(c, 'why', 'error')}").rstrip()
            p = g.get("promo") or {}
            if p:
                line += (f" | 홍보문구 예행연습(보내지 않음): {p.get('ok')}/{p.get('checked')}개 만들 수 있음 · {told(p, 'shape')}"
                         f" {told(p, 'why', 'error')}").rstrip()
            if g.get("added"):
                line += " | 자동 등록한 것의 네이버 상태: " + " · ".join(f"{k} " + ", ".join(f"{s} {n}개" for s, n in v.items()) for k, v in g["added"].items())
            pk = rep.get("positiveKeywords") or []
            line += f" | 새 키워드 후보 중 시작 입찰가 받음 {sum(1 for k in pk if k.get('bid'))}/{len(pk)}개"
            try:            # 리허설은 AI 를 안 써 후보가 거의 없음: 흔한 낱말로 네이버가 예상 입찰가를 주는지만 (개수만)
                probe = [{"term": t, "adgroupId": "grp-probe"} for t in ("우산", "텀블러", "캠핑의자")]
                line += f" · 흔한 낱말로 확인 {start_bids(api, client['id'], probe)}/{len(probe)}개"
            except Exception as e:  # noqa: BLE001
                problems.append(f"{tag}: 새 키워드 시작 입찰가를 못 받음 ({type(e).__name__})")
            x = g.get("expand") or {}
            if x:
                line += (f" | 오늘 아침 리포트로 새 키워드 등록을 돌리면: 후보 {x.get('candidates')}개 중 {x.get('fits')}개 등록"
                         f" (빈자리 {x.get('room')} · 시험 중 {x.get('live')}{' · 켠 직후' if x.get('warm') else ''})"
                         f" {told(x, 'stop', 'why', 'error')}").rstrip()
            if g.get("contractBreak"):
                problems.append(f"{tag}: 엔진과 홈페이지 조건이 어긋나 자동 운영이 멈춤 (판단 기준 {rep.get('mode')})")
        try:
            dm = demand_for(rep, today)
            if dm:
                line += (f" · 검색 수요: 키워드 {sum(1 for r in dm['keywords'] if 'held' not in r)}/{len(dm['keywords'])}개 믿을 만함, "
                         f"계정 전체 값 {'있음' if dm['next4'] is not None else '없음'}")
        except (OSError, ValueError) as e:      # 네이버 쪽 장애로 PR 이 막히지 않게, 코드 오류는 그대로 드러냄
            line += f" · 검색 수요 못 받음 ({type(e).__name__})"
        kws = [i for i in rep.get("items") or [] if i.get("level") == "keyword"]
        line += f" · 품질 점수 {sum(1 for i in kws if i.get('qi'))}/{len(kws)}개 읽음, 낮음 {len(rep.get('lowQuality') or [])}"
        print(public_text(line))
    summary = "\n".join(["## 리허설 (실제 계정 · 읽기만)", "", *(f"- ⚠ {p}" for p in problems)] or [])
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(summary + ("\n문제 없음\n" if not problems else "\n"))
    if problems:
        print(public_text("문제: " + " / ".join(problems)))
        return 1
    print("문제 없음")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        if not os.environ.get("GITHUB_ACTIONS"):
            raise
        sys.exit(public_trace(e))      # 공개 기록에는 오류 종류와 위치만
