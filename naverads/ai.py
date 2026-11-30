"""Claude 로 보고서 코멘트 쓰기. 분석·추천만 하고, 광고 계정은 바꾸지 않습니다.

ANTHROPIC_API_KEY 가 없거나 호출이 실패하면 None 을 돌려주고, 그때는 규칙 기반 요약만 보냅니다.
"""

from __future__ import annotations

import json
import os

from numcheck import unknown_numbers

MODEL = os.environ.get("AI_MODEL", "").strip() or "claude-opus-5-5"

SYSTEM = """당신은 한국 온라인 광고 대행사의 시니어 퍼포먼스 마케터입니다.
광고주(쇼핑몰·소상공인 사장님)에게 보내는 '오늘의 광고 코멘트'를 씁니다.

원칙
- 사장님이 바로 이해하도록 쉬운 한국어로. 전문용어(ROAS, CPC 등)는 쓰면 괄호로 한 번 풀어 씁니다.
- 숫자는 주어진 데이터에 있는 것만 씁니다. 지어내지 않습니다.
- 매출이 아니라 '실제로 남은 돈(이익)' 기준으로 판단합니다. 네이버가 보여주는 전환매출에는 광고가 아니어도 생겼을 매출이 섞여 있을 수 있음을 염두에 둡니다.
- 광고를 직접 바꾸지 않습니다. "~를 추천드립니다", "~를 검토해보세요" 처럼 제안만 합니다.
- 형식: 인사 없이 바로 본문. 4~6개의 짧은 문단 또는 글머리표. 마지막 줄은 이번 주 가장 중요한 할 일 1가지.
- 데이터가 적어 판단이 어려우면 솔직하게 그렇게 말합니다.
- '이상신호'가 있으면 맨 먼저, 무엇을 확인해야 하는지와 함께 말합니다.
- '판단방식'이 전환 추적 없음이면 이익·손해를 말하지 말고, 전환 추적 설정을 권한 뒤 클릭 효율 관점으로만 씁니다."""


def _payload(report: dict) -> dict:
    """AI 에 보낼 핵심만 추립니다 (토큰 절약)."""
    pick = lambda it: {k: it[k] for k in ("name", "level", "campaign", "cost", "clk", "sales", "profit",
                                         "realRoas", "verdict", "note", "rank") if k in it}
    items = report.get("items", [])
    by = lambda v, n: [pick(it) for it in items if it["verdict"] == v][:n]
    return {
        "판단방식": ("전환 추적 없음 — 이익 계산 불가, 클릭 효율로만 판단" if report.get("mode") == "efficiency"
                    else "실제 이익 기준"),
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
    }


def _fallback_args() -> dict:
    """안전 검토로 거절되면 다른 모델로 자동 재시도 (지원 모델만)."""
    if MODEL in {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"}:
        return {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    return {}


def write_comment(report: dict) -> str | None:
    """코멘트를 쓰고, 데이터에 없는 금액·비율이 있으면 한 번 고쳐 쓰게 합니다.
    그래도 틀리면 None (→ 규칙 기반 요약을 대신 보냄)."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic
    except ImportError:
        return None
    payload = _payload(report)
    messages = [{
        "role": "user",
        "content": "아래는 한 광고주의 네이버 검색광고 최근 성과 분석 데이터입니다. "
                   "사장님께 보낼 코멘트를 써주세요.\n\n" + json.dumps(payload, ensure_ascii=False),
    }]
    try:
        client = anthropic.Anthropic()
        for attempt in range(2):
            resp = client.beta.messages.create(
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
                return text
            print(f"  AI 코멘트 숫자 확인 실패 {len(bad)}건 (시도 {attempt + 1})", flush=True)
            messages += [
                {"role": "assistant", "content": resp.content},
                {"role": "user", "content": "다음 숫자는 주어진 데이터에서 찾을 수 없습니다: " + ", ".join(bad[:10])
                 + ". 데이터에 있는 숫자만 그대로 쓰도록 코멘트 전체를 다시 써주세요. 확실하지 않은 숫자는 빼세요."},
            ]
        return None
    except Exception as e:  # noqa: BLE001 — AI 가 실패해도 리포트·메일은 나가야 함 (SDK 버전 차이 등)
        print(f"  AI 코멘트 실패: {type(e).__name__}", flush=True)
        return None


AD_COPY_SYSTEM = """당신은 네이버 파워링크 광고 문구를 쓰는 카피라이터입니다.
클릭률이 낮은 광고 문구마다 더 잘 눌릴 대안을 2개씩 씁니다.
규칙
- 제목은 공백 포함 15자 이하, 설명은 공백 포함 45자 이하.
- 원래 문구에 있는 사실(상품·혜택·지역·가격)만 씁니다. 없는 할인·무료배송·1위 같은 주장을 지어내지 않습니다.
- 과장·최상급 표현(최고, 1위, 100%)과 특수문자 남용을 피합니다 (네이버 광고 검수 기준).
- 검색한 사람이 바로 이해하는 구체적인 표현을 씁니다.
- '주요 키워드'가 있으면 제목에 그중 하나를 자연스럽게 넣습니다 (검색어와 맞으면 굵게 보이고 품질지수가 올라 클릭 단가가 내려갑니다).
- '이 계정에서 잘 눌린 문구'가 있으면 그 말투 · 구성 · 강조점을 참고합니다 (내용을 베끼지 말고, 이 광고의 사실로 씁니다).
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
    """{adId: [{headline, description}, ...]} — 글자 수를 넘는 제안은 버립니다. 실패하면 {}."""
    if not candidates or not os.environ.get("ANTHROPIC_API_KEY"):
        return {}
    try:
        import anthropic
    except ImportError:
        return {}
    brief = [{"adId": c["adId"], "캠페인": c["campaign"], "광고그룹": c["adgroup"],
              "제목": c["headline"], "설명": c["description"],
              "클릭률": f"{c['ctr'] * 100:.2f}%", "그룹 평균 클릭률": f"{c['groupCtr'] * 100:.2f}%",
              **({"주요 키워드": c["keywords"]} if c.get("keywords") else {})}
             for c in candidates]
    examples = [{"제목": w["headline"], "설명": w["description"], "클릭률": f"{w['ctr'] * 100:.2f}%"} for w in (winners or [])[:5]]
    try:
        resp = anthropic.Anthropic().beta.messages.create(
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
        print(f"  광고 문구 제안 실패: {type(e).__name__}", flush=True)
        return {}
    valid_ids = {c["adId"] for c in candidates}
    out: dict[str, list[dict]] = {}
    for ad in data.get("ads", []):
        if ad.get("adId") not in valid_ids:
            continue
        ok = [{"headline": x["headline"].strip(), "description": x["description"].strip()}
              for x in ad.get("suggestions", [])
              if 0 < len(x["headline"].strip()) <= HEADLINE_MAX and 0 < len(x["description"].strip()) <= DESC_MAX]
        if ok:
            out[ad["adId"]] = ok[:3]
    return out


INTENT_SYSTEM = """당신은 네이버 검색광고를 운영하는 한국 퍼포먼스 마케터입니다.
광고주가 산 키워드와, 그 광고가 실제로 노출된 '손님의 검색어'를 보고 각 검색어를 분류합니다.
- buy: 이 광고주의 상품·서비스를 사거나 문의할 가능성이 있음 (가격·추천·구매·지역+업종·브랜드 비교 등 포함)
- info: 사려는 게 아니라 정보만 찾음 (단점, 뜻, 사이즈표, 만드는 법, 후기 모음, 고장 수리법 등)
- unrelated: 광고주 상품과 다른 뜻 (동음이의어, 다른 업종, 회사 채용·주가 등)
확실하지 않으면 buy 로 둡니다 — 잘못 막으면 손님을 잃기 때문입니다. why 는 15자 이내 한국어."""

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


def classify_search_terms(terms: list[str], keywords: list[str], business: str = "") -> dict[str, dict]:
    """{검색어: {intent, why}} — info · unrelated 만 돌려줌 (사람이 보고 제외 키워드로 막을지 정하는 후보).
    키가 없거나 실패하면 {}. 받은 목록에 없는 검색어는 버림."""
    terms = [t for t in dict.fromkeys(terms) if t][:INTENT_MAX_TERMS]
    if not terms or not os.environ.get("ANTHROPIC_API_KEY"):
        return {}
    try:
        import anthropic
    except ImportError:
        return {}
    brief = {"광고주": business, "광고주가 산 키워드(예)": keywords[:40], "검색어": terms}
    try:
        resp = anthropic.Anthropic().beta.messages.create(
            model=MODEL, max_tokens=4000, system=INTENT_SYSTEM,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": INTENT_SCHEMA}},
            **_fallback_args(),
            messages=[{"role": "user", "content": "검색어를 분류해 주세요.\n" + json.dumps(brief, ensure_ascii=False)}],
        )
        if resp.stop_reason in ("refusal", "max_tokens"):
            return {}
        data = json.loads(next(b.text for b in resp.content if b.type == "text"))
    except Exception as e:  # noqa: BLE001 — AI 가 실패해도 리포트는 나감
        print(f"  검색어 분류 실패: {type(e).__name__}", flush=True)
        return {}
    allowed = set(terms)
    return {x["term"]: {"intent": x["intent"], "why": str(x.get("why", ""))[:30]}
            for x in data.get("terms", []) if x.get("term") in allowed and x.get("intent") in ("info", "unrelated")}
