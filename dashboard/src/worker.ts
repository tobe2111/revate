/**
 * 유어팀 광고 리포트 — 고객사 전용 대시보드 + 관리자 페이지 (Cloudflare Worker)
 *
 *  /r/:token                 고객사 대시보드 (비밀 링크, 로그인 없음)
 *  /admin                    관리자 페이지 (ADMIN_TOKEN 으로 로그인)
 *  /api/clients              GET  고객 목록·설정            (관리자)
 *  /api/clients/sync         POST 네이버 고객 목록 반영       (관리자, 매일 자동 실행이 호출)
 *  /api/clients/:id          PUT  설정 저장                  (관리자)
 *  /api/clients/:id/rotate   POST 대시보드 링크 새로 발급      (관리자)
 *  /api/reports/:id          GET/PUT 리포트 조회·저장        (관리자)
 *
 * KV 저장 형태
 *  clients        → { [고객번호]: ClientConf }
 *  report:<번호>  → 최신 리포트 JSON
 */

export interface Env {
  REPORTS: KVNamespace
  ADMIN_TOKEN: string
}

interface ClientConf {
  name: string
  naverName: string
  loginId: string
  email: string
  margin: number
  organic: number
  minClicks: number
  vat: boolean
  enabled: boolean
  token: string
  memo: string
  addedAt: string
  last?: { at: string; cost: number; profit: number; sales: number }
}

const SEC_HEADERS = {
  'X-Robots-Tag': 'noindex, nofollow',
  'Referrer-Policy': 'no-referrer',
  'X-Content-Type-Options': 'nosniff',
  'X-Frame-Options': 'DENY',
}

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json; charset=utf-8', ...SEC_HEADERS } })
const page = (body: string, status = 200) =>
  new Response(body, { status, headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store', ...SEC_HEADERS } })

function newToken(): string {
  const b = new Uint8Array(18)
  crypto.getRandomValues(b)
  return btoa(String.fromCharCode(...b)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

async function safeEqual(a: string, b: string): Promise<boolean> {
  const enc = new TextEncoder()
  const [ha, hb] = await Promise.all([crypto.subtle.digest('SHA-256', enc.encode(a)), crypto.subtle.digest('SHA-256', enc.encode(b))])
  const x = new Uint8Array(ha), y = new Uint8Array(hb)
  let diff = 0
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i]
  return diff === 0 && a.length > 0
}

async function isAdmin(req: Request, env: Env): Promise<boolean> {
  const h = req.headers.get('Authorization') || ''
  const tok = h.startsWith('Bearer ') ? h.slice(7) : ''
  return !!env.ADMIN_TOKEN && env.ADMIN_TOKEN.length >= 12 && (await safeEqual(tok, env.ADMIN_TOKEN))
}

async function loadClients(env: Env): Promise<Record<string, ClientConf>> {
  return ((await env.REPORTS.get('clients', 'json')) as Record<string, ClientConf>) || {}
}
const saveClients = (env: Env, c: Record<string, ClientConf>) => env.REPORTS.put('clients', JSON.stringify(c))

function clampNum(v: unknown, lo: number, hi: number, dflt: number): number {
  const n = Number(v)
  return Number.isFinite(n) && n >= lo && n <= hi ? n : dflt
}

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const url = new URL(req.url)
    const path = url.pathname.replace(/\/+$/, '') || '/'
    const m = req.method

    // ───────── 고객사 대시보드 ─────────
    const r = path.match(/^\/r\/([A-Za-z0-9_-]{16,64})$/)
    if (r && m === 'GET') {
      const clients = await loadClients(env)
      const id = Object.keys(clients).find(k => clients[k].token === r[1])
      if (!id) return page(notFound(), 404)
      const report = await env.REPORTS.get(`report:${id}`, 'json')
      return page(clientPage(clients[id].name, report))
    }
    if (path === '/admin' && m === 'GET') return page(adminPage())
    if (path === '/' && m === 'GET') return page(homePage())

    // ───────── 관리자 API ─────────
    if (path.startsWith('/api/')) {
      if (!(await isAdmin(req, env))) return json({ error: '관리자 비밀번호가 맞지 않습니다.' }, 401)

      if (path === '/api/clients' && m === 'GET') return json({ clients: await loadClients(env) })

      if (path === '/api/clients/sync' && m === 'POST') {
        const body = (await req.json().catch(() => ({}))) as { clients?: { id: string; name?: string; loginId?: string }[] }
        const clients = await loadClients(env)
        let added = 0
        for (const c of body.clients || []) {
          const id = String(c.id || '').replace(/\D/g, '')
          if (!id) continue
          const naverName = String(c.name || c.loginId || id).slice(0, 100)
          if (!clients[id]) {
            clients[id] = {
              name: naverName, naverName, loginId: String(c.loginId || '').slice(0, 100), email: '',
              margin: 25, organic: 0, minClicks: 30, vat: false, enabled: false, token: newToken(),
              memo: '', addedAt: new Date().toISOString(),
            }
            added++
          } else {
            clients[id].naverName = naverName
            clients[id].loginId = String(c.loginId || clients[id].loginId || '').slice(0, 100)
          }
        }
        await saveClients(env, clients)
        return json({ added, clients })
      }

      const cm = path.match(/^\/api\/clients\/(\d+)(\/rotate)?$/)
      if (cm) {
        const clients = await loadClients(env)
        const c = clients[cm[1]]
        if (!c) return json({ error: '없는 고객입니다.' }, 404)
        if (cm[2] && m === 'POST') {
          c.token = newToken()
        } else if (!cm[2] && m === 'PUT') {
          const b = (await req.json().catch(() => ({}))) as Partial<ClientConf>
          if (b.name !== undefined) c.name = String(b.name).trim().slice(0, 100) || c.naverName
          if (b.email !== undefined) c.email = String(b.email).trim().slice(0, 300)
          if (b.memo !== undefined) c.memo = String(b.memo).slice(0, 500)
          if (b.margin !== undefined) c.margin = clampNum(b.margin, 1, 100, c.margin)
          if (b.organic !== undefined) c.organic = clampNum(b.organic, 0, 90, c.organic)
          if (b.minClicks !== undefined) c.minClicks = Math.round(clampNum(b.minClicks, 1, 100000, c.minClicks))
          if (b.vat !== undefined) c.vat = !!b.vat
          if (b.enabled !== undefined) c.enabled = !!b.enabled
        } else return json({ error: '지원하지 않는 요청' }, 405)
        await saveClients(env, clients)
        return json({ client: c })
      }

      const rm = path.match(/^\/api\/reports\/(\d+)$/)
      if (rm) {
        if (m === 'GET') return json({ report: await env.REPORTS.get(`report:${rm[1]}`, 'json') })
        if (m === 'PUT') {
          const text = await req.text()
          if (text.length > 20_000_000) return json({ error: '리포트가 너무 큽니다.' }, 413)
          const report = JSON.parse(text)
          await env.REPORTS.put(`report:${rm[1]}`, text)
          const clients = await loadClients(env)
          if (clients[rm[1]]) {
            const t = report?.totals || {}
            clients[rm[1]].last = { at: report?.generatedAt || new Date().toISOString(), cost: t.cost || 0, profit: t.profit || 0, sales: t.sales || 0 }
            await saveClients(env, clients)
          }
          return json({ ok: true })
        }
      }
      return json({ error: '없는 주소' }, 404)
    }
    return page(notFound(), 404)
  },
}

// ───────────────────────── 화면 ─────────────────────────
const esc = (s: unknown) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]!))
const safeJson = (d: unknown) => JSON.stringify(d).replace(/</g, '\\u003c').replace(/[\u2028\u2029]/g, c => (c === '\u2028' ? '\\u2028' : '\\u2029'))

const HEAD = (title: string) => `<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>${esc(title)}</title>
<script src="https://cdn.tailwindcss.com"></script>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css">
<style>body{font-family:'Pretendard Variable',Pretendard,-apple-system,sans-serif;letter-spacing:-.01em}table{font-variant-numeric:tabular-nums}
.v-증액{background:#dcfce7;color:#166534}.v-유지{background:#e0f2fe;color:#075985}.v-감액{background:#fef3c7;color:#92400e}.v-중단{background:#fee2e2;color:#991b1b}.v-판단{background:#f1f5f9;color:#475569}</style>
</head>`

function homePage(): string {
  return `${HEAD('유어팀 광고 리포트')}<body class="bg-slate-50 min-h-screen flex items-center justify-center p-6">
<div class="text-center"><p class="text-emerald-600 font-bold">유어팀 광고 리포트</p>
<p class="text-slate-500 mt-2 text-sm">담당자에게 받은 전용 링크로 접속해주세요.</p></div></body></html>`
}

function notFound(): string {
  return `${HEAD('페이지를 찾을 수 없습니다')}<body class="bg-slate-50 min-h-screen flex items-center justify-center p-6">
<div class="text-center"><p class="text-lg font-bold text-slate-800">링크가 맞지 않습니다</p>
<p class="text-slate-500 mt-2 text-sm">링크가 바뀌었을 수 있습니다. 담당자에게 새 링크를 요청해주세요.</p></div></body></html>`
}

function clientPage(name: string, report: unknown): string {
  return `${HEAD(name + ' 광고 리포트')}
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<body class="bg-slate-50 text-slate-800"><div class="max-w-6xl mx-auto px-4 py-8 space-y-6" id="app"></div>
<script>const R=${safeJson(report)};const NAME=${safeJson(name)};
${CLIENT_JS}</script></body></html>`
}

const CLIENT_JS = String.raw`
const won=n=>Math.round(n||0).toLocaleString('ko-KR')+'원';
const pct=n=>Math.round((n||0)*100).toLocaleString('ko-KR')+'%';
const esc=t=>{const d=document.createElement('div');d.textContent=t??'';return d.innerHTML};
const app=document.getElementById('app');
const card=(inner,cls='')=>'<div class="bg-white rounded-2xl border border-slate-200/70 shadow-sm p-6 '+cls+'">'+inner+'</div>';
const kpi=(t,v,s,tone='text-slate-900')=>'<div class="bg-white rounded-2xl border border-slate-200/70 shadow-sm p-5"><p class="text-xs font-semibold text-slate-400">'+t+'</p><p class="text-2xl font-bold mt-1 '+tone+'">'+v+'</p><p class="text-xs text-slate-500 mt-1">'+s+'</p></div>';
const badge=v=>'<span class="text-xs font-bold px-2 py-0.5 rounded v-'+v.split(' ')[0]+'">'+esc(v)+'</span>';
if(!R){app.innerHTML=card('<p class="font-bold text-lg">'+esc(NAME)+' 님</p><p class="text-slate-500 mt-2">아직 리포트가 준비되지 않았습니다. 내일 아침에 다시 확인해주세요.</p>');}
else{
const t=R.totals,y=R.yesterday||{},p=R.period;
const header='<div class="flex flex-wrap items-end justify-between gap-2"><div><p class="text-sm font-bold text-emerald-600">유어팀 광고 리포트</p><h1 class="text-2xl font-bold text-slate-900 mt-1">'+esc(NAME)+' 님 네이버 광고</h1><p class="text-sm text-slate-400 mt-1">'+esc(p.since)+' ~ '+esc(p.until)+' ('+esc(p.days)+'일) · 마진 '+esc(R.settings.margin)+'% 기준</p></div><p class="text-xs text-slate-400">업데이트 '+esc((R.generatedAt||'').replace('T',' ').slice(0,16))+'</p></div>';
const kpis='<div class="grid grid-cols-2 lg:grid-cols-4 gap-4">'+
 kpi('어제 광고비',won(y.cost),'클릭 '+(y.clk||0).toLocaleString()+'회 · 전환매출 '+won(y.sales))+
 kpi(p.days+'일 광고비',won(t.cost),'클릭 '+t.clk.toLocaleString()+'회 · 클릭당 '+won(t.clk?t.cost/t.clk:0))+
 kpi('네이버 표시 ROAS',pct(t.roas),'전환매출 '+won(t.sales)+' · 손익분기 '+pct(R.breakEvenRoas),'text-amber-600')+
 kpi('광고로 실제 남은 돈',won(t.profit),'손해 중인 광고비 '+won(R.lossCost),t.profit>=0?'text-emerald-600':'text-red-600')+'</div>';
const comment=card('<h2 class="font-bold text-slate-900 mb-3">💡 '+(R.aiComment?'AI 코멘트':'분석 요약')+'</h2><div class="text-sm leading-relaxed text-slate-700 whitespace-pre-line">'+esc(R.aiComment||(R.summary||[]).join('\n'))+'</div>'+(R.saving>0?'<p class="mt-4 text-sm font-semibold text-emerald-700 bg-emerald-50 rounded-lg px-3 py-2">추천대로 조정하면 같은 기간 기준 약 '+won(R.saving)+'의 광고비를 아낄 수 있습니다.</p>':''));
const charts='<div class="grid grid-cols-1 lg:grid-cols-3 gap-6">'+card('<h2 class="font-bold text-slate-900 mb-3">일별 광고비 · 전환매출 · 실제 이익</h2><div class="relative h-64"><canvas id="c1"></canvas></div>','lg:col-span-2')+card('<h2 class="font-bold text-slate-900 mb-3">광고비가 어디로 가나</h2><div class="relative h-64"><canvas id="c2"></canvas></div>')+'</div>';
const camps=(R.campaigns||[]);
const campTable=camps.length?card('<h2 class="font-bold text-slate-900 mb-3">캠페인별</h2><div class="overflow-x-auto"><table class="w-full text-sm"><thead class="text-xs text-slate-500 border-b"><tr><th class="text-left py-2">캠페인</th><th class="text-right px-2">광고비</th><th class="text-right px-2">클릭</th><th class="text-right px-2">ROAS</th><th class="text-right px-2">실제 이익</th><th class="text-left pl-3">판단</th></tr></thead><tbody class="divide-y divide-slate-100">'+camps.map(c=>'<tr><td class="py-2 font-medium">'+esc(c.name)+'</td><td class="text-right px-2">'+won(c.cost)+'</td><td class="text-right px-2">'+c.clk.toLocaleString()+'</td><td class="text-right px-2">'+pct(c.realRoas)+'</td><td class="text-right px-2 font-semibold '+(c.profit>=0?'text-emerald-600':'text-red-600')+'">'+won(c.profit)+'</td><td class="pl-3">'+badge(c.verdict)+'</td></tr>').join('')+'</tbody></table></div>'):'';
const actions=card('<div class="flex flex-wrap items-center justify-between gap-3 mb-3"><h2 class="font-bold text-slate-900">키워드·광고그룹별 추천 조치</h2><div class="flex gap-2 text-sm"><select id="vf" class="border border-slate-200 rounded-lg px-2 py-1.5"><option value="">전체</option><option>증액</option><option>유지</option><option>감액</option><option>중단 검토</option><option>판단 보류</option></select><input id="q" placeholder="검색" class="border border-slate-200 rounded-lg px-2 py-1.5 w-32"></div></div><div class="overflow-x-auto"><table class="w-full text-sm"><thead class="text-xs text-slate-500 border-b"><tr><th class="text-left py-2">이름</th><th class="text-right px-2">광고비</th><th class="text-right px-2">클릭</th><th class="text-right px-2">전환매출</th><th class="text-right px-2">ROAS</th><th class="text-right px-2">실제 이익</th><th class="text-left pl-3">판단 · 할 일</th></tr></thead><tbody id="tb" class="divide-y divide-slate-100"></tbody></table></div><p id="tn" class="text-xs text-slate-400 mt-3"></p>');
const sug=(R.suggestions||[]).length?card('<h2 class="font-bold text-slate-900 mb-1">🔎 새로 추가해볼 만한 키워드</h2><p class="text-xs text-slate-400 mb-3">잘 되는 키워드('+esc((R.hints||[]).join(', '))+')와 연관된 키워드 중 아직 안 쓰는 것 · 월간 검색수 순</p><div class="grid grid-cols-1 sm:grid-cols-2 gap-2">'+R.suggestions.map(s=>'<div class="flex justify-between bg-slate-50 rounded-lg px-3 py-2 text-sm"><span class="font-medium">'+esc(s.keyword)+'</span><span class="text-slate-500">월 '+s.monthly.toLocaleString()+'회'+(s.comp?' · 경쟁 '+esc(s.comp):'')+'</span></div>').join('')+'</div>'):'';
app.innerHTML=header+kpis+comment+charts+campTable+actions+sug+'<p class="text-xs text-slate-400 text-center">광고 설정은 자동으로 바뀌지 않습니다. 추천 조치는 담당자와 상의 후 반영됩니다. · 실제 이익 = 전환매출 × 마진율 − 광고비</p>';
function renderTable(){const v=document.getElementById('vf').value,q=document.getElementById('q').value.trim().toLowerCase();
 const rows=(R.items||[]).filter(i=>(!v||i.verdict===v)&&(!q||(i.name+i.campaign).toLowerCase().includes(q)));
 document.getElementById('tb').innerHTML=rows.map(i=>'<tr class="hover:bg-slate-50"><td class="py-2 pr-3 max-w-xs"><div class="truncate font-medium">'+esc(i.name)+'</div><div class="text-xs text-slate-400 truncate">'+esc(i.campaign)+(i.level==='adgroup'?' · 광고그룹':'')+'</div></td><td class="text-right px-2">'+won(i.cost)+'</td><td class="text-right px-2">'+i.clk.toLocaleString()+'</td><td class="text-right px-2 text-slate-500">'+won(i.sales)+'</td><td class="text-right px-2 font-semibold">'+pct(i.realRoas)+'</td><td class="text-right px-2 font-semibold '+(i.profit>=0?'text-emerald-600':'text-red-600')+'">'+won(i.profit)+'</td><td class="pl-3 whitespace-nowrap">'+badge(i.verdict)+' <span class="text-xs text-slate-500">'+esc(i.action)+'</span>'+(i.note?'<div class="text-xs text-slate-400">'+esc(i.note)+'</div>':'')+'</td></tr>').join('')||'<tr><td colspan="7" class="text-center text-slate-400 py-6">해당 항목이 없습니다</td></tr>';
 document.getElementById('tn').textContent=rows.length.toLocaleString()+'개'+(R.itemCount>(R.items||[]).length?' (전체 '+R.itemCount.toLocaleString()+'개 중 광고비 상위 '+R.items.length+'개)':'');}
document.getElementById('vf').onchange=renderTable;document.getElementById('q').oninput=renderTable;renderTable();
if(window.Chart){const D=R.daily||[];
 new Chart(document.getElementById('c1'),{data:{labels:D.map(d=>d.date.slice(5)),datasets:[{type:'bar',label:'광고비',data:D.map(d=>d.cost),backgroundColor:'#cbd5e1',borderRadius:4},{type:'line',label:'전환매출',data:D.map(d=>d.sales),borderColor:'#f59e0b',tension:.3,pointRadius:2},{type:'line',label:'실제 이익',data:D.map(d=>d.profit),borderColor:'#10b981',tension:.3,pointRadius:2}]},options:{maintainAspectRatio:false,interaction:{mode:'index',intersect:false},plugins:{tooltip:{callbacks:{label:c=>c.dataset.label+': '+won(c.raw)}}},scales:{y:{ticks:{callback:v=>(v/10000).toLocaleString()+'만'}}}}});
 const V=['증액','유지','감액','중단 검토','판단 보류'],C=['#22c55e','#0ea5e9','#f59e0b','#ef4444','#94a3b8'];
 new Chart(document.getElementById('c2'),{type:'doughnut',data:{labels:V,datasets:[{data:V.map(v=>(R.byVerdict[v]||{}).cost||0),backgroundColor:C}]},options:{maintainAspectRatio:false,plugins:{legend:{position:'bottom',labels:{boxWidth:10}},tooltip:{callbacks:{label:c=>c.label+': '+won(c.raw)}}}}});}
}`

function adminPage(): string {
  return `${HEAD('광고 리포트 관리')}<body class="bg-slate-50 text-slate-800">
<div class="max-w-7xl mx-auto px-4 py-8">
 <div id="login" class="max-w-sm mx-auto bg-white rounded-2xl border p-6 mt-20 hidden">
  <p class="font-bold text-lg">관리자 로그인</p>
  <input id="pw" type="password" placeholder="관리자 비밀번호" class="mt-4 w-full border border-slate-200 rounded-lg px-3 py-2">
  <button id="loginBtn" class="mt-3 w-full bg-emerald-600 text-white font-semibold rounded-lg py-2">들어가기</button>
  <p id="loginErr" class="text-sm text-red-600 mt-2"></p>
 </div>
 <div id="main" class="hidden">
  <div class="flex flex-wrap items-center justify-between gap-3 mb-6">
   <div><p class="text-sm font-bold text-emerald-600">유어팀 광고 리포트</p><h1 class="text-2xl font-bold">고객사 관리</h1>
   <p class="text-sm text-slate-400 mt-1">매일 아침 자동 실행이 네이버에서 고객 목록을 가져와 여기에 추가합니다. <b>발송</b>을 켠 고객만 리포트·메일이 나갑니다.</p></div>
   <div class="flex gap-2 text-sm"><input id="search" placeholder="고객 검색" class="border border-slate-200 rounded-lg px-3 py-2 w-40">
   <button id="logout" class="border border-slate-200 rounded-lg px-3 py-2 text-slate-500">로그아웃</button></div>
  </div>
  <div id="stats" class="grid grid-cols-2 md:grid-cols-4 gap-4 mb-6"></div>
  <div class="bg-white rounded-2xl border border-slate-200/70 shadow-sm overflow-x-auto">
   <table class="w-full text-sm"><thead class="text-xs text-slate-500 border-b bg-slate-50"><tr>
    <th class="text-left p-3">고객사</th><th class="text-left p-3">받을 메일 (쉼표로 여러 개)</th>
    <th class="p-3">마진%</th><th class="p-3">자연구매%</th><th class="p-3">최소클릭</th><th class="p-3">VAT</th>
    <th class="p-3">발송</th><th class="text-right p-3">최근 14일</th><th class="p-3">대시보드</th><th class="p-3"></th></tr></thead>
   <tbody id="rows" class="divide-y divide-slate-100"></tbody></table>
  </div>
  <p class="text-xs text-slate-400 mt-3">· 마진%: 판매가에서 원가·수수료·배송비를 뺀 순이익 비율 · 자연구매%: 광고가 없어도 샀을 구매 비율 · VAT: 광고비에 부가세 10%를 더해 계산</p>
 </div>
</div>
<script>
const won=n=>Math.round(n||0).toLocaleString('ko-KR')+'원';
const esc=t=>{const d=document.createElement('div');d.textContent=t??'';return d.innerHTML};
let TOKEN=null;try{TOKEN=sessionStorage.getItem('adminToken')}catch(e){}
let CL={};
async function api(method,path,body){const r=await fetch(path,{method,headers:{Authorization:'Bearer '+TOKEN,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
 const j=await r.json().catch(()=>({}));if(r.status===401){logout();throw new Error('auth')}if(!r.ok)throw new Error(j.error||r.status);return j}
function logout(){TOKEN=null;try{sessionStorage.removeItem('adminToken')}catch(e){};show()}
async function show(){const ok=!!TOKEN;document.getElementById('login').classList.toggle('hidden',ok);document.getElementById('main').classList.toggle('hidden',!ok);
 if(ok){try{CL=(await api('GET','/api/clients')).clients||{};render()}catch(e){}}}
document.getElementById('loginBtn').onclick=async()=>{TOKEN=document.getElementById('pw').value.trim();
 try{await api('GET','/api/clients');try{sessionStorage.setItem('adminToken',TOKEN)}catch(e){};document.getElementById('loginErr').textContent='';show()}
 catch(e){document.getElementById('loginErr').textContent='비밀번호가 맞지 않습니다.'}};
document.getElementById('pw').onkeydown=e=>{if(e.key==='Enter')document.getElementById('loginBtn').click()};
document.getElementById('logout').onclick=logout;
document.getElementById('search').oninput=render;
function render(){const q=document.getElementById('search').value.trim().toLowerCase();
 const ids=Object.keys(CL).sort((a,b)=>(CL[b].enabled-CL[a].enabled)||((CL[b].last||{}).cost||0)-((CL[a].last||{}).cost||0)||CL[a].name.localeCompare(CL[b].name));
 const vals=Object.values(CL),on=vals.filter(c=>c.enabled);
 const box=(t,v)=>'<div class="bg-white rounded-2xl border border-slate-200/70 p-4"><p class="text-xs text-slate-400 font-semibold">'+t+'</p><p class="text-xl font-bold mt-1">'+v+'</p></div>';
 document.getElementById('stats').innerHTML=box('전체 고객',vals.length+'곳')+box('발송 켜짐',on.length+'곳')+box('발송 고객 14일 광고비',won(on.reduce((a,c)=>a+((c.last||{}).cost||0),0)))+box('발송 고객 14일 실제 이익',won(on.reduce((a,c)=>a+((c.last||{}).profit||0),0)));
 document.getElementById('rows').innerHTML=ids.filter(id=>!q||(CL[id].name+CL[id].loginId+CL[id].naverName+id).toLowerCase().includes(q)).map(id=>{const c=CL[id],L=c.last;
  return '<tr data-id="'+id+'" class="'+(c.enabled?'':'bg-slate-50/60')+'">'+
  '<td class="p-3"><input data-f="name" value="'+esc(c.name)+'" class="font-semibold border border-transparent hover:border-slate-200 rounded px-1 w-40"><div class="text-xs text-slate-400 px-1">'+esc(c.loginId)+' · '+id+'</div></td>'+
  '<td class="p-3"><input data-f="email" value="'+esc(c.email)+'" placeholder="ceo@example.com" class="border border-slate-200 rounded px-2 py-1 w-56"></td>'+
  '<td class="p-3"><input data-f="margin" type="number" value="'+c.margin+'" class="border border-slate-200 rounded px-2 py-1 w-16 text-right"></td>'+
  '<td class="p-3"><input data-f="organic" type="number" value="'+c.organic+'" class="border border-slate-200 rounded px-2 py-1 w-16 text-right"></td>'+
  '<td class="p-3"><input data-f="minClicks" type="number" value="'+c.minClicks+'" class="border border-slate-200 rounded px-2 py-1 w-16 text-right"></td>'+
  '<td class="p-3 text-center"><input data-f="vat" type="checkbox" '+(c.vat?'checked':'')+'></td>'+
  '<td class="p-3 text-center"><input data-f="enabled" type="checkbox" class="w-5 h-5 accent-emerald-600" '+(c.enabled?'checked':'')+'></td>'+
  '<td class="p-3 text-right whitespace-nowrap">'+(L?won(L.cost)+'<div class="text-xs '+(L.profit>=0?'text-emerald-600':'text-red-600')+'">이익 '+won(L.profit)+'</div><div class="text-xs text-slate-400">'+esc(L.at.slice(5,16).replace('T',' '))+'</div>':'<span class="text-xs text-slate-400">아직 없음</span>')+'</td>'+
  '<td class="p-3 whitespace-nowrap text-center"><a target="_blank" rel="noopener" href="/r/'+esc(c.token)+'" class="text-emerald-700 text-xs font-semibold">열기</a> · <button data-act="copy" class="text-xs text-slate-500">복사</button> · <button data-act="rotate" class="text-xs text-slate-400">새 링크</button></td>'+
  '<td class="p-3"><span data-saved class="text-xs text-emerald-600"></span></td></tr>'}).join('')}
document.getElementById('rows').addEventListener('change',async e=>{const tr=e.target.closest('tr'),f=e.target.dataset.f;if(!tr||!f)return;
 const id=tr.dataset.id,val=e.target.type==='checkbox'?e.target.checked:e.target.value;
 try{const j=await api('PUT','/api/clients/'+id,{[f]:val});CL[id]=j.client;const s=tr.querySelector('[data-saved]');s.textContent='저장됨';setTimeout(()=>s.textContent='',1500);if(f==='enabled')render()}
 catch(err){alert('저장 실패: '+err.message)}});
document.getElementById('rows').addEventListener('click',async e=>{const b=e.target.closest('button');if(!b)return;const id=b.closest('tr').dataset.id;
 if(b.dataset.act==='copy'){try{await navigator.clipboard.writeText(location.origin+'/r/'+CL[id].token);b.textContent='복사됨'}catch(err){prompt('링크',location.origin+'/r/'+CL[id].token)}}
 if(b.dataset.act==='rotate'&&confirm('새 링크를 만들면 예전 링크로는 볼 수 없게 됩니다. 계속할까요?')){CL[id]=(await api('POST','/api/clients/'+id+'/rotate')).client;render()}});
show();
</script></body></html>`
}
