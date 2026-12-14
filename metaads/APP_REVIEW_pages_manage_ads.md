# 다음 메타 심사: `pages_manage_ads` (광고 게시물 만들기)

첫 심사(ads_read · ads_management · pages_show_list · pages_read_engagement)가 끝난 뒤 **따로** 신청합니다.
쓰는 코드: `metaads/create_ad.py`, GitHub Actions **메타 광고 만들기 (꺼진 상태로)**.

## 하는 일

광고 문구(제목 · 본문 · 버튼 · 링크)와 이미지 한 장으로 페이지 이름의 광고 게시물을 만들고,
이미 있는 광고세트에 **꺼진(PAUSED) 새 광고**로 넣습니다. 켜는 것은 직원이 광고 관리자에서 직접 합니다.

- 쓰는 메타 호출: `act_<계정>/adimages`(이미지) → `act_<계정>/adcreatives`(페이지 이름 게시물, `object_story_spec`) → `act_<계정>/ads`(status=PAUSED)
- 그 광고 계정이 광고를 내는 페이지(`promote_pages`)에만, 그 계정의 광고세트에만 만듭니다.
- 페이지 담벼락에 공개 글을 올리지 않습니다(광고 전용 게시물).

## 함께 고칠 것: ads_management 설명

첫 심사의 ads_management 설명에는 "It never creates ads"가 들어 있습니다.
이 기능을 신청할 때 ads_management 설명도 아래처럼 바꿔 같이 올립니다(그대로 두면 설명과 앱 동작이 달라짐).

```
...The app also creates new ads, always in the PAUSED state, from ad copy and one image that a UR-TEAM
staff member enters, inside an ad set that already exists in the client's ad account. It never creates
campaigns or ad sets and never turns a new ad on; a person reviews and activates it in Ads Manager.
```

## pages_manage_ads 칸에 붙여넣기 (English)

```
UR-TEAM is a Korean advertising agency. Client businesses share their ad accounts and Facebook Pages
with UR-TEAM's business portfolio through Business Manager partner access.

We use pages_manage_ads for one purpose: to create the ad post (ad creative with object_story_spec)
that runs under the client's Page when a UR-TEAM staff member prepares a new ad. The staff member
enters a headline, primary text, a call-to-action button, a landing URL and one image. The app uploads
the image to the client's ad account, creates the Page ad creative, and adds a new ad in the PAUSED
state to an ad set that already exists. Nothing is published on the Page timeline, and the ad does not
run until a person reviews and activates it in Ads Manager.

The app only uses Pages that the ad account already promotes (promote_pages) and only ad sets that
belong to that ad account. It does not read or reply to Page posts, comments or messages.
```

**한국어 (뜻 확인용)**

> 고객사가 비즈니스 관리자에서 광고 계정과 페이지를 유어팀에 맡긴 경우, 직원이 넣은 제목 · 본문 · 버튼 · 링크 ·
> 이미지로 그 페이지 이름의 광고 게시물을 만들고, 이미 있는 광고세트에 꺼진 새 광고로 넣는 데만 씁니다.
> 페이지에 공개 글을 올리지 않고, 사람이 광고 관리자에서 확인하고 켜기 전에는 광고가 나가지 않습니다.

## 화면 녹화 순서 (약 90초, 연습용 샌드박스 계정)

미리 할 것: 샌드박스 광고 계정에 광고세트 1개, 그 계정에서 광고할 수 있는 페이지 1개.
토큰은 `ads_management` · `pages_manage_ads` · `pages_show_list` · `pages_read_engagement` 를 체크해 새로 받습니다.

1. (10초) 첫 화면 자막: "UR-TEAM staff create a paused ad for a client Page."
2. (15초) GitHub Actions → **메타 광고 만들기 (꺼진 상태로)** → Run workflow. 광고세트 · 페이지 번호, 링크, 제목, 본문, 이미지 주소를 넣고 확인 칸은 **비운 채** 실행 → "미리보기: 확인 끝" 화면.
3. (15초) 같은 입력으로 확인 칸에 `만들기` 를 넣고 실행 → "꺼진 상태의 새 광고를 만들었습니다".
4. (25초) 메타 광고 관리자 → 그 광고세트 → 새 광고가 **꺼짐**으로 있는 것, 미리보기에서 페이지 이름 · 문구 · 이미지가 보이는 것.
5. (15초) 페이지 타임라인에는 새 글이 없다는 것.
6. (10초) 마지막 자막: "The ad stays paused until a person activates it in Ads Manager."

설명란: "Sandbox ad account; ads in sandbox accounts never deliver."

## API 호출 기록

심사 화면이 `pages_manage_ads` 호출 1회를 요구하면, 위 3번을 한 번 실행하면 쌓입니다.
