"""새 소재 문구 제안: '소재를 바꾸세요'에서 끝내지 않고, 잘된 소재의 사실만 써서 바로 쓸 문구 3개를 줍니다.

- 바탕 글은 이 계정에서 결과가 가장 좋았던 소재의 제목 · 본문. 거기 없는 할인 · 숫자 · 효능이 들어간 문구는 버림 (naverads/ai.py made_up).
- 일주일에 한 번만 새로 씀 (날마다 바뀌면 준비할 수 없고 AI 비용도 듦). 그동안은 홈페이지가 지난 제안을 그대로 보여 줌.
- 광고를 만들거나 바꾸지 않음. 사람이 보고 고름.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "naverads"))

FRESH_DAYS = 7
MAX_SOURCES, MAX_IDEAS = 3, 3
HEAD_MAX, BODY_MAX, SCENE_MAX = 40, 400, 200

SYSTEM = """당신은 한국 메타(인스타그램 · 페이스북) 광고의 소재를 기획하는 시니어 카피라이터입니다.
'잘된소재'의 글을 바탕으로, 같은 상품을 다른 각도에서 보여 주는 새 소재 3개를 씁니다.
규칙
- '잘된소재'의 글에 있는 사실(상품 · 가격 · 혜택 · 지역)만 씁니다. 없는 할인 · 수치 · 후기 · 효능 · 기간 한정을 지어내지 않습니다.
- 세 개는 서로 각도가 달라야 합니다. 예: 손님이 겪는 불편, 쓰는 장면, 고르는 기준, 자주 묻는 걱정에 대한 답.
- headline 은 30자 이하. body 는 2~4문장, 첫 문장만 읽어도 무엇을 파는지 알 수 있게. 마지막은 할 행동 하나.
- scene 은 사진이나 영상으로 무엇을 찍을지 한두 문장. 휴대폰으로 가게에서 찍을 수 있는 것으로, 영상이면 첫 3초 장면부터 씁니다.
- angle 은 어떤 각도인지 12자 이하.
- 읽는 사람의 몸 · 건강 · 나이 · 형편을 단정해 부르지 않습니다 ("살찐 당신", "빚이 있으신가요" 금지. 메타 광고 심사에서 거절됩니다).
- 최상급 · 과장 표현, 긴 줄표, 해시태그 나열을 쓰지 않습니다. 이모지는 쓰지 않습니다.
- '덜된소재'가 있으면 그 글의 말투와 구성을 되풀이하지 않습니다."""

SCHEMA = {"type": "object", "properties": {"ideas": {"type": "array", "items": {
    "type": "object", "properties": {k: {"type": "string"} for k in ("angle", "headline", "body", "scene")},
    "required": ["angle", "headline", "body", "scene"], "additionalProperties": False}}},
    "required": ["ideas"], "additionalProperties": False}


def fresh(at: str, now: dt.datetime | None = None) -> bool:
    """지난 제안이 아직 일주일 안인가."""
    try:
        t = dt.datetime.fromisoformat(str(at or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    t = t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    return ((now or dt.datetime.now(dt.timezone.utc)) - t).days < FRESH_DAYS


def pick(rep: dict) -> tuple[list[dict], list[dict], str]:
    """(잘된 소재, 덜된 소재, 지금 새 소재가 필요한 까닭)."""
    ads = [a for a in rep.get("ads") or [] if a.get("cost")]
    lead = {a["id"] for a in ads if a.get("isLead")}
    n = lambda a: (a.get("leads") if a["id"] in lead else a.get("conv")) or 0
    good = sorted((a for a in ads if a.get("verdict") in ("증액", "유지") and n(a)), key=lambda a: -n(a))[:MAX_SOURCES]
    if not good:      # 결과가 아직 없으면 가장 잘 눌린 것
        good = sorted((a for a in ads if a.get("clk", 0) >= 30 and a.get("verdict") not in ("감액", "중단 검토")), key=lambda a: -a.get("ctr", 0))[:2]
    bad = [a for a in ads if a.get("verdict") == "중단 검토"][:2]
    kinds = {x.get("type") for x in (rep.get("diagnosis") or {}).get("todo") or []}
    why = ("지금 소재가 지쳐 바꿀 때가 됐습니다." if rep.get("fatigue") else
           "소재가 하나뿐인 광고세트에 넣을 예비 소재입니다." if "solo" in kinds else
           "경쟁 광고보다 약한 소재를 바꿀 때 쓰세요." if "quality" in kinds else
           "잘되고 있을 때 미리 준비해 두면 지금 소재가 지쳐도 끊기지 않습니다.")
    return good, bad, why


def _first(xs) -> str:
    return str((xs or [{}])[0].get("text") or "") if isinstance(xs, list) and xs and isinstance(xs[0], dict) else ""


def texts(api, account_id: str, ids: list[str]) -> dict[str, dict]:
    """{광고 id: {title, body}}. 제목 · 본문이 여러 벌인 광고는 첫 벌."""
    from meta_api import account_path
    out = {}
    if not ids:
        return out
    for o in api.pages(f"{account_path(account_id)}/ads", {
            "fields": "id,creative{title,body,object_story_spec,asset_feed_spec}", "limit": 50,
            "filtering": json.dumps([{"field": "id", "operator": "IN", "value": ids}])}):
        c = o.get("creative") or {}
        story, feed = c.get("object_story_spec") or {}, c.get("asset_feed_spec") or {}
        d = story.get("link_data") or story.get("video_data") or {}
        title = c.get("title") or d.get("name") or d.get("title") or _first(feed.get("titles"))
        body = c.get("body") or d.get("message") or _first(feed.get("bodies"))
        if title or body:
            out[str(o["id"])] = {"title": str(title or "")[:200], "body": str(body or "")[:1200]}
    return out


def write(good: list[dict], bad: list[dict], ask=None) -> list[dict]:
    """[{angle, headline, body, scene}]. 바탕 글에 없는 약속 · 숫자가 있거나 너무 긴 것은 버림."""
    from ai import _ask_json, _say_dropped, ai_ready, made_up, plain_text
    if not good or (ask is None and not ai_ready()):
        return []
    brief = {"잘된소재": good, "덜된소재": bad}
    data = (ask or _ask_json)(SYSTEM, "새 소재 3개를 써 주세요.\n" + json.dumps(brief, ensure_ascii=False), SCHEMA) or {}
    facts = [x[k] for x in good for k in ("title", "body")]
    out, dropped = [], 0
    for x in data.get("ideas") or []:
        v = {k: plain_text(str(x.get(k) or "")).replace("—", ",").strip() for k in ("angle", "headline", "body", "scene")}
        if not v["headline"] or not v["body"] or len(v["headline"]) > HEAD_MAX or len(v["body"]) > BODY_MAX:
            continue
        if made_up(v["headline"] + " " + v["body"], facts):
            dropped += 1
            continue
        out.append({**v, "angle": v["angle"][:20], "scene": v["scene"][:SCENE_MAX]})
    _say_dropped("새 소재 문구", dropped)
    return out[:MAX_IDEAS]


def make(api, account_id: str, good: list[dict], bad: list[dict], why: str, at: str = "", ask=None) -> dict | None:
    """리포트에 싣는 모양. 지난 제안이 아직 새것이면 {"keep": True} (홈페이지가 지난 것을 이어 보여 줌)."""
    if fresh(at):
        return {"keep": True}
    tx = texts(api, account_id, [str(a["id"]) for a in good + bad])
    src = [tx[str(a["id"])] for a in good if str(a["id"]) in tx]
    ideas = write(src, [tx[str(a["id"])] for a in bad if str(a["id"]) in tx], ask)
    if not ideas:
        return None
    return {"at": dt.datetime.now(dt.timezone.utc).isoformat(), "why": why, "from": [a["name"] for a in good if str(a["id"]) in tx], "ideas": ideas}
