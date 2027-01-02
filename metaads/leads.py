"""잠재고객 양식(상담 신청서) 광고의 신청자 이름 · 연락처 가져오기.

메타 권한: leads_retrieval (그리고 ads_read · pages_show_list · pages_read_engagement · pages_manage_ads ·
            ads_management — 메타가 신청자 읽기에 함께 요구함). 토큰 주인은 그 페이지의 '잠재 고객 액세스' 가 있어야 함.

  python metaads/leads.py --account 123                 최근 24시간 신청자 수만 (이름 · 연락처는 안 보임)
  python metaads/leads.py --account 123 --hours 72      최근 72시간
  python metaads/leads.py --to sheet                    광고주별 구글 시트에 새 신청자 쌓기 ([광고주] 탭의 계정 모두)
  python metaads/leads.py --account 123 --to file       내 컴퓨터의 metaads-out/leads/ 에 저장 (GitHub 실행에선 안 됨)

신청자 정보는 개인정보입니다.
  - 이 저장소는 공개라 신청자 정보를 저장소 · 실행 기록 · 결과 파일(Artifacts)에 절대 남기지 않습니다.
  - GitHub 실행(CI)에서는 개수만 적습니다. 화면에 보여 줄 때도 가린 값(김*수 · 010-****-1234)만 씁니다.
  - 받을 곳: 'sheet' = 광고주별 구글 시트 (leads_sheet.gs 웹 앱, LEADS_SHEET_URL · LEADS_SHEET_TOKEN).
    시트 쪽이 같은 신청 ID 를 걸러 주므로 기간을 겹쳐 자주 돌려도 두 번 쌓이지 않습니다.
    'count' = 개수만, 'file' = 내 컴퓨터에만 저장.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from meta_api import LEAD_TYPES, MetaAds, MetaAdsError, account_path   # noqa: E402

CI = bool(os.environ.get("GITHUB_ACTIONS"))
KST = dt.timezone(dt.timedelta(hours=9))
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


def kr_phone(s: str) -> str:
    """+821012345678 → 010-1234-5678 (한국 휴대폰 · 지역번호만, 나머지는 그대로)."""
    d = re.sub(r"\D", "", s)
    if d.startswith("82"):
        d = "0" + d[2:]
    if re.fullmatch(r"01\d{8,9}", d):
        return f"{d[:3]}-{d[3:-4]}-{d[-4:]}"
    if re.fullmatch(r"02\d{7,8}", d):
        return f"02-{d[2:-4]}-{d[-4:]}"
    if re.fullmatch(r"0\d{9,10}", d):
        return f"{d[:3]}-{d[3:-4]}-{d[-4:]}"
    return s.strip()


def kst(t: str) -> str:
    """메타 시각(2026-12-14T09:10:00+0000) → 한국 시각 2026-12-14 18:10."""
    try:
        return dt.datetime.strptime(t, "%Y-%m-%dT%H:%M:%S%z").astimezone(KST).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return t or ""


def plain_cell(v: str) -> str:
    """신청자가 적은 글이 시트에서 수식으로 읽히지 않고 글자 그대로 보이게 (앞에 ' 를 붙이면 시트가 글자로 봄, 화면에는 안 보임)."""
    v = str(v or "")
    return "'" + v if re.match(r"\s*[=+\-@]|[\t\r\n]", v) else v


def sheet_row(lead: dict) -> dict:
    """시트에 보낼 한 줄 (사람이 읽기 좋게)."""
    return {"id": lead["id"], "created": kst(lead["created"]), "name": plain_cell(lead["name"]), "phone": plain_cell(kr_phone(lead["phone"])),
            "email": plain_cell(lead["email"]), "ad": plain_cell(lead["ad"]),
            "answers": plain_cell(" / ".join(f"{k}: {v}" for k, v in lead["answers"].items() if v))}


def masked(lead: dict) -> str:
    return " · ".join(x for x in (lead["created"][:16].replace("T", " "), mask_name(lead["name"]),
                                  mask_phone(lead["phone"]) if lead["phone"] else "",
                                  mask_email(lead["email"]) if lead["email"] else "") if x)


# ───── 보내기 ─────
class Sheet:
    """leads_sheet.gs 웹 앱. 응답에는 개수만 옴 (이름 · 연락처는 시트에만)."""

    def __init__(self, url: str, token: str, opener=None, sleep=time.sleep):
        if not url.startswith("https://") or not token:
            raise RuntimeError("LEADS_SHEET_URL · LEADS_SHEET_TOKEN 이 없습니다. metaads/LEADS.md 의 설정을 따라 넣어 주세요.")
        self.url, self.token, self.opener, self.sleep = url, token, opener, sleep

    @classmethod
    def from_env(cls, env=os.environ, **kw) -> "Sheet":
        return cls(env.get("LEADS_SHEET_URL", "").strip(), env.get("LEADS_SHEET_TOKEN", "").strip(), **kw)

    def _call(self, action: str, body: dict | None = None) -> dict:
        q = urllib.parse.urlencode({"action": action, "token": self.token})
        full = self.url + ("&" if "?" in self.url else "?") + q
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = urllib.request.Request(full, data=data, headers={"Content-Type": "application/json"})
        for attempt in range(3):
            try:
                with (self.opener or urllib.request.urlopen)(req, timeout=120) as r:
                    res = json.loads(r.read().decode())
            except (OSError, ValueError) as e:
                if attempt == 2:
                    raise RuntimeError(f"시트 연결 실패 ({type(e).__name__})") from None
                self.sleep(5 * (attempt + 1))
                continue
            if not res.get("ok"):
                # 시트 쪽 오류 문구엔 개인정보가 없음 (광고주 탭에 없음 · unauthorized 등)
                raise RuntimeError(f"시트 오류: {str(res.get('error', ''))[:100]}")
            return res
        raise RuntimeError("시트 연결 실패")

    def accounts(self) -> list[str]:
        return [str(a) for a in self._call("accounts").get("accounts", []) if str(a).strip()]

    def append(self, account_id: str, leads: list[dict]) -> dict:
        return self._call("append", {"account": account_path(account_id).removeprefix("act_"),
                                     "leads": [sheet_row(x) for x in leads]})


def deliver_count(leads: list[dict], args, account: str) -> str:
    return f"신청자 {len(leads)}명 (이름 · 연락처는 보내지 않음)"


def deliver_file(leads: list[dict], args, account: str) -> str:
    """내 컴퓨터에서만. metaads-out/ 은 .gitignore 라 저장소에 올라가지 않음."""
    if CI:
        raise RuntimeError("GitHub 실행에서는 신청자 정보를 파일로 남기지 않습니다 (공개 저장소).")
    out = Path(args.out) / "leads"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"leads-{account_path(account)}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(leads, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return f"신청자 {len(leads)}명을 {path} 에 저장"


def deliver_sheet(leads: list[dict], args, account: str) -> str:
    if not leads:
        return "새 신청자 없음"
    res = args.sheet.append(account, leads)
    return f"신청자 {len(leads)}명 중 새로 {res.get('added', 0)}명을 광고주 시트에 넣음 (이미 있던 {res.get('skipped', 0)}명 제외)"


DELIVERY = {"count": deliver_count, "file": deliver_file, "sheet": deliver_sheet}


def cmd_leads(args, api: MetaAds | None = None, now: dt.datetime | None = None, sheet: Sheet | None = None) -> int:
    to = (args.to or os.environ.get("META_LEADS_TO", "") or "count").strip().lower()
    if to not in DELIVERY:
        summary(f"❌ 받을 곳 '{to}' 은 없습니다. {', '.join(DELIVERY)} 중 하나를 쓰세요.")
        return 1
    accounts = [args.account] if args.account else []
    if to == "sheet":
        try:
            args.sheet = sheet or Sheet.from_env()
            accounts = accounts or args.sheet.accounts()
        except RuntimeError as e:
            summary(f"❌ {e}")
            return 1
    if not accounts and os.environ.get("META_AD_ACCOUNT_ID", "").strip():
        accounts = [os.environ["META_AD_ACCOUNT_ID"].strip()]
    if not accounts:
        summary("❌ 광고 계정이 없습니다. 시트 [광고주] 탭에 넣거나 --account 를 주세요.")
        return 1
    since = (now or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(hours=args.hours)
    api = api or MetaAds.from_env()
    ok = True
    for n, acct in enumerate(accounts, 1):
        label = f"광고주 {n}" if CI else account_path(acct)      # 공개 기록엔 계정 번호도 안 씀
        try:
            leads = fetch(api, acct, since)
        except MetaAdsError as e:
            hint = e.hint
            if e.code in (10, 200, 270, 275, 100) and "lead" in str(e).lower():
                hint = ("신청자 읽기 권한이 없습니다. 토큰에 leads_retrieval 이 있는지, 토큰 주인이 그 페이지의 "
                        "'잠재 고객 액세스'를 받았는지 확인하세요.")
            summary(f"❌ {label}: 신청자 가져오기 실패 (코드 {e.code}) → {hint}")
            ok = False
            continue
        if not CI and args.show:
            for x in leads:
                print("   " + masked(x))
        try:
            summary(f"✅ {label} · 최근 {args.hours}시간: " + DELIVERY[to](leads, args, acct))
        except RuntimeError as e:
            summary(f"❌ {label}: {e}")
            ok = False
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="잠재고객 양식 광고 신청자 가져오기")
    ap.add_argument("--account", default="")
    ap.add_argument("--hours", type=int, default=24, help="최근 몇 시간 신청자 (기본 24)")
    ap.add_argument("--to", default="", help="받을 곳: count(개수만, 기본) · sheet(광고주별 구글 시트) · file(내 컴퓨터)")
    ap.add_argument("--show", action="store_true", help="내 컴퓨터 화면에 가린 값으로 보여 주기")
    ap.add_argument("--out", default="metaads-out")
    return cmd_leads(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
