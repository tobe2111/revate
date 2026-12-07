/**
 * 유어팀 제휴 제안 메일 — 구글 시트 연결 코드 (Apps Script)
 *
 * 이 코드는 "유어애즈 파트너 풀 (자동 동기화)" 시트의
 * [확장 프로그램] → [Apps Script] 에 붙여넣어 사용합니다.
 *
 * 하는 일
 *  - 매일 보낼 대상(통신판매 · 이메일 있음 · 아직 안 보냄 · 대행사 아님 · 수신거부 아님)을 골라서 알려줌
 *  - 보낸 결과를 "자동발송_로그" 탭과 "발송기록" 탭에 기록
 *  - [제외 업체] 탭(우리 고객사 등)에 적힌 업체명·이메일·도메인은 어떤 명단에서도 보내지 않음
 *  - 수신거부 / 반송된 주소를 "수신거부" 탭에 모아서 다음부터 제외
 *  - 매일 "파워링크 광고주 DB"의 [이메일 있는 업체] 탭을 가장 먼저 보냄(새로 쌓이는 업체도 다음 날 자동 포함)
 *  - 파트너 풀 대상을 다 보내면 "예전 발송 명단" 시트(RESEND_SHEET_ID)에서 이어서 고름
 *
 * 메일을 직접 보내지는 않습니다(발송은 GitHub 에서 구글 워크스페이스 메일 서버로 함).
 */

const TAB_POOL = 'pool';
const TAB_LOG = '자동발송_로그';
const TAB_SENT = '발송기록';
const TAB_SUPPRESS = '수신거부';
const TAB_EXCLUDE = '제외 업체';   // 우리 고객사 등 절대 보내면 안 되는 곳: A 업체명 · B 이메일 또는 도메인 · C 메모

// pool 탭 열 번호 (A=1)
const COL_ID = 1;      // A  ID
const COL_TYPE = 3;    // C  업종
const COL_SUB = 4;     // D  세부업종
const COL_NAME = 5;    // E  업체명
const COL_EMAIL = 8;   // H  이메일
const COL_SENT = 19;   // S  이메일 보냄

const TARGET_SUBTYPE = '통신판매';
const AGENCY_TYPE = '대행사';
const AGENCY_NAME_RE = /마케팅|광고|애드|바이럴|에이전시|대행|브랜딩|퍼포먼스|홍보|미디어|marketing|agency|media/i;
const EMAIL_RE = /^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$/;

// 파트너 풀을 다 쓴 뒤 이어서 보낼 "예전 발송 명단" (회사명,이메일 저장본 DB (발송 완료 유무))
// 첫 탭 A열 업체명, B열 이메일. 이 명단에서 보낸 곳은 로그에 pool ID 대신 "R행번호" 로 기록됨.
const RESEND_SHEET_ID = '1UXRpxDOkq_10uT4_wRLyYCk9nEwCztkGb9AU0dRTaKk';
const RESEND_SKIP_DOMAINS = ['smartstore.naver.com'];   // 실제 메일함이 아닌 주소

// 최우선으로 보낼 "파워링크 광고주 DB (유어팀)" 시트
// PRIORITY_TABS 에 적은 탭을 순서대로 봅니다. 비워 두면([]) 시트의 모든 탭을 왼쪽부터 봅니다.
// 각 탭의 1행 제목으로 열을 찾습니다: "업체명", "이메일…"(이메일 출처 제외), "하단 이메일", "영업 상태…"
// → 탭 이름이나 열 순서가 바뀌어도, 새 탭이 생겨도 그대로 동작합니다. 이메일 열이 없는 탭은 건너뜁니다.
// 로그에는 "P탭이름!행번호" 로 기록됩니다.
const PRIORITY_SHEET_ID = '1DXoQYgXRDpfMzyIVmRYgB3hAFASRY-2tr7lwE7h-rUk';
const PRIORITY_TABS = [];
const PRIORITY_SENT_TAB = '메일 보낸 업체';   // 파워링크 시트에 만드는 발송 현황 탭(대상 고를 때는 건너뜀)
const P_CLOSED_RE = /폐업|휴업/;
// 오타·가짜로 보이는 주소(반송되면 발송 평판이 떨어짐)
const BAD_DOMAIN_RE = /^(naver\.co|nave\.com|naver\.com\.com|hanmail\.netm|site\.co\.kr|untitled\.tld|example\.com)$|\.com\.com$|\.netm$/i;

/* ───────────────────── 처음 한 번만 실행 ───────────────────── */

/** 처음 한 번 실행: 필요한 탭을 만들고, 비밀 토큰을 만들어 실행 로그에 보여줍니다. */
function setup() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  ensureTab_(ss, TAB_LOG, ['발송일시(KST)', 'pool ID', '업체명', '이메일', '결과']);
  ensureTab_(ss, TAB_SUPPRESS, ['이메일', '이유', '등록일시(KST)']);
  const props = PropertiesService.getScriptProperties();
  let token = props.getProperty('API_TOKEN');
  if (!token) {
    token = Utilities.getUuid().replace(/-/g, '') + Utilities.getUuid().replace(/-/g, '');
    props.setProperty('API_TOKEN', token);
  }
  Logger.log('SHEET_API_TOKEN (GitHub 에 등록할 값): ' + token);
}

/** 미리보기: 오늘 보낼 대상 수와 앞 10곳을 실행 로그에 보여줍니다(메일은 안 보냄). */
function preview() {
  const r = computeTargets_(10);
  Logger.log('남은 전체 대상: ' + r.remaining + '곳 (최우선 ' + r.priorityRemaining + ' · 파트너 풀 ' + r.poolRemaining + ' · 예전 명단 ' + r.resendRemaining + ')');
  r.targets.forEach(function (t, i) { Logger.log((i + 1) + '. ' + t.name + ' <' + t.email + '>' + (t.kw ? ' · 키워드: ' + t.kw : '')); });
}

/* ───────────────────── 웹 앱 (GitHub 가 호출) ───────────────────── */

function doGet(e) {
  return handle_(e, function (p) {
    if (p.action === 'ping') return { ok: true };
    if (p.action === 'targets') {
      const limit = Math.max(0, Math.min(2000, parseInt(p.limit, 10) || 0));
      return computeTargets_(limit);
    }
    throw new Error('unknown action');
  });
}

function doPost(e) {
  return handle_(e, function (p) {
    const body = JSON.parse((e.postData && e.postData.contents) || '{}');
    const lock = LockService.getScriptLock();
    lock.waitLock(30000);
    try {
      if (p.action === 'record') return record_(body.rows || []);
      if (p.action === 'suppress') return suppress_(body.items || []);
      throw new Error('unknown action');
    } finally {
      lock.releaseLock();
    }
  });
}

function handle_(e, fn) {
  let out;
  try {
    const p = (e && e.parameter) || {};
    const token = PropertiesService.getScriptProperties().getProperty('API_TOKEN');
    if (!token || p.token !== token) throw new Error('unauthorized');
    out = fn(p);
  } catch (err) {
    out = { ok: false, error: String(err && err.message || err) };
  }
  return ContentService.createTextOutput(JSON.stringify(out)).setMimeType(ContentService.MimeType.JSON);
}

/* ───────────────────── 대상 고르기 ───────────────────── */

function computeTargets_(limit) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const pool = ss.getSheetByName(TAB_POOL);
  const n = pool.getLastRow() - 1;
  if (n <= 0) return { ok: true, targets: [], remaining: 0 };

  const col = function (c) { return pool.getRange(2, c, n, 1).getValues(); };
  const ids = col(COL_ID), types = col(COL_TYPE), subs = col(COL_SUB),
        names = col(COL_NAME), emails = col(COL_EMAIL), sent = col(COL_SENT);

  // 이미 보낸(또는 실패한) ID / 주소
  const doneIds = new Set(), doneEmails = new Set();
  const log = ss.getSheetByName(TAB_LOG);
  if (log && log.getLastRow() > 1) {
    log.getRange(2, 2, log.getLastRow() - 1, 3).getValues().forEach(function (r) {
      if (r[0] !== '') doneIds.add(String(r[0]));
      if (r[2]) doneEmails.add(String(r[2]).trim().toLowerCase());
    });
  }
  // 수신거부 / 반송
  const sup = ss.getSheetByName(TAB_SUPPRESS);
  if (sup && sup.getLastRow() > 1) {
    sup.getRange(2, 1, sup.getLastRow() - 1, 1).getValues().forEach(function (r) {
      if (r[0]) doneEmails.add(String(r[0]).trim().toLowerCase());
    });
  }

  // 우리 고객사 등 제외 업체
  const ex = loadExclusions_(ss);

  // 마케팅 대행사 목록
  const agEmails = new Set(), agNames = new Set();
  for (let i = 0; i < n; i++) {
    if (String(types[i][0]) !== AGENCY_TYPE) continue;
    splitEmails_(emails[i][0]).forEach(function (x) { agEmails.add(x.toLowerCase()); });
    const nn = normName_(names[i][0]);
    if (nn) agNames.add(nn);
  }

  const targets = [];
  const picked = new Set();

  // 1순위: 파워링크 광고주 DB [이메일 있는 업체]
  let priorityRemaining = 0;
  if (PRIORITY_SHEET_ID) {
    const pr = priorityTargets_(limit, doneEmails, picked, agEmails, agNames, ex);
    pr.targets.forEach(function (t) { targets.push(t); });
    priorityRemaining = pr.remaining;
  }

  // 2순위: 파트너 풀
  let remaining = 0;
  for (let i = 0; i < n; i++) {
    if (String(subs[i][0]) !== TARGET_SUBTYPE) continue;
    if (String(sent[i][0]).trim() !== '') continue;
    const id = String(ids[i][0]);
    if (doneIds.has(id)) continue;
    const cands = splitEmails_(emails[i][0]);
    if (!cands.length) continue;
    const name = String(names[i][0]);
    if (AGENCY_NAME_RE.test(name)) continue;
    if (cands.some(function (x) { return agEmails.has(x.toLowerCase()); })) continue;
    if (agNames.has(normName_(name))) continue;
    const pick = cands.filter(function (x) {
      const l = x.toLowerCase();
      return !doneEmails.has(l) && !picked.has(l);
    })[0];
    if (!pick) continue;
    if (isExcluded_(ex, [name], pick)) continue;
    picked.add(pick.toLowerCase());
    remaining++;
    if (targets.length < limit) targets.push({ id: id, name: name, email: pick });
  }

  // 파트너 풀이 모자라면 예전 발송 명단에서 이어서 고름
  let resendRemaining = 0;
  if (targets.length < limit && RESEND_SHEET_ID) {
    const r = resendTargets_(limit - targets.length, doneEmails, picked, ex);
    r.targets.forEach(function (t) { targets.push(t); });
    resendRemaining = r.remaining;
  }
  return { ok: true, targets: targets, remaining: priorityRemaining + remaining + resendRemaining,
           priorityRemaining: priorityRemaining, poolRemaining: remaining, resendRemaining: resendRemaining };
}

function priorityTargets_(limit, doneEmails, picked, agEmails, agNames, ex) {
  const ss = SpreadsheetApp.openById(PRIORITY_SHEET_ID);
  const sheets = PRIORITY_TABS.length
    ? PRIORITY_TABS.map(function (t) { return ss.getSheetByName(t); }).filter(function (x) { return x; })
    : ss.getSheets().filter(function (x) { return x.getName() !== PRIORITY_SENT_TAB; });
  const targets = [];
  let remaining = 0;
  sheets.forEach(function (sh) {
    const n = sh.getLastRow() - 1, w = sh.getLastColumn();
    if (n <= 0 || w <= 0) return;
    const head = sh.getRange(1, 1, 1, w).getValues()[0].map(function (h) { return String(h).trim(); });
    const find = function (test) { for (let c = 0; c < w; c++) if (test(head[c])) return c; return -1; };
    const cName = find(function (h) { return h === '업체명'; });
    const cFooter = find(function (h) { return h.indexOf('하단 이메일') === 0; });
    const cEmail = find(function (h) { return h.indexOf('이메일') === 0 && h.indexOf('출처') < 0; });
    const cStatus = find(function (h) { return h.indexOf('영업 상태') === 0; });
    const cKw = find(function (h) { return h.indexOf('최근 노출 키워드') === 0; });
    const cBiz = find(function (h) { return h === '상호'; });
    if (cName < 0 || (cEmail < 0 && cFooter < 0)) return;   // 이메일 열이 없는 탭(예: 영업 진행)
    const vals = sh.getRange(2, 1, n, w).getValues();
    for (let i = 0; i < n; i++) {
      const row = vals[i];
      const name = String(row[cName] || '').trim();
      if (cStatus >= 0 && P_CLOSED_RE.test(String(row[cStatus] || ''))) continue;
      if (AGENCY_NAME_RE.test(name) || agNames.has(normName_(name))) continue;
      const cands = (cFooter >= 0 ? splitEmails_(row[cFooter]) : [])
        .concat(cEmail >= 0 ? splitEmails_(row[cEmail]) : []);
      if (cands.some(function (x) { return agEmails.has(x.toLowerCase()); })) continue;
      const pick = cands.map(function (x) { return x.toLowerCase(); }).filter(function (l) {
        const d = l.split('@')[1];
        return RESEND_SKIP_DOMAINS.indexOf(d) < 0 && !BAD_DOMAIN_RE.test(d) && !doneEmails.has(l) && !picked.has(l);
      })[0];
      if (!pick) continue;
      if (isExcluded_(ex, [name, cBiz >= 0 ? row[cBiz] : ''], pick)) continue;
      picked.add(pick);
      remaining++;
      if (targets.length < limit) targets.push({ id: 'P' + sh.getName() + '!' + (i + 2), name: name, email: pick,
                                                 kw: cKw >= 0 ? bestKeyword_(row[cKw]) : '' });
    }
  });
  return { targets: targets, remaining: remaining };
}

function resendTargets_(limit, doneEmails, picked, ex) {
  const sh = SpreadsheetApp.openById(RESEND_SHEET_ID).getSheets()[0];
  const n = sh.getLastRow() - 1;
  if (n <= 0) return { targets: [], remaining: 0 };
  const vals = sh.getRange(2, 1, n, 2).getValues();
  const targets = [];
  let remaining = 0;
  for (let i = 0; i < n; i++) {
    const em = String(vals[i][1] || '').trim().toLowerCase();
    if (!EMAIL_RE.test(em)) continue;
    if (RESEND_SKIP_DOMAINS.indexOf(em.split('@')[1]) >= 0) continue;
    if (doneEmails.has(em) || picked.has(em)) continue;
    const name = String(vals[i][0] || '');
    if (AGENCY_NAME_RE.test(name)) continue;
    if (isExcluded_(ex, [name], em)) continue;
    picked.add(em);
    remaining++;
    if (targets.length < limit) targets.push({ id: 'R' + (i + 2), name: name, email: em });
  }
  return { targets: targets, remaining: remaining };
}

/** "이혼변호사(10위), 카페 창업(17위)" → 순위가 가장 높은 키워드 "이혼변호사" */
function bestKeyword_(cell) {
  let best = '', bestRank = 1e9;
  String(cell || '').split(/,\s*/).forEach(function (part) {
    const m = part.trim().match(/^(.+?)\s*\((\d+)위\)$/);
    const kw = (m ? m[1] : part).trim(), rank = m ? parseInt(m[2], 10) : 999;
    if (kw && rank < bestRank) { best = kw; bestRank = rank; }
  });
  return best.length > 1 && best.length <= 20 ? best : '';
}

/** [제외 업체] 탭 읽기. 없으면 만들고 예시를 넣음. */
function loadExclusions_(ss) {
  const sh = ensureTab_(ss, TAB_EXCLUDE, ['업체명 (주식회사·(주)·띄어쓰기 무시하고 똑같은 이름이면 제외)',
                                          '이메일 또는 도메인 (예: abc@naver.com 또는 vision.co.kr)', '메모']);
  if (sh.getLastRow() === 1) sh.getRange(2, 1, 1, 3).setValues([['주식회사 비전', '', '우리 고객사']]);
  const ex = { names: new Set(), emails: new Set(), domains: new Set() };
  if (sh.getLastRow() > 1) {
    sh.getRange(2, 1, sh.getLastRow() - 1, 2).getValues().forEach(function (r) {
      const nn = normName_(r[0]);
      if (nn) ex.names.add(nn.toLowerCase());
      String(r[1] || '').split(/[,;\s]+/).forEach(function (x) {
        x = x.trim().toLowerCase().replace(/^@/, '').replace(/^https?:\/\//, '').replace(/^www\./, '').replace(/\/.*$/, '');
        if (!x) return;
        if (x.indexOf('@') > 0) ex.emails.add(x); else ex.domains.add(x);
      });
    });
  }
  return ex;
}

/** 제외 업체에 해당하면 true. names: 이 업체를 가리키는 이름들(업체명·상호), email: 보낼 주소 */
function isExcluded_(ex, names, email) {
  const em = String(email || '').toLowerCase(), dom = em.split('@')[1] || '';
  if (ex.emails.has(em) || ex.domains.has(dom)) return true;
  return names.some(function (n) { const nn = normName_(n).toLowerCase(); return nn && ex.names.has(nn); });
}

function splitEmails_(cell) {
  return String(cell || '').split(/[,;\s]+/).map(function (x) { return x.trim(); })
    .filter(function (x) { return EMAIL_RE.test(x); });
}

function normName_(s) {
  return String(s || '').replace(/\(주\)|㈜|주식회사|유한회사|\s/g, '');
}

/* ───────────────────── 기록 ───────────────────── */

/** rows: [{ts, id, name, email, result, ok}] */
function record_(rows) {
  if (!rows.length) return { ok: true, written: 0 };
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const log = ensureTab_(ss, TAB_LOG, ['발송일시(KST)', 'pool ID', '업체명', '이메일', '결과']);
  const values = rows.map(function (r) { return [r.ts, String(r.id), r.name, r.email, r.result]; });
  log.getRange(log.getLastRow() + 1, 1, values.length, 5).setValues(values);

  // 파워링크 업체는 파워링크 시트의 [메일 보낸 업체] 탭에도 남김(어느 업체에 보냈는지 바로 보이게)
  const pRows = rows.filter(function (r) { return String(r.id).charAt(0) === 'P'; });
  if (pRows.length && PRIORITY_SHEET_ID) {
    try {
      const pss = SpreadsheetApp.openById(PRIORITY_SHEET_ID);
      const ps = ensureTab_(pss, PRIORITY_SENT_TAB, ['발송일시(KST)', '업체명', '받은 주소', '결과', '키워드', '원래 탭!행']);
      const pv = pRows.map(function (r) {
        const ref = String(r.id).slice(1);
        return [r.ts, r.name, r.email, r.result, r.kw || '', ref];
      });
      ps.getRange(ps.getLastRow() + 1, 1, pv.length, 6).setValues(pv);
    } catch (err) {
      Logger.log('파워링크 시트 기록 실패: ' + err);
    }
  }

  const okEmails = rows.filter(function (r) { return r.ok; }).map(function (r) { return [r.email]; });
  if (okEmails.length) {
    const sent = ss.getSheetByName(TAB_SENT);
    if (sent) {
      const last = Math.max(sent.getLastRow(), 1); // A1 안내문은 그대로 둠
      sent.getRange(last + 1, 1, okEmails.length, 1).setValues(okEmails);
    }
  }
  return { ok: true, written: values.length };
}

/** items: [{email, reason}] — 이미 있는 주소는 건너뜀 */
function suppress_(items) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sh = ensureTab_(ss, TAB_SUPPRESS, ['이메일', '이유', '등록일시(KST)']);
  const have = new Set();
  if (sh.getLastRow() > 1) {
    sh.getRange(2, 1, sh.getLastRow() - 1, 1).getValues().forEach(function (r) {
      have.add(String(r[0]).trim().toLowerCase());
    });
  }
  const now = Utilities.formatDate(new Date(), 'Asia/Seoul', 'yyyy-MM-dd HH:mm');
  const add = [];
  items.forEach(function (it) {
    const em = String(it.email || '').trim().toLowerCase();
    if (!EMAIL_RE.test(em) || have.has(em)) return;
    have.add(em);
    add.push([em, String(it.reason || ''), now]);
  });
  if (add.length) sh.getRange(sh.getLastRow() + 1, 1, add.length, 3).setValues(add);
  return { ok: true, added: add.length };
}

function ensureTab_(ss, name, header) {
  let sh = ss.getSheetByName(name);
  if (!sh) {
    sh = ss.insertSheet(name);
    sh.getRange(1, 1, 1, header.length).setValues([header]);
    sh.setFrozenRows(1);
  }
  return sh;
}

/* ───────────────────── 매일 오전 8시 30분 자동 발송 깨우기 ───────────────────── */
// GitHub 예약 실행은 자주 늦거나 건너뛰어서, 구글 시간 트리거가 매일 오전 8시 30분쯤에 GitHub 발송을 직접 실행합니다.
// 준비: [프로젝트 설정 → 스크립트 속성]에 GITHUB_TOKEN(Actions 읽기·쓰기 권한 토큰)을 넣고, setupDailyTrigger 를 한 번 실행.
// 주말·쉬는 날은 GitHub 쪽(send.py)에서 알아서 건너뜁니다. 하루에 두 번 보내지도 않습니다.

const GH_REPO = 'tobe2111/revate';
const GH_WORKFLOW = 'outreach.yml';
const ALERT_TO = 'urteam.corp@gmail.com';

/** 처음 한 번 실행: 매일 오전 8시 30분(한국시간) 트리거를 만듭니다. 여러 번 실행해도 1개만 남습니다. */
function setupDailyTrigger() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'triggerDailySend') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('triggerDailySend').timeBased().everyDays(1).atHour(8).nearMinute(30)
    .inTimezone('Asia/Seoul').create();
  Logger.log('매일 오전 8시 30분쯤(한국시간) 자동 발송 예약 완료');
  triggerDailySend_(true);
}

/** 매일 오전 8시 30분쯤 자동으로 실행됨 */
function triggerDailySend() { triggerDailySend_(false); }

function triggerDailySend_(checkOnly) {
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) throw new Error('스크립트 속성에 GITHUB_TOKEN 이 없습니다.');
  const base = 'https://api.github.com/repos/' + GH_REPO + '/actions/workflows/' + GH_WORKFLOW;
  const headers = { Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json' };
  if (checkOnly) {
    const r = UrlFetchApp.fetch(base, { headers: headers, muteHttpExceptions: true });
    Logger.log('GitHub 연결 확인: ' + r.getResponseCode() + (r.getResponseCode() === 200 ? ' (정상)' : ' ' + r.getContentText().slice(0, 200)));
    return;
  }
  let code = 0, body = '';
  for (let i = 0; i < 3; i++) {
    const r = UrlFetchApp.fetch(base + '/dispatches', {
      method: 'post', headers: headers, contentType: 'application/json', muteHttpExceptions: true,
      payload: JSON.stringify({ ref: 'main', inputs: { mode: 'auto' } })
    });
    code = r.getResponseCode(); body = r.getContentText();
    if (code === 204) { Logger.log('발송 시작 요청 완료'); return; }
    Utilities.sleep(30000);
  }
  MailApp.sendEmail(ALERT_TO, '[자동발송 시작 실패] GitHub 실행을 깨우지 못했습니다',
    '오늘 오전 제휴 메일 자동 발송을 시작하지 못했습니다.\n응답: ' + code + ' ' + body.slice(0, 300) +
    '\n\nGitHub 토큰이 만료됐거나 권한이 없을 수 있습니다. Actions 화면에서 Run workflow(mode: send)로 직접 실행할 수 있습니다.');
}
