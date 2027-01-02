"""Claude 로 보고서 코멘트 쓰기. 분석·추천만 하고, 광고 계정은 바꾸지 않습니다.

AI 연결은 두 가지 중 하나로 합니다 (둘 다 있으면 키가 우선).
- ID 페더레이션: GitHub Actions 가 매번 받는 몇 분짜리 출입증을 Anthropic 에 보여 줍니다. 샐 키가 없습니다.
  ANTHROPIC_FEDERATION_RULE_ID · ANTHROPIC_ORGANIZATION_ID (+ 필요하면 ANTHROPIC_WORKSPACE_ID)
- ANTHROPIC_API_KEY
연결이 없거나 호출이 실패하면 None 을 돌려주고, 그때는 규칙 기반 요약만 보냅니다.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.request

from analyze import eff_tracked, eff_why
from numcheck import unknown_numbers

MODEL = os.environ.get("AI_MODEL", "").strip() or "claude-sonnet-5-5"


# ───────── AI 연결 ─────────
FED_VARS = ("ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID")
OIDC_AUDIENCE = "https://api.anthropic.com"
_fed_client = None


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _why(e: Exception) -> str:
    """실패 이유, 이름만. AI 연결(페더레이션) 실패는 짧은 설명도 (콘솔 인증 기록에서 찾을 수 있게, 비밀값은 없음)."""
    name = type(e).__name__
    if "WorkloadIdentity" in name or "IdentityToken" in name:
        return f"{name}, {' '.join(str(e).split())[:140]}"
    return name


def plain_text(text: str) -> str:
    """AI 가 붙이는 마크다운 기호(**굵게**, __, `코드`, # 제목)를 지움, 메일 · 알림톡 · 대시보드에 기호가 그대로 보이지 않게.
    줄머리의 '- ' 목록 표시는 그대로 둠."""
    import re
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.S)
    t = re.sub(r"__(.+?)__", r"\1", t, flags=re.S)
    t = re.sub(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])", r"\1", t)   # *기울임*
    t = re.sub(r"`([^`\n]+)`", r"\1", t)
    t = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", t)                           # # 제목
    t = re.sub(r"(?m)^(\s*)[*+•]\s+", r"\1- ", t)                           # * 목록 → - 목록
    t = t.replace("**", "").replace("__", "")
    # 긴 줄표는 쓰지 않음 (사장님 요청): AI 가 넣어도 쉼표로
    t = re.sub(r"\s*[—―]\s*", ", ", t)
    return t


def federation_ready() -> bool:
    """ID 페더레이션에 필요한 번호가 다 있고, 출입증을 받을 곳(GitHub Actions 또는 토큰 파일)이 있는지."""
    return all(_env(v) for v in FED_VARS) and bool(
        _env("ACTIONS_ID_TOKEN_REQUEST_URL") or _env("ANTHROPIC_IDENTITY_TOKEN_FILE") or _env("ANTHROPIC_IDENTITY_TOKEN"))


def ai_ready() -> bool:
    return bool(_env("ANTHROPIC_API_KEY")) or federation_ready()


def github_identity_token() -> str:
    """GitHub Actions 출입증(JWT)을 새로 받습니다. 한 장은 한 번만 쓸 수 있고 약 5분 뒤 만료되므로 매번 새로 받습니다."""
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    url += ("&" if "?" in url else "?") + "audience=" + urllib.request.quote(OIDC_AUDIENCE, safe="")
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)["value"]


def client():
    """AI 클라이언트. 키가 있으면 키로, GitHub Actions 안이면 출입증으로 (작업이 몇 시간 걸려도 SDK 가 알아서 새로 교환)."""
    global _fed_client
    import anthropic
    if _env("ANTHROPIC_API_KEY") or not federation_ready() or not _env("ACTIONS_ID_TOKEN_REQUEST_URL"):
        return anthropic.Anthropic()       # 키, 또는 토큰 파일을 쓰는 페더레이션은 SDK 가 스스로 알아봄
    if _fed_client is None:
        creds = anthropic.WorkloadIdentityCredentials(
            identity_token_provider=github_identity_token,
            federation_rule_id=_env("ANTHROPIC_FEDERATION_RULE_ID"),
            organization_id=_env("ANTHROPIC_ORGANIZATION_ID"),
            workspace_id=_env("ANTHROPIC_WORKSPACE_ID") or None,
            service_account_id=_env("ANTHROPIC_SERVICE_ACCOUNT_ID") or None)
        _fed_client = anthropic.Anthropic(credentials=creds)
    return _fed_client

SYSTEM = """당신은 한국 온라인 광고 대행사의 시니어 퍼포먼스 마케터입니다.
광고주(쇼핑몰·소상공인 사장님)에게 보내는 '오늘의 광고 코멘트'를 씁니다. 목적은 감상이 아니라 '광고 세팅을 무엇을 어떻게 바꿀지'입니다.

형식 (이 순서 그대로)
1) 첫 줄: '좋음:' · '주의:' · '위험:' 중 하나로 시작해 지금 상태 한 줄 + 이 판단을 얼마나 믿을 수 있는지 ('데이터충분도'의 기간 · 클릭 수 · 판단된 키워드 수로).
   위험 = 광고가 곧 멈춤(비즈머니) · 전환 추적 고장 · 큰 손해, 주의 = 손해 항목이 있거나 데이터가 적음, 좋음 = 그 밖.
2) '바꿀 세팅' 3~5줄. 줄마다 '- [어디] 무엇을 → 어떻게 (근거)' 한 줄, 70자 안팎으로 짧게. 화살표(→)는 줄마다 한 번만.
   - 어디: 실제 캠페인 · 광고그룹 · 키워드 · 검색어 이름을 그대로 (데이터에 있는 이름만).
   - 어떻게: 구체적인 값 (입찰가 몇 원으로, 하루 예산 얼마로, 몇 시~몇 시 낮추기, 어떤 키워드 추가 · 제외).
   - 근거: 데이터에 있는 숫자 하나 이상 (광고비 · 클릭 · 클릭률 · 클릭당 비용 · 순위 · 월간 검색수).
   - '실행계획'이 있으면 그 순서(기대 효과 큰 순)를 따르고, 줄 끝에 그 항목의 효과 문구(예: 한 달 약 OO원 절약 (어림))를 그대로 붙입니다.
     확실도가 '낮음'인 항목은 '데이터가 아직 적어 시험 삼아'라고 덧붙입니다.
   - 실행계획이 없을 때 다룰 것 우선순위: 이상신호 > 세팅점검표의 할 일 > 손해 · 비싼 키워드 입찰가 > 제외 키워드 후보 > 새 키워드 후보 > 시간대 · 기기 > 광고 문구 · 확장소재.
   - 새 키워드 후보 · 제외 키워드 후보가 있으면 각각 실제 단어를 2~4개씩 적습니다.
3) 마지막 줄: '이번 주 가장 중요한 한 가지: …'

원칙
- 쉬운 한국어. 전문용어(ROAS, CPC 등)는 쓰면 괄호로 한 번 풀어 씁니다.
- 숫자는 주어진 데이터에 있는 것만 씁니다. 지어내지 않습니다. 계산해서 새 숫자를 만들지 않습니다.
  큰 금액은 읽기 쉽게 만 원 단위로 반올림해 써도 됩니다 (예: 5,945,352원 → 약 595만 원).
- '모니터링하세요', '지켜보세요', '최적화를 검토해보세요'처럼 무엇을 바꿀지 없는 문장은 쓰지 않습니다.
- 메일로 그대로 나갑니다. **굵게** 같은 마크다운 기호(**, #, `)를 쓰지 않습니다. 목록은 줄 앞에 '- '만 씁니다.
- 광고를 직접 바꾸지 않습니다. 제안만 합니다.
- 데이터가 적어 어떤 판단을 못 하면, 못 하는 그 항목만 '클릭이 N번뿐이라 아직 판단 보류'처럼 짧게 말하고 나머지 세팅 제안은 그대로 씁니다.
- '판단방식'이 실제 이익 기준이면 이익(남은 돈) 기준으로 말합니다. 네이버 전환매출에는 광고가 아니어도 생겼을 매출이 섞일 수 있습니다.
- '판단방식'이 전환 추적 없음이면 이익 · 손해를 말하지 말고 클릭률 · 클릭당 비용 · 순위로 판단합니다. 전환추적점검 status 가 platform(광고가 네이버 플레이스 · 블로그로 바로 감)이면 추적 코드를 설치하라고 말하지 않습니다. 그 밖의 전환 추적 설정은 '바꿀 세팅'의 한 줄로만 권합니다.
- '판단방식'이 '전환은 잡히지만'으로 시작하면 전환 추적이 없다거나 설치하라고 말하지 않습니다. 이익 · 손해 금액 대신 클릭 효율과 실제 전환 · 매출로 말하고, 마진율을 몰라서라면 마진율 입력을 한 줄로 권합니다.
- '판단방식'에 '마진율을 아직 받지 않아'가 있으면 이익 · 손해 금액(남은 돈, 손해 중인 광고비)을 말하지 않습니다. 광고비 대비 구매 매출 배수와 키워드끼리의 비교로 말하고, 끄기 대신 입찰가를 조금 낮추기를 권하고, 마진율 입력을 한 줄로 권합니다.
- '판단방식'이 이전 성과 기준이면 이익 · 손해 금액을 말하지 않습니다. 기준선(시작 전 ROAS)보다 지금이 나아졌는지, 키워드마다 기준선보다 효율이 좋은지 나쁜지로 말하고, 마진율을 알려 주면 실제 이익까지 본다는 말을 한 줄 덧붙입니다.
- '판단방식'이 홈페이지 문의 추적 기준이면 매출 · 이익 · ROAS 를 말하지 말고, 키워드별 문의 수와 문의당 비용으로 씁니다."""


def no_margin(report: dict) -> bool:
    """이익 기준 계정인데 마진율을 고객에게 아직 받지 않음, 임시 마진으로 낸 이익 · 손해를 앞에 내세우지 않음."""
    return report.get("mode") == "profit" and (report.get("settings") or {}).get("marginConfirmed") is False


def _payload(report: dict) -> dict:
    """AI 에 보낼 핵심만 추립니다 (토큰 절약)."""
    keys = (("name", "level", "campaign", "cost", "clk", "leads", "cpl", "verdict", "note", "rank") if report.get("mode") == "leads"
            else ("name", "level", "campaign", "cost", "clk", "sales", "profit", "realRoas", "leads", "cpl", "verdict", "note", "rank"))
    pick = lambda it: {k: it[k] for k in keys if k in it}
    items = report.get("items", [])
    by = lambda v, n: [pick(it) for it in items if it["verdict"] == v][:n]
    return {
        "판단방식": (f"전환은 잡히지만 {eff_why(report)} 이익 계산 불가, 클릭 효율로 판단 (팔린 값을 하는 키워드는 지킴)" if eff_tracked(report)
                    else "전환 추적 없음, 이익 계산 불가, 클릭 효율로만 판단" if report.get("mode") == "efficiency"
                    else "홈페이지 문의 추적 기준, 키워드별 문의 수 · 문의당 비용으로 판단 (문의 1건 가치를 몰라 이익 금액은 계산하지 않음)"
                    if report.get("mode") == "leads"
                    else f"이전 성과 기준, 마진율을 몰라 서비스 시작 전 실제 ROAS {(report.get('settings') or {}).get('baselineRoas', 0):,.0f}%를 기준선으로 삼음"
                    if no_margin(report) and (report.get("settings") or {}).get("baselineRoas")
                    else "실제 이익 기준, 단 마진율을 고객에게 아직 받지 않아 임시값으로 계산함" if no_margin(report) else "실제 이익 기준"),
        **({"문의추적": {k: report["leads"][k] for k in ("matched", "cpl", "byType", "total") if k in report["leads"]}} if report.get("leads") else {}),
        "이상신호": report.get("alerts", []),
        "기간": report["period"],
        "설정": report["settings"],
        "손익분기ROAS": report["breakEvenRoas"],
        "합계": report["totals"],
        "어제": report["yesterday"],
        "판정별": report["byVerdict"],
        "손해중인광고비": report["lossCost"],
        "절약가능액": report["saving"],
        "캠페인": [pick(c) for c in report.get("campaigns", [])[:10]],
        "중단검토_상위": by("중단 검토", 8),
        "감액_상위": by("감액", 8),
        "증액_상위": by("증액", 8),
        "일별": report.get("daily", []),
        "추천신규키워드": report.get("suggestions", []),
        "더아낄곳": report.get("insights", []),
        "전환추적점검": {k: (report.get("tracking") or {}).get(k) for k in ("status", "summary")},
        "서비스전_하루평균": (report.get("baseline") or {}).get("perDay"),
        "최근_하루평균": report.get("recentPerDay"),
        "다른매체": {k: {"합계": v["totals"], "캠페인": v["campaigns"][:5]} for k, v in (report.get("channels") or {}).items()},
        "스마트스토어실제매출": (report.get("store") or {}).get("totals"),
        **_settings_payload(report),
    }


def _settings_payload(report: dict) -> dict:
    """세팅을 '무엇을 어떻게' 바꿀지 말하려면 필요한 재료, 데이터 충분도 · 점검표 할 일 · 비용 큰 키워드 · 키워드 후보 · 시간대 · 기기."""
    items = report.get("items", [])
    kws = [it for it in items if it.get("level") == "keyword"]
    judged = [it for it in kws if it.get("verdict") != "판단 보류"]
    tot = report.get("totals") or {}
    plan = [{k: p.get(k) for k in ("title", "why", "effect", "confidence", "how")} for p in (report.get("plan") or [])[:8]]
    out: dict = {**({"실행계획": plan} if plan else {}), "데이터충분도": {"기간일수": (report.get("period") or {}).get("days"), "총클릭": tot.get("clk"),
                                "판단된키워드수": len(judged), "판단보류키워드수": len(kws) - len(judged)}}
    todo = [{k: r.get(k) for k in ("area", "title", "action")} for r in (report.get("setupPlan") or {}).get("items", [])
            if r.get("status") != "ok"]
    if todo:
        out["세팅점검표_할일"] = todo[:10]
    top = []
    for it in sorted(kws, key=lambda i: -(i.get("cost") or 0))[:15]:
        clk, imp, cost = it.get("clk") or 0, it.get("imp") or 0, it.get("cost") or 0
        row = {"키워드": it.get("name"), "광고그룹": it.get("adgroup"), "광고비": cost, "클릭": clk,
               "클릭률%": round(clk / imp * 100, 1) if imp else 0, "클릭당비용": round(cost / clk) if clk else 0,
               "평균순위": it.get("rank"), "현재입찰가": it.get("bid"), "판정": it.get("verdict"), "메모": it.get("note")}
        if it.get("suggestedBid") and it.get("suggestedBid") != it.get("bid"):
            row["제안입찰가"] = it["suggestedBid"]
        for k in ("leads", "cpl", "profit"):
            if k in it and (report.get("mode") == "profit" or (report.get("mode") == "leads" and k != "profit")):
                row[k] = it[k]                 # 문의 기준 계정의 '이익'은 비교용 가상 숫자라 AI 에 넘기지 않음
        top.append(row)
    if top:
        out["광고비큰키워드"] = top
    pos = report.get("positiveKeywords") or []
    if pos:
        out["새키워드후보"] = [{k: p.get(k) for k in ("term", "adgroup", "clk", "monthly", "source") if p.get(k) is not None}
                          for p in pos[:12]]
    neg = report.get("negativeKeywords") or []
    if neg:
        out["제외키워드후보"] = [{k: n.get(k) for k in ("term", "adgroup", "cost", "clk", "reason")} for n in neg[:10]]
    bd = report.get("breakdown") or {}
    for k, name in (("hour", "시간대별"), ("device", "기기별"), ("weekday", "요일별")):
        rows = bd.get(k) or []
        if rows:
            keys = ("key", "cost", "clk") + (("conv", "profit") if report.get("mode") == "profit" else ())
            out[name] = [{kk: r.get(kk) for kk in keys} for r in rows]
    for src, name, keys in (("lowQuality", "품질점수낮음", ("name", "adgroup", "qi", "cost", "fix")),
                            ("budgetLimited", "예산부족", ("title", "detail")),
                            ("budgetShift", "예산옮기기", ("title", "detail")),
                            ("adTests", "덜눌리는문구", ("adgroup", "winner", "loser", "winnerCtr", "loserCtr"))):
        rows = report.get(src) or []
        if rows:
            out[name] = [{k: r.get(k) for k in keys if r.get(k) is not None} for r in rows[:5]]
    return out


def _fallback_args() -> dict:
    """안전 검토로 거절되면 다른 모델로 자동 재시도 (지원 모델만)."""
    if MODEL in {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"}:
        return {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    return {}


def write_comment(report: dict) -> str | None:
    """코멘트를 쓰고, 데이터에 없는 금액·비율이 있으면 한 번 고쳐 쓰게 합니다.
    그래도 틀리면 None (→ 규칙 기반 요약을 대신 보냄)."""
    if not ai_ready():
        return None
    try:
        import anthropic  # noqa: F401  (설치 안 돼 있으면 AI 없이)
    except ImportError:
        return None
    payload = _payload(report)
    messages = [{
        "role": "user",
        "content": "아래는 한 광고주의 네이버 검색광고 최근 성과 분석 데이터입니다. "
                   "사장님께 보낼 코멘트를 써주세요.\n\n" + json.dumps(payload, ensure_ascii=False),
    }]
    try:
        cli = client()
        last_text, last_bad = "", []
        for attempt in range(2):
            resp = cli.beta.messages.create(
                model=MODEL,
                max_tokens=4000,
                output_config={"effort": "medium"},
                system=SYSTEM,
                **_fallback_args(),
                messages=messages,
            )
            if resp.stop_reason == "refusal":
                return None
            text = "".join(b.text for b in resp.content if b.type == "text").strip()
            if not text:
                return None
            bad = unknown_numbers(text, payload)
            if not bad:
                return plain_text(text)
            print(f"  AI 코멘트 숫자 확인 실패 {len(bad)}건 (시도 {attempt + 1})", flush=True)
            last_text, last_bad = text, bad
            messages += [
                {"role": "assistant", "content": resp.content},
                {"role": "user", "content": "다음 숫자는 주어진 데이터에서 찾을 수 없습니다: " + ", ".join(bad[:10])
                 + ". 데이터에 있는 숫자만 그대로 쓰도록 코멘트 전체를 다시 써주세요. 확실하지 않은 숫자는 빼세요."},
            ]
        # 두 번 다 확인 안 되는 숫자가 남으면: 그 숫자가 든 줄만 빼고, 대부분이 남으면 그대로 씀 (코멘트 전체를 버리지 않게)
        if last_text:
            lines = [l for l in last_text.splitlines() if l.strip()]
            keep = [l for l in lines if not any(b in l for b in last_bad)]
            if lines and len(keep) >= max(2, round(len(lines) * 0.6)):
                print(f"  AI 코멘트: 확인 안 된 숫자가 든 {len(lines) - len(keep)}줄을 빼고 씀", flush=True)
                return plain_text("\n".join(keep))
        return None
    except Exception as e:  # noqa: BLE001, AI 가 실패해도 리포트·메일은 나가야 함 (SDK 버전 차이 등)
        print(f"  AI 코멘트 실패: {_why(e)}", flush=True)
        return None


# ───────── 광고에 그대로 나가는 문구 검사 ─────────
# AI 가 쓴 문구는 사람 확인 없이 등록될 수 있음(확장 운영). "지어내지 마라"는 부탁일 뿐이라, 업체가 쓴 문구에 없는 약속 · 숫자가 있으면 버림.
# 한 묶음 = 같은 뜻의 약속. 문구에 있는데 업체가 쓴 글에는 그 묶음이 하나도 없으면 지어낸 것
CLAIMS = [re.compile(p, re.I) for p in (
    r"할인|세일(?!즈)|특가|반값", r"최저가|최저\s*가격|가장\s*(싼|저렴)", r"쿠폰", r"적립|포인트", r"증정|사은품", r"이벤트|프로모션",
    r"무료\s*배송|배송비\s*(무료|0)|무배", r"무료\s*(상담|견적)", r"무료\s*체험", r"무료\s*설치",
    r"무료(?!\s*(배송|상담|견적|체험|설치))|공짜",
    r"당일|오늘\s*(출발|발송|도착)|새벽\s*배송|내일\s*도착|빠른\s*배송|익일", r"최고|최상|최대|최초|유일|완벽|1\s*위|NO\.?\s*1|넘버원",
    r"한정|마감|품절|매진", r"정품", r"공식", r"인증|특허", r"보증|보장|환불|무상|\bA/?S\b", r"직영|공장\s*직", r"국내산|국산|국내\s*제작",
    r"수제|핸드메이드", r"친환경|무독성|천연|유기농|무해", r"항균|살균|효능|효과|치료|개선|완화")]
_NUM = re.compile(r"\d[\d,.]*\s*[%a-zA-Z가-힣]?")


def made_up(text: str, facts: list[str], names: list[str] | None = None) -> list[str]:
    """text 에서 업체가 쓴 글(facts)로 뒷받침되지 않는 약속 · 숫자. names(키워드)는 숫자(예: 2인용)만 인정:
    '무료배송 침대'를 찾는 사람이 있다고 우리가 무료배송인 것은 아님."""
    src = " \n ".join(str(f or "") for f in facts)
    out = [m.group(0) for c in CLAIMS if (m := c.search(text)) and not c.search(src)]

    def nums(t):
        return {re.sub(r"[\s,]", "", n).rstrip(".") for n in _NUM.findall(t)}
    return out + sorted(nums(text) - nums(src + " \n " + " \n ".join(names or [])))


def _say_dropped(what: str, n: int) -> None:
    if n:       # 공개 기록이라 문구 내용은 적지 않음
        print(f"  {what}: 업체 문구에 없는 약속 · 숫자가 있어 {n}개 버림", flush=True)


def same_text(t: str) -> str:
    """띄어쓰기 · 문장부호만 다른 제목은 같은 제목으로 봄."""
    return re.sub(r"[\W_]+", "", str(t or "")).lower() or str(t or "").strip()


AD_COPY_SYSTEM = """당신은 네이버 파워링크 광고 문구를 쓰는 카피라이터입니다.
클릭률이 낮은 광고 문구마다 더 잘 눌릴 대안을 2개씩 씁니다.
규칙
- 제목은 공백 포함 15자 이하, 설명은 공백 포함 20자 이상 45자 이하.
- 원래 문구에 있는 사실(상품·혜택·지역·가격)만 씁니다. 없는 할인·무료배송·1위 같은 주장을 지어내지 않습니다.
- 과장·최상급 표현(최고, 1위, 100%)과 특수문자 남용을 피합니다 (네이버 광고 검수 기준).
- 검색한 사람이 바로 이해하는 구체적인 표현을 씁니다.
- '주요 키워드'가 있으면 제목에 그중 하나를 자연스럽게 넣습니다 (검색어와 맞으면 굵게 보이고 네이버 품질 점수에도 도움이 됩니다).
- '이 계정에서 잘 눌린 문구'가 있으면 그 말투 · 구성 · 강조점을 참고합니다 (내용을 베끼지 말고, 이 광고의 사실로 씁니다).
- '전에 졌거나 끈 제목'이 있으면 그 제목을 다시 쓰지 않고, 말만 바꾼 비슷한 제목도 피해 다른 각도로 씁니다 (이미 실제 손님에게 덜 눌린 문구입니다).
- 두 대안은 서로 다른 각도로 씁니다 (예: 하나는 혜택, 하나는 구체적 상황·용도). 그래야 겨뤄 볼 의미가 있습니다."""

AD_COPY_SCHEMA = {
    "type": "object",
    "properties": {
        "ads": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "adId": {"type": "string"},
                "suggestions": {"type": "array", "items": {
                    "type": "object",
                    "properties": {"headline": {"type": "string"}, "description": {"type": "string"}},
                    "required": ["headline", "description"], "additionalProperties": False}},
            },
            "required": ["adId", "suggestions"], "additionalProperties": False}},
    },
    "required": ["ads"], "additionalProperties": False,
}
HEADLINE_MAX, DESC_MAX = 15, 45


def suggest_ad_copy(candidates: list[dict], winners: list[dict] | None = None) -> dict[str, list[dict]]:
    """{adId: [{headline, description}, ...]}, 글자 수를 넘는 제안은 버립니다. 실패하면 {}."""
    if not candidates or not ai_ready():
        return {}
    try:
        import anthropic  # noqa: F401  (설치 안 돼 있으면 AI 없이)
    except ImportError:
        return {}
    brief = [{"adId": c["adId"], "캠페인": c["campaign"], "광고그룹": c["adgroup"],
              "제목": c["headline"], "설명": c["description"],
              "클릭률": f"{c['ctr'] * 100:.2f}%", "그룹 평균 클릭률": f"{c['groupCtr'] * 100:.2f}%",
              **({"주요 키워드": c["keywords"]} if c.get("keywords") else {}),
              **({"이미 있는 제목 (겹치지 않게)": used} if len(used := (c.get("used") or c.get("headlines") or [])[:20]) > 1 else {}),
              **({"이미 있는 설명": c["descriptions"][:4]} if c.get("descriptions") else {}),
              **({"전에 졌거나 끈 제목": c["tried"][:20]} if c.get("tried") else {})}
             for c in candidates]
    examples = [{"제목": w["headline"], "설명": w["description"], "클릭률": f"{w['ctr'] * 100:.2f}%"} for w in (winners or [])[:5]]
    try:
        resp = client().beta.messages.create(
            model=MODEL, max_tokens=4000, system=AD_COPY_SYSTEM,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": AD_COPY_SCHEMA}},
            **_fallback_args(),
            messages=[{"role": "user", "content": "아래 광고 문구들의 대안을 써주세요.\n"
                       + json.dumps(brief, ensure_ascii=False)
                       + ("\n\n이 계정에서 잘 눌린 문구 (참고용):\n" + json.dumps(examples, ensure_ascii=False) if examples else "")}],
        )
        if resp.stop_reason in ("refusal", "max_tokens"):
            return {}
        data = json.loads(next(b.text for b in resp.content if b.type == "text"))
    except Exception as e:  # noqa: BLE001
        print(f"  광고 문구 제안 실패: {_why(e)}", flush=True)
        return {}
    valid_ids = {c["adId"]: c for c in candidates}
    dropped = again = 0
    out: dict[str, list[dict]] = {}
    for ad in data.get("ads", []):
        if ad.get("adId") not in valid_ids:
            continue
        ok = [{"headline": x["headline"].strip(), "description": x["description"].strip()}
              for x in ad.get("suggestions", [])
              if 0 < len(x["headline"].strip()) <= HEADLINE_MAX and 0 < len(x["description"].strip()) <= DESC_MAX]
        c = valid_ids[ad["adId"]]
        facts = [c["headline"], c["description"], *c.get("headlines", []), *c.get("descriptions", [])]
        true = [x for x in ok if not made_up(x["headline"] + " " + x["description"], facts, c.get("keywords"))]
        dropped += len(ok) - len(true)
        # 이미 있는 제목 · 전에 진 제목을 그대로 쓴 제안은 버림: 네이버에 넣을 것이 없거나, 진 문구로 4주를 다시 겨루게 됨 (12-30)
        seen, new = {same_text(h) for h in [c["headline"], *c.get("headlines", []), *c.get("used", []), *c.get("tried", [])]}, []
        for x in true:
            if same_text(x["headline"]) not in seen:
                seen.add(same_text(x["headline"]))
                new.append(x)
        again += len(true) - len(new)
        if new:
            out[ad["adId"]] = new[:3]
    _say_dropped("AI 새 문구", dropped)
    if again:
        print(f"  AI 새 문구: 이미 있거나 전에 진 제목과 같아 {again}개 버림", flush=True)
    return out


INTENT_SYSTEM = """당신은 네이버 검색광고를 운영하는 한국 퍼포먼스 마케터입니다.
광고주가 산 키워드와, 그 광고가 실제로 노출된 '손님의 검색어'를 보고 각 검색어를 분류합니다.
- buy: 이 광고주의 상품·서비스를 사거나 문의할 가능성이 있음 (가격·추천·구매·지역+업종·브랜드 비교 등 포함)
- info: 사려는 게 아니라 정보만 찾음 (단점, 뜻, 사이즈표, 만드는 법, 후기 모음, 고장 수리법 등)
- unrelated: 광고주 상품과 다른 뜻 (동음이의어, 다른 업종, 회사 채용·주가 등)
음식점 · 카페 · 미용실처럼 손님이 찾아가는 가게라면, 가까운 지역명 + 맛집 · 카페 · 후기 · 리뷰 · 추천은 갈 곳을 고르는 손님이니 buy 입니다.
같은 지역에서 함께 비교할 만한 가게나 메뉴를 찾는 말도 buy 로 둡니다. 특정한 다른 가게 이름을 찾는 말만 unrelated 입니다.
광고가 연결되는 페이지 제목에 다른 사이트 · 본사 · 가맹 브랜드 이름이 있으면 광고주는 그곳의 가맹점 · 입점 업체입니다. 그 이름을 찾는 말은 buy 입니다.
확실하지 않으면 buy 로 둡니다, 잘못 막으면 손님을 잃기 때문입니다. why 는 15자 이내 한국어."""

INTENT_SCHEMA = {
    "type": "object",
    "properties": {"terms": {"type": "array", "items": {
        "type": "object",
        "properties": {"term": {"type": "string"}, "intent": {"type": "string", "enum": ["buy", "info", "unrelated"]},
                       "why": {"type": "string"}},
        "required": ["term", "intent", "why"], "additionalProperties": False}}},
    "required": ["terms"], "additionalProperties": False,
}
INTENT_MAX_TERMS = 60


# ───────── AI 답 보관 (같은 질문을 매일 다시 묻지 않음) ─────────
# 키워드 · 검색어의 '뜻'은 날마다 바뀌지 않음. 매일 17곳 × 수백 개를 다시 묻던 것을 30일 보관해 비용을 줄임.
# AI_CACHE_FILE 이 있을 때만 (매일 실행이 GitHub 캐시로 이어 붙임). 업체 · 검색어는 해시로만 남기고, 답에 검색어가 섞일 수 있어 파일은 잠가서 저장 (vault).
CACHE_DAYS = 30
_cache: dict | None = None


def _cache_load() -> dict:
    global _cache
    if _cache is None:
        _cache = {}
        path = os.environ.get("AI_CACHE_FILE", "")
        if path:
            import atexit
            atexit.register(cache_save)          # 실행이 어떻게 끝나든(중간 실패 포함) 모은 답은 남김
            try:
                from vault import read
                raw = read(path, "ai-cache")[0] or {}
                cut = time.time() - CACHE_DAYS * 86400
                _cache = {k: v for k, v in raw.items() if isinstance(v, list) and len(v) == 2 and v[0] >= cut}
            except (OSError, ValueError, AttributeError):
                _cache = {}
    return _cache


def _cache_key(kind: str, business: str, text: str) -> str:
    return hashlib.sha256(f"{kind}|{business}|{text}".encode()).hexdigest()[:24]


def cache_get(kind: str, business: str, text: str):
    v = _cache_load().get(_cache_key(kind, business, text))
    return v[1] if v else None


def cache_put(kind: str, business: str, values: dict) -> None:
    c = _cache_load()
    now = int(time.time())
    for text, val in values.items():
        c[_cache_key(kind, business, text)] = [now, val]


def cache_save() -> None:
    path = os.environ.get("AI_CACHE_FILE", "")
    if path and _cache is not None:
        try:
            from vault import write
            write(path, _cache, "ai-cache")
        except OSError:
            pass


def classify_search_terms(terms: list[str], keywords: list[str], business: str = "", site: str = "") -> dict[str, dict]:
    """{검색어: {intent, why}}, info · unrelated 만 돌려줌 (사람이 보고 제외 키워드로 막을지 정하는 후보).
    키가 없거나 실패하면 {}. 받은 목록에 없는 검색어는 버림."""
    terms = [t for t in dict.fromkeys(terms) if t][:INTENT_MAX_TERMS]
    # "term2": 분류 기준을 바꾸면 이름도 바꿈, 30일 보관해 둔 예전 답이 그대로 나오지 않게
    # 상호를 모르면 기준이 달라짐(가게 이름을 막지 않음): 예전 답을 쓰지 않게 이름을 따로 둠
    who = f"{business}|{site}" if site else business or "?"
    known = {t: cache_get("term2", who, t) for t in terms}
    out = {t: v for t, v in known.items() if isinstance(v, dict)}
    terms = [t for t, v in known.items() if v is None]   # 전에 물어본 검색어는 다시 묻지 않음
    if not terms or not ai_ready():
        return out
    try:
        import anthropic  # noqa: F401  (설치 안 돼 있으면 AI 없이)
    except ImportError:
        return {}
    brief = {"광고주": business or "상호를 모름. 특정 가게 · 업체 이름을 찾는 검색어는 이 광고주 자신일 수 있으니 buy 로 두세요", **({"광고가 연결되는 페이지 제목": site} if site else {}), "광고주가 산 키워드(예)": keywords[:40], "검색어": terms}
    try:
        resp = client().beta.messages.create(
            model=MODEL, max_tokens=4000, system=INTENT_SYSTEM,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": INTENT_SCHEMA}},
            **_fallback_args(),
            messages=[{"role": "user", "content": "검색어를 분류해 주세요.\n" + json.dumps(brief, ensure_ascii=False)}],
        )
        if resp.stop_reason in ("refusal", "max_tokens"):
            return {}
        data = json.loads(next(b.text for b in resp.content if b.type == "text"))
    except Exception as e:  # noqa: BLE001, AI 가 실패해도 리포트는 나감
        print(f"  검색어 분류 실패: {_why(e)}", flush=True)
        return {}
    allowed = set(terms)
    got = {x["term"]: x for x in data.get("terms", []) if x.get("term") in allowed}
    # 사려는 검색어(buy)도 '문제 없음(0)'으로 보관해 다음 날 다시 묻지 않음
    cache_put("term2", who, {t: ({"intent": x["intent"], "why": str(x.get("why", ""))[:30]}
                                     if x.get("intent") in ("info", "unrelated") else 0) for t, x in got.items()})
    return out | {t: {"intent": x["intent"], "why": str(x.get("why", ""))[:30]}
                  for t, x in got.items() if x.get("intent") in ("info", "unrelated")}


# ───────── AI 마케팅 운영: 공통 ─────────
# 원칙: AI 는 '무엇을 해 볼지'를 넓히고, 돈이 움직이는 결정은 숫자 규칙과 안전장치가 함.
# 모두 실패하면 조용히 빈 값을 돌려주고, 리포트는 AI 없이도 그대로 나감.

def _ask_json(system: str, user: str, schema: dict, effort: str = "low") -> dict | None:
    if not ai_ready():
        return None
    try:
        resp = client().beta.messages.create(
            model=MODEL, max_tokens=4000, system=system,
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            **_fallback_args(), messages=[{"role": "user", "content": user}])
        if resp.stop_reason in ("refusal", "max_tokens"):
            return None
        return json.loads(next(b.text for b in resp.content if b.type == "text"))
    except Exception as e:  # noqa: BLE001
        print(f"  AI 호출 실패: {_why(e)}", flush=True)
        return None


def _ask_text(system: str, user: str, payload: dict) -> str | None:
    """글을 쓰고, 데이터에 없는 숫자가 있으면 한 번 고쳐 쓰게 함. 그래도 틀리면 None."""
    if not ai_ready():
        return None
    try:
        cli = client()
        messages = [{"role": "user", "content": user + "\n\n" + json.dumps(payload, ensure_ascii=False)}]
        for n in range(2):
            resp = cli.beta.messages.create(model=MODEL, max_tokens=3000, system=system,
                                               output_config={"effort": "medium"}, **_fallback_args(), messages=messages)
            if resp.stop_reason == "refusal":
                return None
            text = "".join(b.text for b in resp.content if b.type == "text").strip()
            if not text:
                return None
            bad = unknown_numbers(text, payload)
            if not bad:
                return plain_text(text)
            print(f"  AI 글 숫자 확인 실패 {len(bad)}건 (시도 {n + 1})", flush=True)
            messages += [{"role": "assistant", "content": resp.content},
                         {"role": "user", "content": "다음 숫자는 데이터에 없습니다: " + ", ".join(bad[:10])
                          + ". 데이터에 있는 숫자만 써서 전체를 다시 써주세요."}]
        return None
    except Exception as e:  # noqa: BLE001
        print(f"  AI 글쓰기 실패: {_why(e)}", flush=True)
        return None


# ───────── 1. 새 키워드 발굴 ─────────
KW_SYSTEM = """당신은 네이버 검색광고 키워드 전문가입니다. 광고그룹마다, 그 그룹 상품을 살 사람이
검색할 만한데 아직 등록되지 않은 키워드를 제안합니다.
- '네이버연관검색어'는 네이버가 준 실제 검색어와 월 검색수입니다. 그중 이 그룹 상품 · 서비스와 맞는 것을 먼저 고릅니다
  (다른 상품 · 다른 지역 · 다른 업종 · 경쟁사 상호는 고르지 않습니다).
- 그다음 기존 키워드 · 광고 문구에 있는 상품 · 용도 · 지역 · 특징을 조합해 직접 떠올린 말을 더합니다. 없는 상품을 지어내지 않습니다.
- 사려는 의도가 있는 말 위주 (추천, 가격, 비용, 업체, 예약, 종류+용도, 지역+업종). '뜻 · 만드는 법 · 무료 · 알바' 같은 정보 탐색은 빼세요.
- 띄어쓰기 없는 형태로, 2~15자. 그룹마다 최대 6개."""
KW_SCHEMA = {"type": "object", "properties": {"keywords": {"type": "array", "items": {
    "type": "object", "properties": {"adgroupId": {"type": "string"}, "keyword": {"type": "string"}},
    "required": ["adgroupId", "keyword"], "additionalProperties": False}}},
    "required": ["keywords"], "additionalProperties": False}


def suggest_keywords(groups: list[dict], existing: set[str], business: str = "") -> list[dict]:
    """[{adgroupId, keyword}], 받은 그룹에만, 이미 있는 키워드는 빼고. 검색량 확인은 부르는 쪽에서."""
    if not groups:
        return []
    data = _ask_json(KW_SYSTEM, "광고주: " + business + "\n" + json.dumps(groups, ensure_ascii=False), KW_SCHEMA)
    ids = {g["adgroupId"] for g in groups}
    seen, out = set(), []
    for x in (data or {}).get("keywords", []):
        k = str(x.get("keyword", "")).replace(" ", "").strip()
        if x.get("adgroupId") in ids and 2 <= len(k) <= 15 and k.lower() not in existing and k not in seen:
            seen.add(k)
            out.append({"adgroupId": x["adgroupId"], "keyword": k})
    return out[:40]


# ───────── 3. 확장소재 문구 ─────────
EXT_SYSTEM = """당신은 네이버 파워링크 확장소재 카피라이터입니다. 확장소재가 없거나 부족한 광고그룹마다,
광고 문구에 있는 사실만으로 확장소재 초안을 씁니다. 없는 할인·무료배송·1위 같은 주장을 지어내지 않습니다.
- 홍보문구(promo): 공백 포함 14자 이하 3개 / 서브링크 이름(sublinks): 6자 이하 3개 (예: 신상품, 베스트, 후기)
- 추가제목(titles): 공백 포함 15자 이하 3개. 주요 키워드 하나를 자연스럽게 넣고, 지금 제목과 같은 말을 되풀이하지 않습니다.
- 추가설명(extras): 공백 포함 20자 이상 45자 이하 2개. 지금 설명에 없는 각도(용도 · 상황 · 고르는 이유)로 씁니다.
- 과장·최상급 표현과 특수문자 남용을 피합니다 (네이버 검수 기준). 가운뎃점(·)과 이모지는 네이버가 받지 않으니 쓰지 않습니다."""
# 네이버 확장소재가 받는 글자 (공식 답변: naver/searchad-apidoc 이슈 1353), 이 밖의 글자가 있으면 등록이 거절됨
EXT_CHARS = re.compile(r"""[가-힣ㄱ-ㅎㅏ-ㅣA-Za-z0-9 ~!#$%&():;?=+,\-./"']+""")
EXT_SCHEMA = {"type": "object", "properties": {"groups": {"type": "array", "items": {
    "type": "object", "properties": {"adgroup": {"type": "string"},
                                     "promo": {"type": "array", "items": {"type": "string"}},
                                     "titles": {"type": "array", "items": {"type": "string"}},
                                     "extras": {"type": "array", "items": {"type": "string"}},
                                     "sublinks": {"type": "array", "items": {"type": "string"}}},
    "required": ["adgroup", "promo", "titles", "extras", "sublinks"], "additionalProperties": False}}},
    "required": ["groups"], "additionalProperties": False}


def extension_ideas(groups: list[dict]) -> list[dict]:
    """groups: [{adgroup, headline, description, keywords}] → [{adgroup, promo:[], sublinks:[], titles?:[], extras?:[]}]
    (글자 수 넘는 건 버림 · missing 을 주면 그 그룹에 빠진 종류만 · 지금 광고의 제목 · 설명과 같은 것은 버림)"""
    if not groups:
        return []
    data = _ask_json(EXT_SYSTEM, json.dumps(groups, ensure_ascii=False), EXT_SCHEMA)
    want = {g["adgroup"]: g for g in groups}
    out, dropped = [], 0
    for g in (data or {}).get("groups", []):
        if g.get("adgroup") not in want:
            continue
        b = want[g["adgroup"]]
        facts = [b.get("headline", ""), b.get("description", ""), *b.get("headlines", []), *b.get("descriptions", [])]
        lack, now = b.get("missing"), {str(f or "").strip() for f in facts}
        idea = {"adgroup": g["adgroup"]}
        for field, top, keep in (("promo", 14, 2), ("sublinks", 6, 3), ("titles", 15, 2), ("extras", 45, 2)):
            xs = [p.strip() for p in g.get(field) or [] if EXT_CHARS.fullmatch(p.strip()) and len(p.strip()) <= top]
            ok = [p for p in xs if not made_up(p, facts, b.get("keywords"))]
            dropped += len(xs) - len(ok)
            if lack is not None and field != "sublinks" and field not in lack:
                ok = []
            if field in ("titles", "extras"):
                ok = [p for p in ok if p not in now]
                if not ok:
                    continue
            idea[field] = ok[:keep]
        if any(idea.get(f) for f in ("promo", "sublinks", "titles", "extras")):
            out.append(idea)
    _say_dropped("AI 홍보문구", dropped)
    return out


# ───────── 4. 주간 전략 메모 ─────────
MEMO_SYSTEM = """당신은 이 광고 계정을 맡은 시니어 퍼포먼스 마케터입니다. 월요일 아침, 사장님께 '이번 주 우선순위 3가지'를 씁니다.
- 번호 매긴 3줄. 각 줄: 무엇을 · 왜(데이터 근거) · 기대 효과. 한 줄 80자 안팎.
- 자동 운영이 이미 하는 일(입찰가 조정 · 손해 키워드 끄기 · 제외 키워드)은 반복하지 말고, 사람이 결정·작업해야 하는 일 위주
  (예: 랜딩 페이지 고치기, 확장소재 붙이기, 예산 늘릴지 결정, 품절 확인, 새 상품 광고 추가).
- 숫자는 주어진 데이터에 있는 것만. 인사·맺음말 없이."""


def weekly_memo(payload: dict) -> str | None:
    return _ask_text(MEMO_SYSTEM, "이번 주 이 광고 계정의 데이터입니다.", payload)


# ───────── 5. 이상 신호 원인 추리 ─────────
ALERT_SYSTEM = """당신은 네이버 검색광고 운영 담당자입니다. 경고(광고비 급증 · 광고 멈춤 등)와, 캠페인별로 어제와 직전 7일 평균을
비교한 표를 보고, 무엇 때문일 가능성이 큰지와 지금 확인할 것을 2~3문장으로 씁니다.
- 표에 있는 숫자만. 확실하지 않으면 '가능성'으로 말합니다. 인사 없이."""


def explain_alert(payload: dict) -> str | None:
    return _ask_text(ALERT_SYSTEM, "경고와 캠페인별 비교입니다.", payload)


# ───────── 검색 의도 점수 (전환 추적 없는 계정의 '가상 전환') ─────────
# 이름을 따로 둠: 예전엔 위 검색어 분류와 같은 이름(INTENT_SYSTEM · INTENT_SCHEMA)이라 이 줄이 그것을 덮어써,
# 12-01 부터 검색어 분류가 엉뚱한 질문을 보내고 늘 빈 결과를 받았음 (AI 비용만 나감)
SCORE_SYSTEM = """당신은 한국 검색광고 분석가입니다. 키워드마다 '이 말로 검색한 사람이 곧 구매 · 예약 · 방문 · 상담으로
이어질 가능성'을 0~100 점으로 매깁니다. 광고주 업종을 기준으로 판단합니다.
- 높음(70~100): 지역+업종, 가격 · 예약 · 후기 · 위치 · 상호명, 구체적 상품명
- 중간(40~69): 업종 일반어
- 낮음(0~39): 뜻 · 정보 · 무료 · 만들기 · 채용 · 중고 · 다른 업종으로 읽히는 말
점수만 매기고 키워드 글자를 바꾸지 않습니다."""
SCORE_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "keyword": {"type": "string"}, "score": {"type": "integer"}}, "required": ["keyword", "score"], "additionalProperties": False}}},
    "required": ["items"], "additionalProperties": False}


def intent_scores(keywords: list[str], business: str = "") -> dict[str, int]:
    """{키워드: 0~100}. 실패하면 {} (판단은 그대로)."""
    if not keywords:
        return {}
    have = {k: cache_get("score", business, k) for k in keywords}
    done = {k: v for k, v in have.items() if isinstance(v, int)}
    keywords = [k for k in keywords if k not in done]    # 전에 매긴 키워드는 다시 묻지 않음
    if not keywords:
        return done
    data = _ask_json(SCORE_SYSTEM, "광고주: " + business + "\n키워드: " + json.dumps(keywords, ensure_ascii=False), SCORE_SCHEMA)
    want = set(keywords)
    got = {str(x["keyword"]): max(0, min(100, int(x["score"]))) for x in (data or {}).get("items", [])
           if str(x.get("keyword")) in want and isinstance(x.get("score"), int)}
    cache_put("score", business, got)
    return done | got
