"""잠재고객 양식(상담 신청서) 광고의 신청자 이름 · 연락처 가져오기.

메타 권한: leads_retrieval (그리고 ads_read · pages_show_list · pages_read_engagement · pages_manage_ads ·
            ads_management — 메타가 신청자 읽기에 함께 요구함). 토큰 주인은 그 페이지의 '잠재 고객 액세스' 가 있어야 함.

  python metaads/leads.py --account 123                 최근 24시간 신청자 수만 (이름 · 연락처는 안 보임)
  python metaads/leads.py --account 123 --hours 72      최근 72시간
  python metaads/leads.py --account 123 --to file       내 컴퓨터의 metaads-out/leads/ 에 저장 (GitHub 실행에선 안 됨)

신청자 정보는 개인정보입니다.
  - 이 저장소는 공개라 신청자 정보를 저장소 · 실행 기록 · 결과 파일(Artifacts)에 절대 남기지 않습니다.
  - GitHub 실행(CI)에서는 개수만 적습니다. 화면에 보여 줄 때도 가린 값(김*수 · 010-****-1234)만 씁니다.
  - 보낼 곳(메일 · 구글 시트 등)은 DELIVERY 에 하나씩 붙입니다. 아직 정해지지 않아 'count'(개수만) · 'file'(내 컴퓨터) 만 있습니다.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from meta_api import LEAD_TYPES, MetaAds, MetaAdsError, account_path   # noqa: E402

CI = bool(os.environ.get("GITHUB_ACTIONS"))
LEAD_FIELDS = "id,created_time,ad_id,ad_name,adset_id,campaign_id,form_id,field_data,is_organic,platform"
NAME_KEYS = ("full_name", "name", "이름", "성함")
PHONE_KEYS = ("phone_number", "phone", "전화번호", "연락처", "휴대폰")
EMAIL_KEYS = ("email", "이메일", "work_email")


def summary(line: str) -> None:
    print(line, flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n\n")


# ───── 메타에서 가져오기 ─────
def lead_ad_ids(api: MetaAds, account_id: str, since: dt.datetime) -> list[str]:
    """기간 안에 신청이 잡힌 광고만 (모든 광고를 다 열어 보지 않으려고). 성과 집계는 몇 시간 늦을 수 있어
    하루 앞까지 넉넉히 봅니다."""
    start = (since - dt.timedelta(days=1)).date().isoformat()
    rows = api.pages(f"{account_path(account_id)}/insights",
                     {"level": "ad", "fields": "ad_id,actions", "limit": 500,
                      "time_range": json.dumps({"since": start, "until": dt.date.today().isoformat()})})
    ids = []
    for r in rows:
        if any(a.get("action_type") in LEAD_TYPES and float(a.get("value") or 0) > 0 for a in r.get("actions") or []):
            ids.append(str(r.get("ad_id")))
    return list(dict.fromkeys(i for i in ids if i and i != "None"))


def ad_leads(api: MetaAds, ad_id: str, since: dt.datetime) -> list[dict]:
    """한 광고의 신청자 (since 이후 들어온 것만)."""
    flt = json.dumps([{"field": "time_created", "operator": "GREATER_THAN", "value": int(since.timestamp())}])
    return list(api.pages(f"{ad_id}/leads", {"fields": LEAD_FIELDS, "filtering": flt, "limit": 100}))


def fetch(api: MetaAds, account_id: str, since: dt.datetime) -> list[dict]:
    seen, out = set(), []
    for ad_id in lead_ad_ids(api, account_id, since):
        for raw in ad_leads(api, ad_id, since):
            if raw.get("id") in seen:
                continue
            seen.add(raw.get("id"))
            out.append(normalize(raw))
    out.sort(key=lambda x: x["created"])
    return out


# ───── 정리 · 가리기 ─────
def normalize(raw: dict) -> dict:
    """field_data(질문별 답) → 이름 · 전화 · 메일 + 나머지 답."""
    answers = {}
    for f in raw.get("field_data") or []:
        vals = [str(v) for v in f.get("values") or []]
        answers[str(f.get("name", ""))] = ", ".join(vals)

    def pick(keys):
        for k in list(answers):
            if k.lower() in keys:
                return answers.pop(k)
        return ""

    name = pick(NAME_KEYS)
    if not name:
        first, last = answers.pop("first_name", ""), answers.pop("last_name", "")
        name = (last + first) if re.search(r"[가-힣]", last + first) else " ".join(x for x in (first, last) if x)
    return {"id": str(raw.get("id", "")), "created": raw.get("created_time", ""),
            "ad_id": str(raw.get("ad_id", "")), "ad": raw.get("ad_name", ""), "form_id": str(raw.get("form_id", "")),
            "organic": bool(raw.get("is_organic")), "platform": raw.get("platform", ""),
            "name": name.strip(), "phone": pick(PHONE_KEYS).strip(), "email": pick(EMAIL_KEYS).strip(),
            "answers": answers}


def mask_name(s: str) -> str:
    s = s.strip()
    if len(s) <= 1:
        return "*" if s else ""
    if len(s) == 2:
        return s[0] + "*"
    return s[0] + "*" * (len(s) - 2) + s[-1]


def mask_phone(s: str) -> str:
    d = re.sub(r"\D", "", s)
    return f"***-****-{d[-4:]}" if len(d) >= 4 else ("*" * len(d))


def mask_email(s: str) -> str:
    if "@" not in s:
        return "*" * len(s)
    user, dom = s.split("@", 1)
    return (user[:1] + "***@" + dom) if user else "***@" + dom


def masked(lead: dict) -> str:
    return " · ".join(x for x in (lead["created"][:16].replace("T", " "), mask_name(lead["name"]),
                                  mask_phone(lead["phone"]) if lead["phone"] else "",
                                  mask_email(lead["email"]) if lead["email"] else "") if x)


# ───── 보내기 (보낼 곳은 아직 정하지 않음) ─────
def deliver_count(leads: list[dict], args) -> str:
    return f"신청자 {len(leads)}명 (이름 · 연락처는 보내지 않음)"


def deliver_file(leads: list[dict], args) -> str:
    """내 컴퓨터에서만. metaads-out/ 은 .gitignore 라 저장소에 올라가지 않음."""
    if CI:
        raise RuntimeError("GitHub 실행에서는 신청자 정보를 파일로 남기지 않습니다 (공개 저장소).")
    out = Path(args.out) / "leads"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"leads-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(leads, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return f"신청자 {len(leads)}명을 {path} 에 저장"


DELIVERY = {"count": deliver_count, "file": deliver_file}
# 예정: "mail" (정한 메일 주소로) · "sheet" (광고주별 구글 시트) · "client-mail" (광고주에게 메일)


def cmd_leads(args, api: MetaAds | None = None, now: dt.datetime | None = None) -> int:
    acct = args.account or os.environ.get("META_AD_ACCOUNT_ID", "").strip()
    if not acct:
        summary("❌ 광고 계정 번호가 없습니다. --account 또는 META_AD_ACCOUNT_ID 를 넣어 주세요.")
        return 1
    to = (args.to or os.environ.get("META_LEADS_TO", "") or "count").strip().lower()
    if to not in DELIVERY:
        summary(f"❌ 보낼 곳 '{to}' 은 아직 없습니다. 지금은 {', '.join(DELIVERY)} 만 됩니다.")
        return 1
    since = (now or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(hours=args.hours)
    api = api or MetaAds.from_env()
    try:
        leads = fetch(api, acct, since)
    except MetaAdsError as e:
        hint = e.hint
        if e.code in (10, 200, 270, 275, 100) and "lead" in str(e).lower():
            hint = ("신청자 읽기 권한이 없습니다. 토큰에 leads_retrieval 이 있는지, 토큰 주인이 그 페이지의 "
                    "'잠재 고객 액세스'를 받았는지 확인하세요.")
        summary(f"❌ 신청자 가져오기 실패 (코드 {e.code}) → {hint}")
        return 1
    if not CI and args.show:
        for x in leads:
            print("   " + masked(x))
    try:
        summary(f"✅ 최근 {args.hours}시간: " + DELIVERY[to](leads, args))
    except RuntimeError as e:
        summary(f"❌ {e}")
        return 1
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="잠재고객 양식 광고 신청자 가져오기")
    ap.add_argument("--account", default="")
    ap.add_argument("--hours", type=int, default=24, help="최근 몇 시간 신청자 (기본 24)")
    ap.add_argument("--to", default="", help="보낼 곳: count(개수만, 기본) · file(내 컴퓨터)")
    ap.add_argument("--show", action="store_true", help="내 컴퓨터 화면에 가린 값으로 보여 주기")
    ap.add_argument("--out", default="metaads-out")
    return cmd_leads(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
