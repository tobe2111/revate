/**
 * 메타 상담 신청자 → 광고주별 구글 시트 (Apps Script)
 *
 * 이 코드는 jiwon@ur-team.com 드라이브에 새로 만든 "메타 상담 신청자 관리" 시트의
 * [확장 프로그램] → [Apps Script] 에 붙여넣어 사용합니다. (설정 방법: metaads/LEADS.md)
 *
 * 하는 일
 *  - [광고주] 탭: A 광고 계정 번호 · B 광고주 이름 · C 신청자 시트 주소(자동) · D 메모
 *    여기에 적힌 광고 계정의 신청자를 GitHub 가 가져옵니다.
 *  - 광고주마다 "상담 신청자 · 광고주 이름" 시트를 하나씩 자동으로 만들고(관리 시트와 같은 폴더),
 *    새 신청자를 한 줄씩 쌓습니다. 같은 신청(신청 ID)은 두 번 쌓지 않습니다.
 *  - GitHub 에는 개수만 돌려줍니다. 이름 · 연락처는 시트에만 남습니다.
 *  - 광고주와 시트를 같이 보려면, 그 광고주 시트를 열어 [공유]에서 광고주 메일을 직접 넣으세요.
 */

const TAB_ACCOUNTS = '광고주';
const HEAD = ['받은 시각(KST)', '이름', '전화번호', '이메일', '그 밖의 답', '광고', '신청 ID', '시트에 넣은 시각'];
const COL_ID = 7;   // G 신청 ID

/* ───────────── 처음 한 번만 실행 ───────────── */

/** 처음 한 번 실행: [광고주] 탭을 만들고, 비밀 토큰을 만들어 실행 로그에 보여줍니다. */
function setup() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sh = ss.getSheetByName(TAB_ACCOUNTS);
  if (!sh) {
    sh = ss.insertSheet(TAB_ACCOUNTS, 0);
    sh.getRange(1, 1, 1, 4).setValues([['광고 계정 번호', '광고주 이름', '신청자 시트 주소 (자동)', '메모']]).setFontWeight('bold');
    sh.setFrozenRows(1);
    sh.getRange('A:A').setNumberFormat('@');
  }
  const props = PropertiesService.getScriptProperties();
  let token = props.getProperty('API_TOKEN');
  if (!token) {
    token = Utilities.getUuid().replace(/-/g, '') + Utilities.getUuid().replace(/-/g, '');
    props.setProperty('API_TOKEN', token);
  }
  Logger.log('LEADS_SHEET_TOKEN (GitHub 에 등록할 값): ' + token);
}

/* ───────────── 웹 앱 (GitHub 가 호출) ───────────── */

function doGet(e) {
  return handle_(e, function (p) {
    if (p.action === 'ping') return { ok: true };
    if (p.action === 'accounts') return { ok: true, accounts: accounts_().map(function (a) { return a.id; }) };
    throw new Error('unknown action');
  });
}

function doPost(e) {
  return handle_(e, function (p) {
    const body = JSON.parse((e.postData && e.postData.contents) || '{}');
    const lock = LockService.getScriptLock();
    lock.waitLock(30000);
    try {
      if (p.action === 'append') return append_(String(body.account || ''), body.leads || []);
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
    out.ok = true;
  } catch (err) {
    out = { ok: false, error: String(err && err.message || err) };
  }
  return ContentService.createTextOutput(JSON.stringify(out)).setMimeType(ContentService.MimeType.JSON);
}

/* ───────────── 광고주 목록 · 시트 ───────────── */

function cleanId_(v) {
  return String(v || '').replace(/^act_/, '').replace(/\D/g, '');
}

function accounts_() {
  const sh = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(TAB_ACCOUNTS);
  if (!sh || sh.getLastRow() < 2) return [];
  return sh.getRange(2, 1, sh.getLastRow() - 1, 3).getValues()
    .map(function (r, i) { return { id: cleanId_(r[0]), name: String(r[1] || '').trim(), url: String(r[2] || ''), row: i + 2 }; })
    .filter(function (a) { return a.id; });
}

/** 그 광고주의 신청자 시트 (없으면 만들어 [광고주] 탭 C열에 주소를 적음). */
function leadSheet_(accountId) {
  const acc = accounts_().filter(function (a) { return a.id === accountId; })[0];
  if (!acc) throw new Error('광고주 탭에 없는 광고 계정');
  const m = acc.url.match(/\/d\/([A-Za-z0-9_-]+)/);
  if (m) return SpreadsheetApp.openById(m[1]).getSheets()[0];
  const ss = SpreadsheetApp.create('상담 신청자 · ' + (acc.name || ('광고 계정 ' + acc.id)));
  const here = DriveApp.getFileById(SpreadsheetApp.getActiveSpreadsheet().getId());
  const parents = here.getParents();
  if (parents.hasNext()) DriveApp.getFileById(ss.getId()).moveTo(parents.next());
  const sh = ss.getSheets()[0];
  sh.setName('신청자');
  sh.getRange(1, 1, 1, HEAD.length).setValues([HEAD]).setFontWeight('bold');
  sh.setFrozenRows(1);
  sh.getRange('C:C').setNumberFormat('@');      // 010 앞의 0 이 사라지지 않게
  sh.getRange('G:G').setNumberFormat('@');
  SpreadsheetApp.getActiveSpreadsheet().getSheetByName(TAB_ACCOUNTS).getRange(acc.row, 3).setValue(ss.getUrl());
  return sh;
}

/** 신청자가 적은 글이 수식으로 읽히지 않고 글자 그대로 들어가게 (앞의 ' 는 시트가 '글자'로 보라는 표시, 화면에는 안 보임). */
function plain_(v) {
  const s = String(v || '');
  return /^(\s*[=+\-@]|[\t\r\n])/.test(s) ? "'" + s : s;
}

/** 새 신청자만 쌓고, 개수만 돌려줌. */
function append_(accountId, leads) {
  accountId = cleanId_(accountId);
  const sh = leadSheet_(accountId);
  const last = sh.getLastRow();
  const seen = {};
  if (last > 1) sh.getRange(2, COL_ID, last - 1, 1).getValues().forEach(function (r) { seen[String(r[0])] = true; });
  const now = Utilities.formatDate(new Date(), 'Asia/Seoul', 'yyyy-MM-dd HH:mm');
  const rows = [];
  leads.forEach(function (x) {
    const id = String(x.id || '');
    if (!id || seen[id]) return;
    seen[id] = true;
    rows.push([plain_(x.created), plain_(x.name), plain_(x.phone), plain_(x.email),
               plain_(x.answers), plain_(x.ad), plain_(id), now]);
  });
  if (rows.length) sh.getRange(sh.getLastRow() + 1, 1, rows.length, HEAD.length).setValues(rows);
  return { added: rows.length, skipped: leads.length - rows.length };
}
