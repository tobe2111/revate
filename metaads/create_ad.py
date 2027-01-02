"""광고 문구 · 이미지로 페이지 광고 게시물을 만들고, '꺼진(PAUSED)' 새 광고로 올리기.

메타 권한: pages_manage_ads (페이지 이름으로 광고 게시물 만들기) · ads_management (이미지 · 광고 만들기)

  python metaads/create_ad.py --account 123 --adset 456 --page 789 \\
      --link https://example.com --headline "제목" --message "본문" --image 사진.jpg          # 미리보기만
  python metaads/create_ad.py ... --yes                                                     # 실제로 만들기 (꺼진 상태)
  python metaads/create_ad.py undo --log metaads-out/created-....json                        # 만든 광고 지우기

안전장치
  - 새 광고는 언제나 꺼진 상태(PAUSED)로 만듦. 켜는 것은 사람이 광고 관리자에서 직접 함
  - 이미 있는 광고세트에만 넣음. 캠페인 · 광고세트 · 타기팅 · 예산은 만들거나 고치지 않음
  - 그 광고 계정이 광고를 내는 페이지(promote_pages)로만 게시물을 만듦
  - 링크는 https 만, 문구 길이 · 이미지 크기 · 형식 검사
  - --yes 가 없으면 아무것도 만들지 않고 보낼 내용만 보여 줌
  - 만든 것(이미지 · 게시물 · 광고 번호)을 기록해 undo 로 지울 수 있음

GitHub 실행 기록은 공개될 수 있어, CI(GITHUB_ACTIONS)에서는 문구 · 번호를 로그에 쓰지 않고 결과만 적습니다.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from meta_api import MetaAds, MetaAdsError, account_path   # noqa: E402

CI = bool(os.environ.get("GITHUB_ACTIONS"))
MAX_IMAGE = 8 * 1024 * 1024                  # 메타 이미지 한도(30MB)보다 작게 — 광고용으론 충분
IMAGE_TYPES = {b"\xff\xd8\xff": "jpg", b"\x89PNG\r\n\x1a\n": "png"}
CTA = ("LEARN_MORE", "SHOP_NOW", "SIGN_UP", "CONTACT_US", "BOOK_NOW", "GET_OFFER", "ORDER_NOW",
       "APPLY_NOW", "DOWNLOAD", "SUBSCRIBE", "GET_QUOTE")
LIMITS = {"headline": 40, "message": 500, "description": 60, "name": 100}


class DraftError(ValueError):
    """사람이 고칠 수 있는 입력 문제 (쉬운 말 메시지)."""


def summary(line: str) -> None:
    print(line, flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n\n")


# ───── 입력 정리 · 검사 ─────
def make_draft(*, adset: str, page: str, link: str, headline: str, message: str, image: str,
               description: str = "", cta: str = "LEARN_MORE", name: str = "") -> dict:
    """입력을 검사해 보낼 내용(초안)으로. 문제가 있으면 DraftError."""
    adset, page, link = str(adset or "").strip(), str(page or "").strip(), str(link or "").strip()
    headline, message, description = (headline or "").strip(), (message or "").strip(), (description or "").strip()
    cta = (cta or "LEARN_MORE").strip().upper()
    problems = []
    if not adset.isdigit():
        problems.append("광고세트 번호(--adset)는 숫자여야 합니다.")
    if not page.isdigit():
        problems.append("페이지 번호(--page)는 숫자여야 합니다.")
    u = urllib.parse.urlparse(link)
    if u.scheme != "https" or not u.netloc:
        problems.append("링크(--link)는 https:// 로 시작하는 주소여야 합니다.")
    if not headline:
        problems.append("제목(--headline)이 비어 있습니다.")
    if not message:
        problems.append("본문(--message)이 비어 있습니다.")
    if not (image or "").strip():
        problems.append("이미지(--image, 파일 또는 https 주소)가 없습니다.")
    for key, val in (("headline", headline), ("message", message), ("description", description), ("name", name)):
        if len(val) > LIMITS[key]:
            problems.append(f"{key} 가 너무 깁니다 ({len(val)}자, 최대 {LIMITS[key]}자).")
    if cta not in CTA:
        problems.append(f"버튼 종류(--cta)는 {', '.join(CTA)} 중 하나여야 합니다.")
    if problems:
        raise DraftError(" ".join(problems))
    return {"adset": adset, "page": page, "link": link, "headline": headline, "message": message,
            "description": description, "cta": cta, "image": image.strip(),
            "name": name.strip() or f"{headline[:40]} ({dt.date.today():%m%d})"}


def load_image(src: str, opener=None) -> tuple[bytes, str]:
    """파일 경로 또는 https 주소에서 이미지를 읽어 (바이트, 확장자). jpg · png 만."""
    if src.startswith("http://"):
        raise DraftError("이미지 주소는 https:// 여야 합니다.")
    if src.startswith("https://"):
        req = urllib.request.Request(src, headers={"User-Agent": "urteam-ads/1.0"})
        with (opener or urllib.request.urlopen)(req, timeout=60) as r:
            data = r.read(MAX_IMAGE + 1)
    else:
        p = Path(src)
        if not p.is_file():
            raise DraftError("이미지 파일을 찾을 수 없습니다.")
        data = p.read_bytes()[:MAX_IMAGE + 1]
    if len(data) > MAX_IMAGE:
        raise DraftError(f"이미지가 너무 큽니다 (최대 {MAX_IMAGE // 1024 // 1024}MB).")
    for magic, ext in IMAGE_TYPES.items():
        if data.startswith(magic):
            return data, ext
    raise DraftError("이미지는 JPG 또는 PNG 만 됩니다.")


# v27 부터 메타가 새 소재에 카탈로그 상품 진열을 스스로 켤 수 있음. 승인받은 모습 그대로 나가도록 끔
NO_AUTO_PRODUCTS = {"creative_features_spec": {"product_extensions": {"enroll_status": "OPT_OUT", "action_metadata": {"type": "MANUAL"}}}}


def story_spec(d: dict, image_hash: str) -> dict:
    """페이지 이름으로 나가는 링크 광고 게시물 (object_story_spec)."""
    link_data = {"link": d["link"], "message": d["message"], "name": d["headline"], "image_hash": image_hash,
                 "call_to_action": {"type": d["cta"], "value": {"link": d["link"]}}}
    if d["description"]:
        link_data["description"] = d["description"]
    return {"page_id": d["page"], "link_data": link_data}


def describe(d: dict) -> list[str]:
    return [f"광고세트 {d['adset']} 에 꺼진 상태로 · 페이지 {d['page']} 이름으로",
            f"광고 이름: {d['name']}", f"제목: {d['headline']}", f"본문: {d['message']}",
            *( [f"설명: {d['description']}"] if d["description"] else [] ),
            f"버튼: {d['cta']} → {d['link']}", f"이미지: {d['image']}"]


# ───── 메타에 만들기 ─────
def promote_page_ids(api: MetaAds, account_id: str) -> set[str]:
    return {str(p.get("id")) for p in api.pages(f"{account_path(account_id)}/promote_pages",
                                                {"fields": "id,name", "limit": 50})}


def check_targets(api: MetaAds, account_id: str, d: dict) -> None:
    """페이지 · 광고세트가 이 광고 계정 것인지 확인 (남의 페이지 · 계정에 만들지 않게)."""
    if d["page"] not in promote_page_ids(api, account_id):
        raise DraftError("이 광고 계정이 광고를 내는 페이지가 아닙니다. 페이지 번호를 확인하세요.")
    s = api.get(d["adset"], {"fields": "id,account_id,name"})
    if str(s.get("account_id", "")).removeprefix("act_") != account_path(account_id).removeprefix("act_"):
        raise DraftError("이 광고세트는 이 광고 계정 것이 아닙니다.")


def create(api: MetaAds, account_id: str, d: dict, image: bytes, ext: str) -> dict:
    """이미지 올리기 → 광고 게시물(소재) 만들기 → 꺼진 광고 만들기. 만든 번호를 돌려줌.
    중간에 실패하면 그때까지 만든 것을 기록에 담아 MetaAdsError 를 다시 던짐."""
    acct = account_path(account_id)
    done: dict = {"account": acct, "adset": d["adset"], "name": d["name"],
                  "time": dt.datetime.now().isoformat(timespec="seconds")}
    try:
        res = api.post(f"{acct}/adimages", {"filename": f"ad.{ext}", "bytes": base64.b64encode(image).decode()})
        images = res.get("images") or {}
        image_hash = next(iter(images.values()), {}).get("hash", "")
        if not image_hash:
            raise MetaAdsError("이미지 올리기 응답에 hash 가 없습니다.")
        done["image_hash"] = image_hash
        cr = api.post(f"{acct}/adcreatives", {"name": d["name"],
                                              "object_story_spec": json.dumps(story_spec(d, image_hash), ensure_ascii=False),
                                              "degrees_of_freedom_spec": json.dumps(NO_AUTO_PRODUCTS)})
        done["creative_id"] = cr["id"]
        ad = api.post(f"{acct}/ads", {"name": d["name"], "adset_id": d["adset"],
                                      "creative": json.dumps({"creative_id": cr["id"]}), "status": "PAUSED"})
        done["ad_id"] = ad["id"]
    except MetaAdsError as e:
        e.partial = done          # type: ignore[attr-defined]
        raise
    return done


def undo(api: MetaAds, log: dict) -> list[str]:
    """create() 로 만든 광고를 지움 (꺼진 상태로 만든 것이라 나간 적 없음).
    소재(광고 게시물)는 광고 계정 보관함에 남지만, 광고가 없으면 아무 데도 나가지 않습니다."""
    out = []
    if log.get("ad_id"):
        try:
            api.post(log["ad_id"], {"status": "DELETED"})
            out.append("만든 광고를 지웠습니다.")
        except MetaAdsError as e:
            out.append(f"광고 지우기 실패 (코드 {e.code}) → {e.hint}")
    return out or ["지울 것이 기록에 없습니다."]


# ───── 실행 ─────
def save_log(done: dict, out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"created-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def cmd_create(args, api: MetaAds | None = None, opener=None) -> int:
    acct = args.account or os.environ.get("META_AD_ACCOUNT_ID", "").strip()
    if not acct:
        summary("❌ 광고 계정 번호가 없습니다. --account 또는 META_AD_ACCOUNT_ID 를 넣어 주세요.")
        return 1
    try:
        d = make_draft(adset=args.adset, page=args.page, link=args.link, headline=args.headline,
                       message=args.message, image=args.image, description=args.description, cta=args.cta,
                       name=args.name)
        image, ext = load_image(d["image"], opener=opener)
    except DraftError as e:
        summary(f"❌ 입력 확인: {e}")
        return 1
    except OSError:
        summary("❌ 이미지를 내려받지 못했습니다. 주소를 확인하세요.")
        return 1
    if not CI:
        for line in describe(d):
            print("   " + line)
    api = api or MetaAds.from_env()
    try:
        check_targets(api, acct, d)
    except DraftError as e:
        summary(f"❌ {e}")
        return 1
    except MetaAdsError as e:
        summary(f"❌ 페이지 · 광고세트 확인 실패 (코드 {e.code}) → {e.hint}")
        return 1
    if not args.yes:
        summary("✅ 미리보기: 입력 · 페이지 · 광고세트 확인 끝. 실제로 만들려면 --yes (GitHub 에선 확인 칸에 '만들기').")
        return 0
    try:
        done = create(api, acct, d, image, ext)
    except MetaAdsError as e:
        part = getattr(e, "partial", {})
        summary(f"❌ 광고 만들기 실패 (코드 {e.code}) → {e.hint}")
        if not CI and len(part) > 4:
            summary(f"   중간까지 만든 것 기록: {save_log(part, Path(args.out))} (undo --log 로 지우기)")
        return 1
    summary("✅ 꺼진 상태의 새 광고를 만들었습니다. 광고 관리자에서 확인하고 직접 켜 주세요.")
    if not CI:
        summary(f"   광고 번호 {done['ad_id']} · 소재 번호 {done['creative_id']}")
        summary(f"   지우기 기록: {save_log(done, Path(args.out))} (create_ad.py undo --log 이 파일)")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["undo"]:
        ap = argparse.ArgumentParser(description="만든 광고 지우기")
        ap.add_argument("--log", required=True)
        a = ap.parse_args(argv[1:])
        for line in undo(MetaAds.from_env(), json.loads(Path(a.log).read_text(encoding="utf-8"))):
            summary("   " + line)
        return 0
    ap = argparse.ArgumentParser(description="광고 문구 · 이미지로 꺼진 새 광고 만들기")
    ap.add_argument("--account", default="")
    ap.add_argument("--adset", default="", help="넣을 광고세트 번호 (이미 있는 것)")
    ap.add_argument("--page", default="", help="광고를 내는 페이스북 페이지 번호")
    ap.add_argument("--link", default="", help="눌렀을 때 갈 주소 (https)")
    ap.add_argument("--headline", default="", help=f"제목 (최대 {LIMITS['headline']}자)")
    ap.add_argument("--message", default="", help=f"본문 (최대 {LIMITS['message']}자)")
    ap.add_argument("--description", default="", help="설명 (선택)")
    ap.add_argument("--image", default="", help="JPG · PNG 파일 경로 또는 https 주소")
    ap.add_argument("--cta", default="LEARN_MORE", help="버튼 종류")
    ap.add_argument("--name", default="", help="광고 이름 (비우면 제목 + 날짜)")
    ap.add_argument("--yes", action="store_true", help="실제로 만들기 (없으면 미리보기)")
    ap.add_argument("--out", default="metaads-out")
    return cmd_create(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
