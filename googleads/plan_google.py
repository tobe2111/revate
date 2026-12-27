"""구글 '지금 할 일': 알림 · 진단에 흩어진 말을 '무엇을 · 왜 · 어떻게' 로 모아 할 순서대로 세움.

'승인 대기 제안'은 버튼으로 바꿀 수 있는 것(입찰가 · 예산 …)이고, 여기는 사람이 구글 · 홈페이지 화면에서 직접 해야 하는 것.
rep["ends"]   = 캠페인 종료일 [{id, name, end}]          (google_api.campaign_ends)
rep["policy"] = 구글이 막거나 제한한 광고 [{name, status, topics}] (google_api.ad_policy)
줄마다 {id, title, why, how, covers}. covers = 이 할 일이 대신하는 진단 종류 (화면에서 같은 말을 두 번 하지 않게).
"""
from __future__ import annotations

import datetime as dt

ENDING_SOON = 7          # 종료일이 이만큼 남으면 미리 알림
TAG_HOW = ("구글 광고 → 목표 → 전환 → 요약에서 태그 설치 방법을 열고, 나온 코드를 홈페이지 모든 페이지에 붙입니다 (홈페이지 만든 곳에 그대로 전달해도 됩니다). "
           "붙인 뒤 '구매 추적 점검표'에서 확인합니다.")

# 구글 정책 이름 → 쉬운 말. 여기 없는 이름은 구글이 적은 그대로 보여 줌 (뜻을 지어내지 않음)
TOPIC_KO = {
    "HEALTH_IN_PERSONALIZED_ADS": "건강 관련 내용이라 관심사 · 방문 기록으로 고른 사람에게는 보여 줄 수 없음",
    "PERSONALIZED_ADS": "민감한 업종이라 관심사 · 방문 기록으로 고른 사람에게는 보여 줄 수 없음",
    "DESTINATION_NOT_WORKING": "광고를 누르면 열리는 페이지가 열리지 않음",
    "DESTINATION_MISMATCH": "광고에 적힌 주소와 실제로 열리는 주소가 다름",
    "DESTINATION_NOT_CRAWLABLE": "구글이 연결 페이지를 읽을 수 없음",
    "TRADEMARKS_IN_AD_TEXT": "문구에 다른 회사 상표가 들어 있음",
    "MISLEADING_CONTENT": "오해를 부를 수 있는 표현이 있음",
    "CLICKBAIT": "지나치게 자극적인 문구",
    "IMAGE_QUALITY": "이미지 품질 문제",
}
NOT_FIXABLE = {"HEALTH_IN_PERSONALIZED_ADS", "PERSONALIZED_ADS"}      # 업종 때문에 생기는 제한: 문구를 고쳐도 그대로


def _md(day: str) -> str:
    return f"{int(day[5:7])}월 {int(day[8:10])}일"


def end_day(v) -> dt.date | None:
    """'2026-12-13 23:59:59' → 날짜. 비었거나 '끝 없음'(2037년)이면 None."""
    try:
        d = dt.date.fromisoformat(str(v or "")[:10])
    except ValueError:
        return None
    return d if d.year < 2037 else None


def _names(rows: list[str]) -> str:
    got = list(dict.fromkeys(x for x in rows if x))
    return ", ".join(f"'{x}'" for x in got[:2]) + (f" 등 {len(got)}개" if len(got) > 2 else "")


def policy_text(ads: list[dict]) -> str:
    topics = list(dict.fromkeys(t for a in ads for t in a.get("topics") or []))
    return " · ".join(TOPIC_KO.get(t, t) for t in topics[:4])


def build_plan(rep: dict, today: dt.date) -> list[dict]:
    out: list[dict] = []

    def add(pid, title, why, how, *covers):
        out.append({"id": pid, "title": title, "why": why, "how": how, "covers": list(covers)})

    ins = {i.get("type") for i in rep.get("insights") or []}
    stop = next((a for a in rep.get("alerts") or [] if a.get("type") == "stopped"), None)
    ends = [(c, end_day(c.get("end"))) for c in rep.get("ends") or []]
    spent = {c.get("campaignId") for c in rep.get("campaigns") or [] if c.get("cost", 0) > 0}
    over = [(c, d) for c, d in ends if d and d < today and c.get("id") in spent]
    soon = [(c, d) for c, d in ends if d and 0 <= (d - today).days <= ENDING_SOON and c.get("id") in spent]
    clk = (rep.get("totals") or {}).get("clk", 0)

    # 1) 신청 · 구매를 셀 수 있게. 광고가 멈춰 있을 때는 다시 켜기 전에 해야 돈을 쓰면서 못 세는 일이 없음
    first = "다시 켜기 전에 먼저 하셔야 다음 광고비부터 성과를 셀 수 있습니다. " if stop else ""
    page = next((x.get("url", "") for x in rep.get("landing") or [] if x.get("cost", 0) > 0), "")
    if "tag_silent" in ins:
        add("tag", "홈페이지에 구글 태그 달기", f"{first}클릭이 {clk:,}번인데 최근 30일 동안 구글은 페이지 방문조차 한 번도 세지 못했습니다. 지금은 신청이 들어와도 0건으로 셉니다.",
            TAG_HOW + (f" 광고를 누르면 열리는 페이지({page})에 꼭 있어야 합니다." if page else ""), "tag_silent", "tracking")
    elif "tracking" in ins:
        add("tracking", "신청 · 구매를 구글이 셀 수 있게 하기", f"{first}구글이 센 구매 · 문의가 없어 어떤 광고가 손님을 데려오는지 알 수 없습니다.",
            "구글 광고 → 목표 → 전환 → 요약 → 전환 액션 만들기. 쇼핑몰은 '구매', 상담 · 신청을 받는 곳은 '리드 양식 제출'을 고르고, 신청이 끝난 화면에 코드를 붙입니다.", "tracking")
    elif "tracking_drop" in ins:
        add("tracking_drop", "구매 추적이 끊겼는지 확인하기", "광고비는 그대로인데 구매가 갑자기 거의 잡히지 않습니다. 홈페이지를 고치면서 코드가 빠지는 일이 많습니다.",
            "결제를 한 번 끝까지 해 보고, '구매 추적 점검표'에서 구매 신호가 가는지 확인합니다.", "tracking_drop")

    # 2) 멈춘 까닭
    if stop:
        if over:
            day = max(d for _, d in over)
            add("ended", f"캠페인 종료일 늘리기: {_names([c['name'] for c, _ in over])}",
                f"종료일이 {_md(day.isoformat())}로 정해져 있어 그 뒤로 광고가 나가지 않습니다. 일부러 끝내신 것이면 그대로 두셔도 됩니다.",
                "구글 광고 → 캠페인 → 이 캠페인 → 설정 → 시작일 및 종료일에서 날짜를 뒤로 바꿉니다. 하루 예산도 함께 확인합니다.")
        elif not any(a.get("status") == "DISAPPROVED" for a in rep.get("policy") or []):
            add("stopped", "광고가 멈춘 까닭 확인하기", stop.get("title", "") + (f". 구글이 알려 준 까닭: {stop['why']}" if stop.get("why") else "") + ".",
                "구글 광고 첫 화면의 빨간 알림과 '결제' 화면을 봅니다. 결제 수단 · 광고 검토 · 캠페인 켜짐 순서로 확인합니다.")
    for c, d in soon:
        left = (d - today).days
        add(f"ending:{c['id']}", f"'{c['name']}' 캠페인이 {'오늘' if not left else f'{left}일 뒤'} 끝납니다: 이어 갈지 정하기",
            f"종료일이 {_md(d.isoformat())}입니다. 그대로 두면 그 뒤로 광고가 나가지 않습니다.",
            "이어 가려면 구글 광고 → 캠페인 → 이 캠페인 → 설정 → 시작일 및 종료일에서 날짜를 뒤로 바꿉니다.")

    # 3) 구글이 막거나 제한한 광고
    pol = rep.get("policy") or []
    bad = [a for a in pol if a.get("status") == "DISAPPROVED"]
    lim = [a for a in pol if a.get("status") != "DISAPPROVED"]
    see = "구글 광고 → 광고 → 상태 칸에 마우스를 올리면 자세한 이유가 나옵니다. "
    if bad:
        add("policy:bad", f"구글이 거절한 광고 {len(bad)}개 고치기", f"이 광고는 손님에게 보이지 않습니다. 이유: {policy_text(bad) or '구글 화면에서 확인'}",
            see + "이유에 맞게 문구나 연결 페이지를 고치고 저장하면 다시 검토합니다. 잘못 거절됐으면 '이의신청'을 누릅니다.")
    if lim:
        topics = {t for a in lim for t in a.get("topics") or []}
        fixed = bool(topics) and topics <= NOT_FIXABLE
        add("policy:limited", f"노출이 제한된 광고 {len(lim)}개 " + ("타겟 확인하기" if fixed else "확인하기"),
            f"광고는 나갈 수 있지만 보이는 범위가 줄어듭니다. 이유: {policy_text(lim) or '구글 화면에서 확인'}",
            "업종 때문에 생기는 제한이라 문구를 고쳐도 풀리지 않습니다. 관심사 · 다시 방문한 사람 대신 지역 · 나이로 고르는 방식을 검토해 주세요." if fixed
            else see + "이유에 맞게 문구나 이미지를 바꿉니다.")

    # 4) 셀 수 있게 된 다음에 할 일
    click = [c["name"] for c in rep.get("campaigns") or [] if c.get("bidding") == "TARGET_SPEND" and c.get("cost", 0) > 0]
    if click and ("click_bidding" in ins or "tag_silent" in ins):
        add("bidding", f"신청이 잡히기 시작하면 입찰 방식을 '전환수 최대화'로 바꾸기: {_names(click)}",
            "지금은 '클릭수 최대화'라 구글이 신청할 사람보다 잘 누르는 사람에게 보여 줄 수 있습니다. 셀 수 없는 동안 바꾸면 구글이 배울 것이 없어, 먼저 위의 추적부터 해야 합니다.",
            "구글 광고 → 캠페인 → 이 캠페인 → 설정 → 입찰에서 바꿉니다. 바꾼 뒤 1~2주는 구글이 배우는 기간이라 다시 건드리지 않습니다.", "click_bidding")
    if rep.get("mode") == "profit" and (rep.get("settings") or {}).get("marginConfirmed") is False:
        add("margin", "마진율 알려 주기", "판매가에서 원가 · 배송비 · 수수료를 뺀 비율을 알아야 광고로 실제 남은 돈을 계산할 수 있습니다.",
            "운영 콘솔 → 구글 광고 → 계정 설정의 '마진율' 칸에 넣으면 다음 분석부터 반영됩니다.")
    return out
