#!/usr/bin/env node
/**
 * 回归测试：定投复利计算器
 * 运行：node tests/regression.mjs
 * 依赖：playwright（使用系统 Chromium）
 */
import { createRequire } from 'module';
import fs from 'fs';
import path from 'path';
import { fileURLToPath, pathToFileURL } from 'url';

const require = createRequire(import.meta.url);
const { chromium } = require('/root/.codebuddy/skills/skill_2109853040499675136/node_modules/playwright');

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, '..');
const PAGE = pathToFileURL(path.join(ROOT, 'index.html')).href;

const results = [];
let group = '';
function setGroup(g) { group = g; }
function ok(id, name, pass, detail = '') {
  results.push({ group, id, name, pass: !!pass, detail });
  console.log(`${pass ? 'PASS' : 'FAIL'}  ${id}  ${name}${detail ? '  → ' + detail : ''}`);
}
function near(a, b, tol = 0.01) { return Math.abs(a - b) <= tol; }

/* ---------- 独立参考实现 ---------- */
function refCompound(P, rPct, n, t) {
  const r = rPct / 100;
  return P * Math.pow(1 + r / n, n * t);
}
function refEff(rPct, n) { return Math.pow(1 + rPct / 100 / n, n) - 1; }
function refDca(PMT, per, years, rPct, gPct, timing) {
  const r = rPct / 100, g = gPct / 100;
  const i = Math.pow(1 + r, 1 / per) - 1;
  const N = Math.round(years * per);
  let fv = 0, inv = 0;
  for (let k = 0; k < N; k++) {
    const pmt = PMT * Math.pow(1 + g, k);
    fv = timing === 'begin' ? (fv + pmt) * (1 + i) : fv * (1 + i) + pmt;
    inv += pmt;
  }
  return { fv, inv };
}
/* 解析页面显示的金额（支持 万/亿/千分位） */
function parseMoney(s) {
  if (s == null) return NaN;
  const t = String(s).replace(/[,\s]/g, '');
  const m = t.match(/(-?\d+(?:\.\d+)?)(亿|万)?/);
  if (!m) return NaN;
  let v = parseFloat(m[1]);
  if (m[2] === '亿') v *= 1e8;
  if (m[2] === '万') v *= 1e4;
  return v;
}
function parsePct(s) {
  const m = String(s).match(/(-?\d+(?:\.\d+)?)\s*%/);
  return m ? parseFloat(m[1]) / 100 : NaN;
}

/* ---------- 启动 ---------- */
const browser = await chromium.launch({
  executablePath: '/usr/bin/chromium',
  args: ['--no-sandbox', '--disable-dev-shm-usage'],
});
const ctx = await browser.newContext({
  viewport: { width: 390, height: 844 },
  deviceScaleFactor: 2,
  hasTouch: true,
  isMobile: true,
  locale: 'zh-CN',
});
const page = await ctx.newPage();

const consoleErrors = [];
const pageErrors = [];
const requests = [];
page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text()); });
page.on('pageerror', e => pageErrors.push(String(e.message || e)));
// 允许本地数据源服务（localhost:8766），其余外部请求一律记录
page.on('request', r => {
  const u = r.url();
  if (u.startsWith('data:') || u.startsWith('file:')) return;
  if (/^https?:\/\/(localhost|127\.0\.0\.1):8766\//.test(u)) return;
  requests.push(u);
});

await page.goto(PAGE, { waitUntil: 'load' });
await page.waitForTimeout(400);

/* ============ T01 三板块切换 ============ */
setGroup('基础');
{
  const tabs = page.locator('.tab button');
  const cnt = await tabs.count();
  let pass = cnt === 3;
  for (const v of ['home', 'calc', 'check']) {
    await page.click(`.tab button[data-v="${v}"]`);
    const vis = await page.locator(`#v-${v}`).isVisible();
    const others = [];
    for (const o of ['home', 'calc', 'check']) if (o !== v) others.push(await page.locator(`#v-${o}`).isVisible());
    if (!vis || others.some(Boolean)) pass = false;
  }
  await page.click('.tab button[data-v="home"]');
  ok('T01', '三板块 Tab 切换', pass, `tab 数=${cnt}`);
}

/* ============ T02 首页默认数据 ============ */
{
  const blocks = page.locator('#idxTrack .sec');
  const rows = await page.locator('#idxTrack .tbl tbody tr').count();
  // 单日可投已改为统一额度配置卡片（两指数放一起、可编辑）
  const capN = await page.locator('#qcfgBlock input[data-cap="nasdaq"]').inputValue();
  const capS = await page.locator('#qcfgBlock input[data-cap="sp"]').inputValue();
  const oldSum = await page.locator('#idxTrack .sum').count();
  const pass = (await blocks.count()) === 2 && rows === 11 &&
    capN === '845' && capS === '120' && oldSum === 0;
  ok('T02', '首页默认数据 + 统一额度配置卡片', pass,
    `区块=${await blocks.count()} 行=${rows} 纳指可投=${capN} 标普可投=${capS} 旧汇总行=${oldSum}`);
}

/* ============ T03 首页报头移位 / 提示条移除 / 计算器报头移除 ============ */
{
  const tipCnt = await page.locator('#hTip').count();
  const homeMast = page.locator('#v-home .mast-home');
  const h1 = (await homeMast.locator('h1').innerText()).trim();
  const sub = (await homeMast.locator('.sub').innerText()).replace(/\s+/g, ' ').trim();
  // DOM 顺序：heatBlock < mast-home < idx-tabs
  const order = await page.evaluate(() => {
    const heat = document.querySelector('#heatBlock');
    const mast = document.querySelector('#v-home .mast-home');
    const tabs = document.querySelector('.idx-tabs');
    return !!(heat && mast && tabs) &&
      !!(heat.compareDocumentPosition(mast) & Node.DOCUMENT_POSITION_FOLLOWING) &&
      !!(mast.compareDocumentPosition(tabs) & Node.DOCUMENT_POSITION_FOLLOWING);
  });
  // 字号优化：主标题 < 30px，副标题 < 13px
  const h1Size = parseFloat(await homeMast.locator('h1').evaluate(el => getComputedStyle(el).fontSize));
  const subSize = parseFloat(await homeMast.locator('.sub').evaluate(el => getComputedStyle(el).fontSize));
  // 计算器报头已移除，子 Tab 仍存在
  const calcMast = await page.locator('#v-calc .mast').count();
  const calcSeg = await page.locator('#calcSeg').isVisible().catch(() => false);
  const pass = tipCnt === 0 && /额度速览/.test(h1) && /限购明细/.test(sub) && /数据日期/.test(sub) &&
    order && h1Size < 30 && subSize < 13 && calcMast === 0;
  ok('T03', '首页报头移位+提示条移除+计算器报头移除+字号优化', pass,
    `提示条=${tipCnt} 报头顺序=${order} 标题="${h1}"(h1=${h1Size}px) 副标题字号=${subSize}px 计算器报头=${calcMast} 子Tab=${calcSeg}`);
}

/* ============ T04 日期 ============ */
{
  const d = new Date();
  const pad = n => (n < 10 ? '0' : '') + n;
  const today = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const cnt = await page.locator('#hDate').count();
  const b = await page.locator('#hDate2').innerText();
  ok('T04', '日期为当天系统日期，顶部日期行已移除', cnt === 0 && b === today, `顶部日期节点=${cnt} 数据日期=${b}`);
}

/* ============ T04b 指数 Tab 滑动切换 ============ */
{
  const transform0 = await page.locator('#idxTrack').evaluate(el => el.style.transform);
  const h1 = await page.locator('#idxTrack .pane').nth(0).locator('.sec-h .t').innerText();
  // 点击切换到标普
  await page.click('#idxSeg button[data-idx="sp"]');
  await page.waitForTimeout(400);
  const transform1 = await page.locator('#idxTrack').evaluate(el => el.style.transform);
  const selSp = await page.locator('#idxSeg button[data-idx="sp"]').getAttribute('aria-selected');
  // 手势滑回纳指
  await page.evaluate(() => {
    const car = document.getElementById('idxCar');
    const mk = (type, x) => {
      const t = new Touch({ identifier: 1, target: car, clientX: x, clientY: 300 });
      car.dispatchEvent(new TouchEvent(type, { touches: type === 'touchend' ? [] : [t], changedTouches: [t], bubbles: true, cancelable: true }));
    };
    mk('touchstart', 320); mk('touchmove', 120); mk('touchend', 120);
  });
  await page.waitForTimeout(400);
  const transform2 = await page.locator('#idxTrack').evaluate(el => el.style.transform);
  const selNa = await page.locator('#idxSeg button[data-idx="nasdaq"]').getAttribute('aria-selected');
  // 表头不含「近一年」，且指标行已移除
  const thead = await page.locator('#idxTrack .tbl thead').first().innerText();
  const metricsCnt = await page.locator('.metrics').count();
  const pass = /0%|translate3d\(0/.test(transform0) && /-100%/.test(transform1) &&
    selSp === 'true' && /translate3d\(0/.test(transform2) && selNa === 'true' &&
    !/近一年/.test(thead) && metricsCnt === 0 && /纳指100/.test(h1);
  ok('T04b', '纳指/标普 Tab 点击+手势切换；去指标行与近一年列', pass,
    `位移 ${transform0}→${transform1}→${transform2} 表头="${thead.replace(/\s+/g, ' ')}" 指标行=${metricsCnt}`);
}

/* ============ 温度计（渲染/档位文字/独立Tab/精简/降级） ============ */
setGroup('温度计');
{
  // file:// 下不自动 fetch，注入 fixture 后渲染
  const HEAT_FIX = {
    ok: true, ts: '2026-12-17T00:00:00Z', source: 'test',
    data: {
      nasdaq: {key:'nasdaq',name:'纳斯达克100',indexCode:'IXIC',temp:90,score:9,date:'2026-12-16',
        level:'乐观',color:'#D4553F',note:'市场热度过热，情绪高涨，关注热度状态异动。'},
      sp: {key:'sp',name:'标普500',indexCode:'SPX',temp:55,score:5.5,date:'2026-12-16',
        level:'中性',color:'#C8A45C',note:'市场热度中性，情绪平稳。'},
    }
  };
  await page.evaluate((o) => { window.heatLive = o; window.setHeatKey('nasdaq'); }, HEAT_FIX);
  await page.waitForTimeout(120);
  const naTemp = (await page.locator('#heatBlock .g-temp').textContent()).trim();
  const naLevel = (await page.locator('#heatBlock .g-level').textContent()).trim();
  const bands = await page.locator('#heatBlock .g-band').allTextContents();
  const advice = (await page.locator('#heatBlock .heat-advice').textContent()).trim();
  const title = (await page.locator('#heatBlock .heat-hd .t').textContent()).trim();
  const passRender = naTemp === '90' && naLevel === '乐观' &&
    bands.join('|') === '谨慎|中性偏谨慎|中性|中性偏乐观|乐观' &&
    /温度计/.test(title) && !/市场热度/.test(title);
  ok('T-H1', '温度计渲染：温度/档位名/五档弧文字/改名', passRender,
    `温度=${naTemp} 档位=${naLevel} 弧文字=${bands.join('/')} 标题="${title}"`);

  // 抓取时间：数据截至下方显示「更新于」，ISO(UTC) → 本地 HH:MM，不编造
  const updText = (await page.locator('#heatBlock .heat-hd .heat-upd').textContent() || '').trim();
  const dueText = (await page.locator('#heatBlock .heat-hd .heat-date').textContent() || '').trim();
  const passUpd = /^更新于\s*(今天|\d{2}-\d{2})\s+\d{2}:\d{2}$/.test(updText) &&
    /^数据截至\s*2026-12-16/.test(dueText) && !/NaN|undefined|Invalid/.test(updText);
  ok('T-H1b', '抓取时间：数据截至+更新于（本地时间、不编造）', passUpd,
    `日期行="${dueText}" 更新行="${updText}"`);

  // 操作建议：乐观档用截图原文，无旧解读/阈值说明残留
  const passRead = /当前市场情绪高涨，建议积极布局，稳步增持/.test(advice) &&
    !/异动|反转|温度值/.test(advice) && await page.locator('#heatBlock .heat-read, #heatBlock .heat-rules').count() === 0;
  ok('T-H2', '档位操作建议：乐观档用截图原文、无旧解读残留', passRead, `建议="${advice}"`);

  // 精简：无历史曲线/统计/最近异动
  const chartN = await page.locator('#heatBlock .heat-chart, #heatBlock .heat-stat, #heatBlock .heat-ev, #heatBlock .heat-legend').count();
  ok('T-H3', '精简板块：无历史曲线/统计/最近异动/图例', chartN === 0, `残留板块数=${chartN}`);

  // 独立 tab：切标普温度 55、档位中性，不影响首页额度 tab
  await page.click('#heatBlock [data-heat="sp"]');
  await page.waitForTimeout(180);
  const spTemp = (await page.locator('#heatBlock .g-temp').textContent()).trim();
  const spLevel = (await page.locator('#heatBlock .g-level').textContent()).trim();
  const spTabOn = await page.locator('#heatBlock [data-heat="sp"]').getAttribute('aria-selected');
  const idxOn = await page.locator('#idxSeg button.on').getAttribute('data-idx');
  const spAdvice = (await page.locator('#heatBlock .heat-advice').textContent()).trim();
  ok('T-H4', '独立 Tab：标普档位/建议随档位变、不影响额度Tab',
    spTemp === '55' && spLevel === '中性' && spTabOn === 'true' && idxOn === 'nasdaq' &&
    /中性/.test(spAdvice) && !/情绪高涨/.test(spAdvice),
    `标普温度=${spTemp} 档位=${spLevel} 建议="${spAdvice}" 温度tab=${spTabOn} 额度tab=${idxOn}`);
  await page.click('#heatBlock [data-heat="nasdaq"]');
  await page.waitForTimeout(180);

  // 降级：清空数据显示待配置，不编造
  await page.evaluate(() => { window.heatLive = null; window.renderHeat(); });
  await page.waitForTimeout(80);
  const todo = await page.locator('#heatBlock .heat-todo').count();
  const todoTxt = todo ? await page.locator('#heatBlock .heat-todo').innerText() : '';
  ok('T-H5', '温度计降级：无数据显示待配置、不编造', todo === 1 && /待连接|待配置/.test(todoTxt), todoTxt);
  // 恢复
  await page.evaluate((o) => { window.heatLive = o; window.renderHeat(); }, HEAT_FIX);
}

/* ============ 市场情绪（接口实时 / 降级 / 持久化 / 跨天 / 真实服务） ============ */
setGroup('市场情绪');
const MOCK_SENT = [
  {key:"sp",name:"标普500",index:"VIX",value:24.59,change:-0.81,changePct:-3.19,date:"2026-12-16",
   level:"正常",color:"#C8A45C",note:"波动率处于常态区间，市场情绪平稳。",percentile10y:84,percentile3y:92.3,percentile1y:89.3,lowerThan10y:16,
   source:"Yahoo Finance（测试）",desc:"标普500期权反推的波动率。",disclaimer:"仅供参考，不构成投资建议。"},
  {key:"nasdaq",name:"纳指100",index:"VXN",value:32.04,change:0.32,changePct:1.01,date:"2026-12-16",
   level:"恐慌",color:"#D4553F",note:"市场高度紧张，避险情绪主导，波动剧烈。",percentile10y:88.5,percentile3y:95.9,percentile1y:93.3,lowerThan10y:11.5,
   source:"Yahoo Finance（测试）",desc:"纳指100期权反推的波动率。",disclaimer:"仅供参考，不构成投资建议。"}
];
/* T-S1 接口实时数据：标题/当前值/涨跌/档位/色带指针/分位/状态 */
{
  const c = await browser.newContext({ viewport:{width:390,height:844}, deviceScaleFactor:2, hasTouch:true, isMobile:true, locale:'zh-CN' });
  await c.route('**/api/sentiment**', r => r.fulfill({status:200, contentType:'application/json', body:JSON.stringify({ok:true, data:MOCK_SENT, ts:new Date().toISOString()})}));
  const p = await c.newPage();
  const errs=[]; p.on('pageerror', e=>errs.push(e.message));
  await p.goto(PAGE, {waitUntil:'load'});
  await p.waitForTimeout(700);
  const cards = await p.locator('#sentBlock .s-card').count();
  const title = await p.locator('#sentBlock .s-card').nth(0).locator('.s-title').innerText();
  const cur = await p.locator('#sentBlock .s-card').nth(0).locator('.s-cur .v').innerText();
  const judge = await p.locator('#sentBlock .s-card').nth(0).locator('.s-judge .v').innerText();
  const segs = await p.locator('#sentBlock .s-card').nth(0).locator('.s-seg').count();
  const markLeft = await p.locator('#sentBlock .s-card').nth(0).locator('.s-mark').evaluate(el=>parseFloat(el.style.left));
  const pct = await p.locator('#sentBlock .s-card').nth(0).locator('.s-pct').innerText();
  const status = await p.locator('#sentBlock .s-status').nth(0).innerText();
  const pass = cards===2 && /VXN/.test(title) && cur==='32.04' && judge==='恐慌' && segs===5 &&
    markLeft>80 && markLeft<90 && /11.5%/.test(pct) && /实时数据/.test(status) && errs.length===0;
  ok('T-S1', '接口实时数据渲染（当前值/涨跌/档位/五档色带/指针/分位）', pass,
    `卡=${cards} ${title} 值=${cur} 档=${judge} 指针=${markLeft}% 状态=${status} 报错=${errs.length}`);
  await c.close();
}
/* T-S1b 表头日期取两指数中较新者；各卡片标注各自真实数据日（VXN/VIX 上游可能不同步） */
{
  const c = await browser.newContext({ viewport:{width:390,height:844}, locale:'zh-CN' });
  await c.route('**/api/sentiment**', r => r.abort());
  const p = await c.newPage();
  const errs=[]; p.on('pageerror', e=>errs.push(e.message));
  await p.goto(PAGE, {waitUntil:'load'});
  await p.waitForTimeout(200);
  // VXN(纳指)=12-16, VIX(标普)=12-17：表头应取较新的 12-17
  await p.evaluate(() => {
    window.sentLive = {
      nasdaq: {key:'nasdaq',name:'纳指100',index:'VXN',value:30.5,change:0,changePct:0,date:'2026-12-16',level:'恐慌',color:'#D4553F',note:'测试',percentile10y:88,percentile3y:90,percentile1y:91,lowerThan10y:12},
      sp:     {key:'sp',name:'标普500',index:'VIX',value:21.88,change:0,changePct:0,date:'2026-12-17',level:'正常',color:'#C8A45C',note:'测试',percentile10y:84,percentile3y:85,percentile1y:86,lowerThan10y:16}
    };
    window.renderSent();
  });
  const head = await p.locator('#sentBlock .sent-date').innerText();
  const sub0 = await p.locator('#sentBlock .s-card').nth(0).locator('.s-sub').innerText();
  const sub1 = await p.locator('#sentBlock .s-card').nth(1).locator('.s-sub').innerText();
  // 反向 VXN=12-17, VIX=12-16：表头仍应取较新的 12-17
  await p.evaluate(() => {
    window.sentLive.nasdaq.date = '2026-12-17';
    window.sentLive.sp.date = '2026-12-16';
    window.renderSent();
  });
  const headRev = await p.locator('#sentBlock .sent-date').innerText();
  const pass = head==='2026-12-17' && /数据 12-16/.test(sub0) && /数据 12-17/.test(sub1) &&
    headRev==='2026-12-17' && errs.length===0;
  ok('T-S1b', '表头取较新数据日 + 各卡片标注自身数据日', pass,
    `表头=${head}(反向${headRev}) 卡0="${sub0.trim()}" 卡1="${sub1.trim()}" 报错=${errs.length}`);
  await c.close();
}
/* T-S2 接口失败降级：手动填值定档/配色/指针/注解 */
{
  const c = await browser.newContext({ viewport:{width:390,height:844}, deviceScaleFactor:2, hasTouch:true, isMobile:true, locale:'zh-CN' });
  await c.route('**/api/sentiment**', r => r.abort());
  const p = await c.newPage();
  await p.goto(PAGE, {waitUntil:'load'});
  await p.waitForTimeout(300);
  const before = await p.locator('#sentBlock .s-cur .v.todo').count();
  await p.click('#openCfg');
  await p.waitForSelector('#sheet.on');
  await p.locator('#sBody input[data-sent="nasdaq"]').fill('10');
  await p.locator('#sBody input[data-sent="sp"]').fill('35');
  await p.waitForTimeout(150);
  const na = p.locator('#sentBlock .s-card').nth(0), sp = p.locator('#sentBlock .s-card').nth(1);
  const naVal = await na.locator('.s-cur .v').innerText();
  const naLv = await na.locator('.s-judge .v').innerText();
  const naColor = await na.locator('.s-cur .v').evaluate(el=>el.style.color);
  const naMark = await na.locator('.s-mark').evaluate(el=>parseFloat(el.style.left));
  const note = await na.locator('.s-note').innerText();
  const spLv = await sp.locator('.s-judge .v').innerText();
  const status = await na.locator('.s-status').innerText();
  const pass = before===2 && naVal==='10' && naLv==='极度乐观' && /123,\s*135,\s*148/.test(naColor) &&
    naMark>0 && naMark<20 && /历史低位/.test(note) && spLv==='恐慌' && /手动配置/.test(status);
  ok('T-S2', '接口失败降级手动：定档/配色/指针/注解', pass,
    `降级前待配置=${before} 纳指=${naVal}/${naLv}/${naColor}/指针${naMark}% 标普=${spLv} 状态=${status}`);
  await c.close();
}
/* T-S3 手动配置持久化 + 独立键 + 刷新保留 */
{
  const c = await browser.newContext({ viewport:{width:390,height:844}, locale:'zh-CN' });
  await c.route('**/api/sentiment**', r => r.abort());
  const p = await c.newPage();
  await p.goto(PAGE, {waitUntil:'load'});
  await p.click('#openCfg'); await p.waitForSelector('#sheet.on');
  await p.locator('#sBody input[data-sent="nasdaq"]').fill('10');
  await p.locator('#sBody input[data-sent="sp"]').fill('35');
  await p.click('#sDone');
  const store = await p.evaluate(()=>JSON.parse(localStorage.getItem('sentiment_config')||'{}'));
  await p.reload({waitUntil:'load'}); await p.waitForTimeout(250);
  const val = await p.locator('#sentBlock .s-cur .v').nth(0).innerText();
  const pass = store.nasdaq==='10' && store.sp==='35' && val==='10';
  ok('T-S3', '手动配置独立键持久化、刷新保留', pass, `存储=${JSON.stringify(store)} 刷新后=${val}`);
  await c.close();
}
/* T-S4 改情绪不影响额度汇总 */
{
  const sumBefore = await page.locator('#qcfgBlock input[data-cap="nasdaq"]').inputValue();
  await page.click('#openCfg'); await page.waitForSelector('#sheet.on');
  await page.locator('#sBody input[data-sent="nasdaq"]').fill('10');
  await page.waitForTimeout(100);
  await page.click('#sDone');
  const sumAfter = await page.locator('#qcfgBlock input[data-cap="nasdaq"]').inputValue();
  ok('T-S4', '改情绪不影响额度配置', sumBefore===sumAfter, `额度一致=${sumBefore===sumAfter}`);
}
/* T-S5 非法值待配置 + 跨天日期更新（手动降级） */
{
  const c = await browser.newContext({ viewport:{width:390,height:844}, locale:'zh-CN' });
  await c.route('**/api/sentiment**', r => r.abort());
  const p = await c.newPage();
  const errs=[]; p.on('pageerror', e=>errs.push(e.message));
  await p.clock.install({ time:new Date('2026-12-15T10:00:00') });
  await p.goto(PAGE, {waitUntil:'load'});
  await p.evaluate(()=>{ localStorage.setItem('sentiment_config', JSON.stringify({nasdaq:'abc',sp:'-5'})); });
  await p.reload({waitUntil:'load'}); await p.waitForTimeout(250);
  const todos = await p.locator('#sentBlock .s-cur .v.todo').count();
  const marks = await p.locator('#sentBlock .s-mark:not(.todo)').count();
  const date1 = await p.locator('#sentBlock .sent-date').innerText();
  await p.clock.fastForward(26*3600*1000); await p.waitForTimeout(350);
  const date2 = await p.locator('#sentBlock .sent-date').innerText();
  const pass = todos===2 && marks===0 && date1==='2026-12-15' && date2==='2026-12-16' && errs.length===0;
  ok('T-S5', '越界/非数字待配置；跨天日期更新', pass,
    `待配置=${todos} 指针=${marks} 日期 ${date1}→${date2} 报错=${errs.length}`);
  await c.close();
}
/* T-S6 重置清空手动配置 */
{
  await page.click('#openCfg'); await page.waitForSelector('#sheet.on');
  await page.click('#sReset'); await page.waitForTimeout(100);
  await page.click('#sReset'); await page.waitForTimeout(150);
  const store = await page.evaluate(()=>JSON.parse(localStorage.getItem('sentiment_config')||'{}'));
  ok('T-S6', '重置默认清空手动市场情绪', store.nasdaq==='' && store.sp==='', `存储=${JSON.stringify(store)}`);
  await page.click('#sDone'); await page.waitForTimeout(100);
}
/* T-S7 真实数据源服务接口（若服务运行） */
{
  let okSvc = false, detail = '';
  try{
    const resp = await fetch('http://localhost:8766/api/sentiment');
    if(resp.ok){
      const o = await resp.json();
      const arr = o.data||[];
      const valid = arr.length===2 && arr.every(x=>x.index && typeof x.value==='number' && x.percentile10y!=null && x.lowerThan10y!=null && x.source);
      okSvc = valid;
      detail = arr.map(x=>`${x.index}=${x.value}/${x.level}/十年分位${x.percentile10y}`).join(' ');
    }else detail = 'HTTP '+resp.status;
  }catch(e){ detail = '服务未运行：'+e.message; }
  ok('T-S7', '真实数据源接口返回有效结构', okSvc, detail);
}

/* ============ 五维情绪仪表盘 T-D 系列 ============ */
setGroup('五维仪表盘');
/* 夹具直接取真实 data/dashboard.json（五因子结构），保证与线上同构 */
const DASH_FIX = JSON.parse(fs.readFileSync(path.join(ROOT, 'data/dashboard.json'), 'utf8'));
async function dashPage(payload){
  const c = await browser.newContext({viewport:{width:390,height:844}, deviceScaleFactor:2, hasTouch:true, isMobile:true, locale:'zh-CN'});
  await c.route('**/api/sentiment**', r => r.abort());
  await c.route('**/data/dashboard.json**', r => r.abort());
  const p = await c.newPage();
  const errs=[]; p.on('pageerror', e=>errs.push(e.message));
  await p.goto(PAGE, {waitUntil:'load'});
  await p.waitForTimeout(150);
  await p.evaluate(o => { window.dashLive=o; window.renderDashboard(); }, payload);
  return {c, p, errs};
}

/* T-D1 五因子卡渲染齐全 + 每卡完整分档表 + 当前档高亮 */
{
  const {c, p, errs} = await dashPage(DASH_FIX);
  const cards = await p.locator('#dashBlock .dash-factor').count();
  const titles = await p.locator('#dashBlock .dash-factor .df-label').allInnerTexts();
  const bands = await p.locator('#dashBlock .df-band').count();
  const on = await p.locator('#dashBlock .df-band.on').count();
  const pass = cards===5 && /PE 市盈率/.test(titles[0]) && /DD 历史高点回撤/.test(titles[1]) &&
    /恐慌指数/.test(titles[2]) && /FGI/.test(titles[3]) && /MB 市场宽度/.test(titles[4]) &&
    bands>=25 && on===5 && errs.length===0;
  ok('T-D1', '五因子卡齐全（PE/DD/VIX/FGI/MB）+ 每卡分档表 + 当前档高亮', pass,
    `卡=${cards} 标题=${titles.join('/')} 分档行=${bands} 高亮=${on} 报错=${errs.length}`);
  await c.close();
}
/* T-D2 因子权重角标正确（复刻参考图：35/20/15/15/15） */
{
  const {c, p} = await dashPage(DASH_FIX);
  const w = await p.locator('#dashBlock .dash-factor .df-weight').allInnerTexts();
  const pass = /35%/.test(w[0]) && /20%/.test(w[1]) && /15%/.test(w[2]) &&
    /15%/.test(w[3]) && /15%/.test(w[4]);
  ok('T-D2', '五因子权重角标正确（估值35/趋势20/波动15/情绪15/广度15）', pass,
    `角标=${w.join(' | ')}`);
  await c.close();
}
/* T-D3 缺失因子剔除：某因子为 null 时显示"数据缺失" + 倍数区提示 N 项缺失 */
{
  const miss = JSON.parse(JSON.stringify(DASH_FIX));
  miss.data.nasdaq.f4 = null;
  miss.data.nasdaq.missing = ['f4'];
  const {c, p} = await dashPage(miss);
  const cards = await p.locator('#dashBlock .dash-factor').count();
  const missingTxt = await p.locator('#dashBlock .dash-factor').nth(3).innerText();
  const multSub = await p.locator('#dashBlock .dash-mult .sub').innerText();
  const pass = cards===5 && /数据缺失/.test(missingTxt) && /1 项缺失/.test(multSub);
  ok('T-D3', '缺失因子剔除重归一化；该卡显示数据缺失、倍数区标注缺失项', pass,
    `卡=${cards} 缺失卡="${/数据缺失/.test(missingTxt)}" 倍数区="${multSub.replace(/\n/g,' ')}"`);
  await c.close();
}
/* T-D4 连续倍数分段线性插值（新锚点 65→1.5 / 80→2 / 90→2.5 / 100→3） */
{
  const c = await browser.newContext({viewport:{width:390,height:844}});
  const p = await c.newPage();
  await p.goto(PAGE, {waitUntil:'load'});
  const r = await p.evaluate(() => ({
    lo: window.multOf(0), p10: window.multOf(10), p40: window.multOf(40),
    p65: window.multOf(65), p80: window.multOf(80), p90: window.multOf(90), hi: window.multOf(100),
    between: window.multOf(72.5)
  }));
  const pass = r.lo===0.3 && r.p10===0.3 && r.p40===1 && r.p65===1.5 && r.p80===2 &&
    r.p90===2.5 && r.hi===3 && near(r.between, 1.75, 0.001);
  ok('T-D4', '连续倍数分段线性插值（65/80/90/40/10 边界+中间值）', pass, JSON.stringify(r));
  await c.close();
}
/* T-D5 止盈提示：exitHint 存在即显示，不存在则隐藏 */
{
  const hot = JSON.parse(JSON.stringify(DASH_FIX));
  hot.data.nasdaq.exitHint = '估值过热，建议分批止盈 / 暂停新增';
  const {c, p} = await dashPage(hot);
  const hint1 = await p.locator('#dashBlock .dash-exit').count();
  const txt = hint1 ? await p.locator('#dashBlock .dash-exit').innerText() : '';
  await p.evaluate(o => { window.dashLive=o; window.renderDashboard(); }, DASH_FIX);
  const hint2 = await p.locator('#dashBlock .dash-exit').count();
  const pass = hint1===1 && /分批止盈/.test(txt) && hint2===0;
  ok('T-D5', '止盈提示仅高估区出现（exitHint 驱动）', pass, `高估区提示=${hint1} 正常区提示=${hint2}`);
  await c.close();
}
/* T-D6 分档当前档高亮：active 索引对应行带 on 与 tone 类 */
{
  const {c, p} = await dashPage(DASH_FIX);
  // 第一因子 active=1（合理偏低/hold），其高亮行应含"合理偏低"且有 tone-hold
  const f1 = p.locator('#dashBlock .dash-factor').nth(0);
  const onTxt = await f1.locator('.df-band.on').innerText();
  const onCls = await f1.locator('.df-band.on').getAttribute('class');
  const onCount = await f1.locator('.df-band.on').count();
  const pass = onCount===1 && /合理偏低/.test(onTxt) && /tone-hold/.test(onCls);
  ok('T-D6', '分档当前档高亮（active 索引命中、tone 类正确）', pass,
    `高亮行="${onTxt.replace(/\n/g,' ')}" class="${onCls}"`);
  await c.close();
}
/* T-D7 报头三标签 + 综合评分区完整（公式/免责/置信度/均线） */
{
  const {c, p} = await dashPage(DASH_FIX);
  const tags = await p.locator('#dashBlock .dh-tag').allInnerTexts();
  const formula = await p.locator('#dashBlock .dash-formula').innerText();
  const note = await p.locator('#dashBlock .dash-note').first().innerText();
  const conf = await p.locator('#dashBlock .fn-conf').innerText();
  const ma = await p.locator('#dashBlock .fn-ma').allInnerTexts();
  const pass = tags.length===3 && /基准/.test(tags[0]) && /US10Y/.test(tags[1]) && /FGI/.test(tags[2]) &&
    /综合评分/.test(formula) && /35%/.test(formula) && /不构成任何投资建议/.test(note) &&
    /信号置信度/.test(conf) && ma.length>=2 && /200D SMA/.test(ma[0]);
  ok('T-D7', '报头三标签 + 综合评分区（公式/免责/置信度/均线）完整', pass,
    `标签=${tags.join('|')} 置信度="${conf.replace(/\n/g,' ')}"`);
  await c.close();
}
/* T-D8 纳指/标普 Tab 独立切换，数据不串、不跟随额度 Tab */
{
  const {c, p} = await dashPage(DASH_FIX);
  const nComp = String(DASH_FIX.data.nasdaq.composite);
  const sComp = String(DASH_FIX.data.sp.composite);
  const before = await p.locator('#dashBlock .fn-big').innerText();
  await p.click('#dashBlock [data-dash="sp"]');
  await p.waitForTimeout(80);
  const after = await p.locator('#dashBlock .fn-big').innerText();
  const spSel = await p.locator('#dashBlock [data-dash="sp"]').getAttribute('aria-selected');
  const idxNasdaq = await p.locator('#idxSeg [data-idx="nasdaq"]').getAttribute('aria-selected');
  const pass = before.indexOf(nComp)>=0 && after.indexOf(sComp)>=0 && spSel==='true' && idxNasdaq==='true';
  ok('T-D8', '纳指/标普 Tab 独立切换、数据不串、不跟随额度 Tab', pass,
    `切换 ${before.trim()}→${after.trim()} 仪表盘sp选中=${spSel} 额度Tab未被带动=${idxNasdaq}`);
  await c.close();
}
/* T-D9 数据缺失/接口失败 → 待连接，不编造、无 console 报错 */
{
  const c = await browser.newContext({viewport:{width:390,height:844}, locale:'zh-CN'});
  await c.route('**/api/sentiment**', r => r.abort());
  await c.route('**/data/dashboard.json**', r => r.abort());
  const p = await c.newPage();
  const errs=[]; p.on('pageerror', e=>errs.push(e.message));
  await p.goto(PAGE, {waitUntil:'load'});
  await p.waitForTimeout(150);
  const todo = await p.locator('#dashBlock .dash-todo').count();
  const txt = todo ? await p.locator('#dashBlock .dash-todo').innerText() : '';
  const pass = todo===1 && /待连接/.test(txt) && errs.length===0;
  ok('T-D9', '数据缺失/接口失败 → 待连接，不编造、无 JS 报错', pass,
    `待连接=${todo} 文案="${txt.replace(/\n/g,' ').slice(0,24)}" 报错=${errs.length}`);
  await c.close();
}
/* T-D10 移动端 375–440px 无横向滚动、Tab 热区≥44px、分档表无溢出 */
{
  const {c, p} = await dashPage(DASH_FIX);
  await p.locator('#dashBlock').scrollIntoViewIfNeeded();
  const m = await p.evaluate(() => {
    const btns = [...document.querySelectorAll('#dashBlock .dash-tabs button')];
    const overflow = [...document.querySelectorAll('#dashBlock .df-band,#dashBlock .fn-band,#dashBlock .dash-mult .num,#dashBlock .dh-title')]
      .filter(x => x.scrollWidth > x.clientWidth + 2).length;
    return {docW:document.documentElement.scrollWidth, winW:window.innerWidth,
      tabH:Math.min(...btns.map(b=>b.getBoundingClientRect().height)), overflow};
  });
  const pass = m.docW<=m.winW+1 && m.tabH>=44 && m.overflow===0;
  ok('T-D10', '移动端无横向滚动、Tab 热区≥44px、分档表无溢出', pass, JSON.stringify(m));
  await c.close();
}
/* T-D11 新增文件纳入 Actions 工作流与 git 数据层（静态核对） */
{
  const wf = fs.readFileSync(path.join(ROOT, '.github/workflows/update-sentiment.yml'), 'utf8');
  const jsonOk = fs.existsSync(path.join(ROOT, 'data/dashboard.json'));
  const scriptOk = fs.existsSync(path.join(ROOT, 'scripts/fetch_dashboard.py'));
  const pass = /fetch_dashboard\.py/.test(wf) && /data\/dashboard\.json/.test(wf) && jsonOk && scriptOk;
  ok('T-D11', '新增文件纳入 Actions 工作流与 git 提交清单', pass,
    `workflow抓取=${/fetch_dashboard\.py/.test(wf)} 纳入add=${/data\/dashboard\.json/.test(wf)} json=${jsonOk} script=${scriptOk}`);
}

/* ============ T05 额度编辑与持久化 ============ */
setGroup('首页配置');
{
  await page.click('#openCfg');
  await page.waitForSelector('#sheet.on');
  const capInput = page.locator('#sBody input[data-cap="nasdaq"]');
  await capInput.fill('320');
  await page.waitForTimeout(120);
  // 首页配置卡片同步（不关闭 sheet 也应即时同步）
  const homeSynced = (await page.locator('#qcfgBlock input[data-cap="nasdaq"]').inputValue()) === '320';
  await page.click('#sDone');
  await page.reload({ waitUntil: 'load' });
  await page.waitForTimeout(300);
  const persisted = (await page.locator('#qcfgBlock input[data-cap="nasdaq"]').inputValue()) === '320';
  ok('T05', '单日可投额度可配置 → 首页同步 → 刷新持久化', homeSynced && persisted,
    `首页同步=${homeSynced} 刷新后=320:${persisted}`);
}

/* ============ T05b 首页额度卡片直接编辑即保存 ============ */
{
  const inp = page.locator('#qcfgBlock input[data-cap="sp"]');
  await inp.fill('999');
  await page.waitForTimeout(120);
  await page.reload({ waitUntil: 'load' });
  await page.waitForTimeout(300);
  const v = await page.locator('#qcfgBlock input[data-cap="sp"]').inputValue();
  const pass = v === '999';
  ok('T05b', '首页额度卡片直接编辑即保存', pass, `刷新后=999:${pass}`);
  // 还原为默认，避免影响后续测试
  await page.click('#openCfg'); await page.waitForSelector('#sheet.on');
  await page.click('#sReset'); await page.waitForTimeout(80);
  await page.click('#sReset'); await page.waitForTimeout(120);
  await page.click('#sDone'); await page.waitForTimeout(80);
}

/* ============ T06 重置默认 ============ */
{
  await page.click('#openCfg');
  await page.waitForSelector('#sheet.on');
  await page.click('#sReset');
  await page.waitForTimeout(100);
  const armed = await page.locator('#sReset').innerText();
  await page.click('#sReset');
  await page.waitForTimeout(150);
  const capN = await page.locator('#qcfgBlock input[data-cap="nasdaq"]').inputValue();
  await page.click('#sDone');
  await page.reload({ waitUntil: 'load' });
  await page.waitForTimeout(300);
  const capN2 = await page.locator('#qcfgBlock input[data-cap="nasdaq"]').inputValue();
  const capS2 = await page.locator('#qcfgBlock input[data-cap="sp"]').inputValue();
  const pass = /确认重置/.test(armed) && capN === '845' && capN2 === '845' && capS2 === '120';
  ok('T06', '重置为默认数据（二次确认，含额度配置）', pass,
    `提示="${armed.trim()}" 纳指=${capN2} 标普=${capS2}`);
}

/* ============ T07 缺失字段 ============ */
{
  await page.click('#openCfg');
  await page.waitForSelector('#sheet.on');
  await page.locator('#sBody .row[data-g="nasdaq"][data-i="0"] input[data-k="fee"]').fill('');
  await page.waitForTimeout(120);
  await page.click('#sDone');
  const firstRow = await page.locator('#idxTrack .tbl tbody tr').first().innerText();
  const hasTodo = /待配置/.test(firstRow);
  const noAutoFill = !/0\.65%/.test(firstRow);
  // 还原
  await page.click('#openCfg');
  await page.locator('#sBody .row[data-g="nasdaq"][data-i="0"] input[data-k="fee"]').fill('0.65%');
  await page.click('#sDone');
  ok('T07', '缺失字段显示「待配置」不自动补数', hasTodo && noAutoFill, `待配置=${hasTodo}`);
}

/* ============ T08 复利增长对比（滑块默认值 + 五方案） ============ */
setGroup('计算器');
await page.click('.tab button[data-v="calc"]');
{
  // 默认值：本金 10 万 / 年限 20 年
  const p = await page.inputValue('#a-p');
  const t = await page.inputValue('#a-t');
  await page.waitForTimeout(100);
  const pv = await page.locator('#a-pv').innerText();
  const tv = await page.locator('#a-tv').innerText();
  const rows = await page.locator('#a-tbody tr').count();
  const topRow = await page.locator('#a-tbody tr').nth(0).innerText();
  const hero = await page.locator('#a-hero-v').innerText();
  const expQQQ = 100000 * Math.pow(1.1425, 20);           // 1,435,900
  const heroNum = parseMoney(hero);
  const pass = p === '100000' && t === '20' && /100,000/.test(pv) && /20/.test(tv) &&
    rows === 5 && /QQQ/.test(topRow) && /14\.25%/.test(topRow) && near(heroNum, expQQQ, 1);
  ok('T08', '复利增长对比：默认10万/20年、五方案、QQQ终值', pass,
    `默认=${p}/${t} 显示=${pv}/${tv} 行=${rows} hero=${hero} 期望≈${expQQQ.toFixed(0)}`);

  // 拖动滑块：本金改为 20 万，QQQ 终值应翻倍
  await page.locator('#a-p').fill('200000');
  await page.dispatchEvent('#a-p', 'input');
  await page.waitForTimeout(100);
  const hero2 = parseMoney(await page.locator('#a-hero-v').innerText());
  const exp2 = 200000 * Math.pow(1.1425, 20);
  ok('T08b', '复利滑块联动：本金翻倍终值翻倍', near(hero2, exp2, 1),
    `hero=${hero2} 期望≈${exp2.toFixed(0)}`);
  await page.locator('#a-p').fill('100000');
  await page.dispatchEvent('#a-p', 'input');

  // 拖动年限滑块：标题年份、hero 与终值应同步更新
  await page.locator('#a-t').fill('30');
  await page.dispatchEvent('#a-t', 'input');
  await page.waitForTimeout(100);
  const yearTitle = await page.locator('#a-cmp-year').innerText();
  const hero30 = parseMoney(await page.locator('#a-hero-v').innerText());
  const exp30 = 100000 * Math.pow(1.1425, 30);
  const yearOk = yearTitle.trim() === '30' && near(hero30, exp30, 1);
  ok('T08c', '复利年限滑块联动：标题年份与终值同步', yearOk,
    `标题年份=${yearTitle} hero=${hero30.toFixed(0)} 期望≈${exp30.toFixed(0)}`);
  await page.locator('#a-t').fill('20');
  await page.dispatchEvent('#a-t', 'input');
}

/* ============ T09 复利滑块极值边界 ============ */
{
  let pass = true; const detail = [];
  const cases = [
    { p: '10000', t: '1' }, { p: '1000000', t: '40' }, { p: '100000', t: '40' },
  ];
  for (const c of cases) {
    await page.locator('#a-p').fill(c.p); await page.dispatchEvent('#a-p', 'input');
    await page.locator('#a-t').fill(c.t); await page.dispatchEvent('#a-t', 'input');
    await page.waitForTimeout(80);
    const hero = await page.locator('#a-hero-v').innerText();
    const rows = await page.locator('#a-tbody tr').count();
    const good = /¥/.test(hero) && !/NaN|Infinity|—/.test(hero) && rows === 5;
    if (!good) pass = false;
    detail.push(`${c.p}/${c.t}:${good ? 'ok' : 'BAD(' + hero + ')'}`);
  }
  ok('T09', '复利滑块极值无 NaN/Infinity（最小/最大本金年限）', pass, detail.join(' '));
  await page.locator('#a-p').fill('100000'); await page.dispatchEvent('#a-p', 'input');
  await page.locator('#a-t').fill('20'); await page.dispatchEvent('#a-t', 'input');
}

/* 定投计划器独立公式：名义月利率逐期递推至达标 */
function refGoal(PMT, annualPct, targetWan){
  const target = targetWan*10000, i = annualPct/100/12;
  let fv=0, inv=0, n=0;
  while(fv<target && n<1200){ fv=fv*(1+i)+PMT; inv+=PMT; n++; }
  return {fv, inv, n, reached:fv>=target};
}
async function setCalcSlider(sel, val){
  await page.locator(sel).fill(String(val));
  await page.dispatchEvent(sel, 'input');
  await page.waitForTimeout(80);
}

/* ============ T10 定投计划器默认值与达成时间 ============ */
{
  await page.click('.seg button[data-sub="b"]');
  await page.waitForTimeout(120);
  // 默认 3000/10%/100万 → 13.4 年、161 期
  const m = await page.inputValue('#b-m'), r = await page.inputValue('#b-r'), tg = await page.inputValue('#b-target');
  const hero = await page.locator('#b-hero-v').innerText();
  const sub = await page.locator('#b-hero-sub').innerText();
  const inv = parseMoney(await page.locator('#b-o2').innerText());
  const exp = refGoal(3000, 10, 100);
  const pass = m === '3000' && r === '10' && tg === '100' &&
    /13\.4/.test(hero) && /161/.test(sub) && near(inv, exp.inv, 1);
  ok('T10', '定投计划器：默认3000/10%/100万→13.4年/161期', pass,
    `默认=${m}/${r}/${tg} hero=${hero} 期=${sub} 累计投入=${inv} 期望=${exp.inv}`);
}

/* ============ T11 定投计划器多组合与独立公式一致 ============ */
{
  let pass = true; const detail = [];
  const combos = [
    { m:1000, r:8, tg:10 }, { m:5000, r:5, tg:50 },
    { m:2000, r:12, tg:100 }, { m:800, r:10, tg:20 },
  ];
  for (const c of combos) {
    await setCalcSlider('#b-m', c.m);
    await setCalcSlider('#b-r', c.r);
    await setCalcSlider('#b-target', c.tg);
    const hero = await page.locator('#b-hero-v').innerText();
    const exp = refGoal(c.m, c.r, c.tg);
    const years = (exp.n/12).toFixed(1);
    const gotInv = parseMoney(await page.locator('#b-o2').innerText());
    const good = exp.reached && new RegExp(years.replace('.','\\.')).test(hero) && near(gotInv, exp.inv, 1);
    if (!good) pass = false;
    detail.push(`${c.m}/${c.r}/${c.tg}:${good ? 'ok' : `BAD hero=${hero} 期望≈${years}年 inv=${gotInv}/${exp.inv}`}`);
  }
  ok('T11', '定投计划器多组合：达成时间与累计投入符合独立公式', pass, detail.join(' '));
  // 恢复默认
  await setCalcSlider('#b-m', 3000); await setCalcSlider('#b-r', 10); await setCalcSlider('#b-target', 100);
}

/* ============ T12 子 Tab 隔离 ============ */
{
  await page.click('.seg button[data-sub="a"]');
  await setCalcSlider('#a-p', 50000);
  await page.click('.seg button[data-sub="b"]');
  await page.waitForTimeout(100);
  const bVisible = await page.locator('#sub-b').isVisible();
  const aHidden = !(await page.locator('#sub-a').isVisible());
  await setCalcSlider('#b-m', 2200);
  await page.click('.seg button[data-sub="a"]');
  await page.waitForTimeout(100);
  const aVal = await page.inputValue('#a-p');
  const bVal = await page.inputValue('#b-m');
  const pass = bVisible && aHidden && aVal === '50000' && bVal === '2200';
  ok('T12', '子 Tab 数据隔离', pass, `A=${aVal} B=${bVal}`);
  await page.evaluate(() => {
    const a = document.getElementById('a-p'), b = document.getElementById('b-m');
    a.value = 100000; a.dispatchEvent(new Event('input', {bubbles:true}));
    b.value = 3000;   b.dispatchEvent(new Event('input', {bubbles:true}));
  });
}

/* ============ T13 打卡 ============ */
setGroup('今日打卡');
await page.click('.tab button[data-v="check"]');
{
  await page.evaluate(() => localStorage.removeItem('checkin_record'));
  await page.reload({ waitUntil: 'load' });
  await page.click('.tab button[data-v="check"]');
  await page.waitForTimeout(200);
  const before = await page.locator('#kBtn').innerText();
  await page.click('#kBtn');
  await page.waitForTimeout(150);
  const after = await page.locator('#kBtn').innerText();
  const disabled = await page.locator('#kBtn').isDisabled();
  const total = await page.locator('#kTotal').innerText();
  const streak = await page.locator('#kStreak').innerText();
  await page.click('#kBtn', { force: true }).catch(() => {});
  await page.waitForTimeout(100);
  const total2 = await page.locator('#kTotal').innerText();
  const pass = /今日打卡/.test(before) && /已打卡/.test(after) && disabled && total === '1' && streak === '1' && total2 === '1';
  ok('T13', '当天仅可打卡一次，计数正确', pass, `按钮=${after} 连续=${streak} 累计=${total}→${total2}`);

  // 连续/断签
  const d = new Date();
  const pad = n => (n < 10 ? '0' : '') + n;
  const f = x => `${x.getFullYear()}-${pad(x.getMonth() + 1)}-${pad(x.getDate())}`;
  const y1 = new Date(d); y1.setDate(d.getDate() - 1);
  const y2 = new Date(d); y2.setDate(d.getDate() - 2);
  const y4 = new Date(d); y4.setDate(d.getDate() - 4);
  await page.evaluate(v => localStorage.setItem('checkin_record', JSON.stringify(v)), [f(y2), f(y1), f(d)]);
  await page.reload({ waitUntil: 'load' });
  await page.click('.tab button[data-v="check"]');
  await page.waitForTimeout(200);
  const s3 = await page.locator('#kStreak').innerText();
  const t3 = await page.locator('#kTotal').innerText();
  // 断签：昨天没打
  await page.evaluate(v => localStorage.setItem('checkin_record', JSON.stringify(v)), [f(y4), f(d)]);
  await page.reload({ waitUntil: 'load' });
  await page.click('.tab button[data-v="check"]');
  await page.waitForTimeout(200);
  const s1 = await page.locator('#kStreak').innerText();
  ok('T13b', '连续天数与断签重置', s3 === '3' && t3 === '3' && s1 === '1', `连续3天=${s3}/${t3} 断签=${s1}`);
}

/* ============ T15 单系列卡片轮播 + 日期 ============ */
{
  const total = await page.evaluate(() => CARDS.length);
  const themeCnt = await page.locator('#themes').count();
  const slides = await page.locator('#track .slide').count();
  const passStruct = total === 9 && slides === 9 && themeCnt === 0;

  // 日期条为当天日期
  const d = new Date();
  const todayCn = d.getFullYear() + ' 年 ' + (d.getMonth()+1) + ' 月 ' + d.getDate() + ' 日';
  const dateTxt = await page.locator('#kCardDate').innerText();
  const passDate = dateTxt.indexOf(todayCn) === 0 && /星期[日一二三四五六]/.test(dateTxt);

  // 每日一张：按当年第几天取模定位
  const dailyOk = await page.evaluate(() => {
    dailyPick();
    const d = new Date();
    const doy = Math.floor((d - new Date(d.getFullYear(), 0, 0)) / 86400000);
    const expected = doy % CARDS.length;
    return cur === expected;
  });

  // 归零到固定位置后验证各切换方式
  await page.evaluate(() => goTo(0, false));
  await page.waitForTimeout(120);
  const idx1 = await page.locator('#kIdx').innerText();

  await page.click('#kNext');
  await page.waitForTimeout(420);
  const idx2 = await page.locator('#kIdx').innerText();
  const dot2 = await page.locator('#dots i.on').count();

  await page.keyboard.press('ArrowRight');
  await page.waitForTimeout(420);
  const idx3 = await page.locator('#kIdx').innerText();
  await page.keyboard.press('ArrowLeft');
  await page.waitForTimeout(420);
  const idx4 = await page.locator('#kIdx').innerText();

  // 触摸滑动
  await page.evaluate(() => {
    const car = document.getElementById('car');
    const mk = (type, x) => {
      const t = new Touch({ identifier: 1, target: car, clientX: x, clientY: 300 });
      car.dispatchEvent(new TouchEvent(type, {
        touches: type === 'touchend' ? [] : [t], changedTouches: [t], bubbles: true, cancelable: true,
      }));
    };
    mk('touchstart', 320); mk('touchmove', 120); mk('touchend', 120);
  });
  await page.waitForTimeout(420);
  const idx5 = await page.locator('#kIdx').innerText();

  // 鼠标拖拽（先回到页首，确保拖拽坐标在视口内）
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(150);
  const box = await page.locator('#car').boundingBox();
  const dragY = Math.min(Math.max(box.y + 150, 30), 800);
  await page.mouse.move(box.x + box.width * 0.8, dragY);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.2, dragY, { steps: 8 });
  await page.mouse.up();
  await page.waitForTimeout(420);
  const idx6 = await page.locator('#kIdx').innerText();

  // 无自动轮播
  const before = await page.locator('#kIdx').innerText();
  await page.waitForTimeout(3200);
  const after = await page.locator('#kIdx').innerText();

  const pass = passStruct && passDate && dailyOk && dot2 === 1 &&
    idx1 === '1 / 9' && idx2 === '2 / 9' && idx3 === '3 / 9' && idx4 === '2 / 9' &&
    idx5 === '3 / 9' && idx6 === '4 / 9' && before === after;
  ok('T15', '单系列 9 张轮播 + 当天日期 + 每日一张（按钮/键盘/触摸/拖拽/无自动）', pass,
    `卡片=${total} 主题tab=${themeCnt} 日期="${dateTxt}" 每日一张=${dailyOk} 序号=${idx1}→${idx2}→${idx3}→${idx4}→${idx5}→${idx6} 自动=${before === after}`);
}

/* ============ T16 分享图片 ============ */
{
  const res = await page.evaluate(async () => {
    const c = curCard();
    if (!c || !c.src) return { err: 'no card' };
    const blob = dataToBlob(c.src);
    const img = new Image();
    const ok = await new Promise(r => { img.onload = () => r(true); img.onerror = () => r(false); img.src = c.src; });
    return { size: blob.size, type: blob.type, w: img.naturalWidth, h: img.naturalHeight, ok, title: c.title };
  });
  await page.click('#kShare');
  await page.waitForTimeout(500);
  const modalOn = await page.locator('#modal.on').count();
  const shareRes = await page.evaluate(() => window.__shareResult || '');
  const srcText = await page.locator('.src').innerText();
  const pass = res.ok && res.size > 40000 && res.w >= 1000 && res.h > res.w && modalOn === 1 &&
    /fallback/.test(shareRes) && /远足复利组合实盘/.test(srcText);
  ok('T16', '分享图片非空、可渲染、降级预览、含署名', pass,
    `size=${(res.size / 1024).toFixed(0)}KB ${res.w}x${res.h} 降级=${shareRes} 署名=${/远足复利组合实盘/.test(srcText)}`);
  await page.click('#mClose');
}

/* ============ T17 卡片缺失 ============ */
{
  const res = await page.evaluate(async () => {
    const img = document.querySelector('#track img');
    const slide = img.parentNode;
    img.dispatchEvent(new Event('error'));
    await new Promise(r => setTimeout(r, 80));
    return { text: slide.innerText, hasImg: !!slide.querySelector('img') };
  });
  const pass = /卡片加载失败/.test(res.text) && !res.hasImg;
  ok('T17', '卡片资源缺失显示占位卡', pass, res.text.replace(/\s+/g, ' '));
  await page.reload({ waitUntil: 'load' });
  await page.click('.tab button[data-v="check"]');
  await page.waitForTimeout(250);
}

/* ============ T14 跨天刷新 ============ */
{
  const page2 = await ctx.newPage();
  const errs2 = [];
  page2.on('pageerror', e => errs2.push(String(e.message || e)));
  await page2.clock.install({ time: new Date('2026-12-15T10:00:00') });
  await page2.goto(PAGE, { waitUntil: 'load' });
  await page2.evaluate(() => localStorage.removeItem('checkin_record'));
  await page2.reload({ waitUntil: 'load' });
  await page2.click('.tab button[data-v="check"]');
  await page2.waitForTimeout(200);
  const d1 = await page2.locator('#kDate').innerText();
  const btn0 = await page2.locator('#kBtn').innerText();
  await page2.click('#kBtn');
  await page2.waitForTimeout(150);
  const btn1 = await page2.locator('#kBtn').innerText();
  await page2.clock.fastForward(26 * 3600 * 1000);
  await page2.waitForTimeout(300);
  const d2 = await page2.locator('#kDate').innerText();
  const btn2 = await page2.locator('#kBtn').innerText();
  const disabled2 = await page2.locator('#kBtn').isDisabled();
  const streak2 = await page2.locator('#kStreak').innerText();
  const pass = d1 === '2026-12-15' && /今日打卡/.test(btn0) && btn1 === '已打卡' && d2 === '2026-12-16' &&
    btn2 === '今日打卡' && !disabled2 && streak2 === '1' && errs2.length === 0;
  ok('T14', '跨天自动刷新日期与打卡状态', pass,
    `${d1}→${d2} 按钮=${btn0}→${btn1}→${btn2} 连续=${streak2}`);
  await page2.close();
}

/* ============ T18 零外部依赖 ============ */
setGroup('整体');
{
  const pass = requests.length === 0 && consoleErrors.length === 0 && pageErrors.length === 0;
  ok('T18', '除本地数据源服务外零外部请求、无报错', pass,
    `外部请求=${requests.length} console.error=${consoleErrors.length} pageerror=${pageErrors.length}`);
}

/* ============ T19 视觉与适配 ============ */
{
  await page.click('.tab button[data-v="home"]');
  await page.waitForTimeout(200);
  const overflow = await page.evaluate(() => ({
    sw: document.documentElement.scrollWidth,
    cw: document.documentElement.clientWidth,
  }));
  const noOverflow = overflow.sw <= overflow.cw + 1;

  const tapSelectors = ['.tab button', '#kBtn', '#kShare', '#kNext', '.seg button', '#openCfg', '#idxSeg button'];
  const tap = await page.evaluate(sel => {
    const out = [];
    for (const s of sel) {
      document.querySelectorAll(s).forEach(el => {
        const r = el.getBoundingClientRect();
        if (r.height > 0 && r.height < 44) out.push(`${s}:${Math.round(r.height)}`);
      });
    }
    return out;
  }, tapSelectors);

  const fontSelectors = ['.tbl th', '.tbl td', '.tbl .n', '.tbl .todo',
    '.qcfg-hint', '.qcfg-row .lbl', '.qcfg-row .unit', '.field label', '.field .unit', '.err', '.res .cell .k', '.res .cell .u', '.chart .lg span',
    '.chart .cap', '.detail th', '.detail td', '.ck .n .k', '.btn-o', '.btn-t', '.src', '.tab button .n',
    '.card-head .date', '.card-head .today', '.sec-h .n', '.sec-h .act', '#kIdx',
    '.s-card .s-sub', '.s-card .s-cur .k', '.s-card .s-judge .k', '.s-card .s-judge .m',
    '.s-card .s-cur .chg', '.s-band .s-labels span', '.s-pct-sub', '.s-status'];
  const fonts = await page.evaluate(sel => {
    const out = [];
    for (const s of sel) {
      document.querySelectorAll(s).forEach(el => {
        const r = el.getBoundingClientRect();
        if (r.height <= 0) return;
        const fs = parseFloat(getComputedStyle(el).fontSize);
        if (fs < 12) out.push(`${s}:${fs}`);
      });
    }
    return out;
  }, fontSelectors);

  const pass = noOverflow && tap.length === 0 && fonts.length === 0;
  ok('T19', '375–390px 无横向滚动 / 热区 ≥44px / 字号 ≥12px', pass,
    `scroll=${overflow.sw}/${overflow.cw} 热区问题=${tap.length ? tap.join(',') : '无'} 字号问题=${fonts.length ? fonts.join(',') : '无'}`);
}

/* ---------- 截图留档 ---------- */
const shotDir = path.join(ROOT, 'tests', 'shots');
fs.mkdirSync(shotDir, { recursive: true });
for (const [v, name] of [['home', '01-home'], ['calc', '02-calc'], ['check', '03-check']]) {
  await page.click(`.tab button[data-v="${v}"]`);
  await page.waitForTimeout(450);
  await page.screenshot({ path: path.join(shotDir, name + '.png'), fullPage: false });
}
// 打卡卡片区（今日日期 + 大字金句卡片）
await page.click('.tab button[data-v="check"]');
await page.evaluate(() => window.scrollTo(0, 430));
await page.waitForTimeout(300);
await page.screenshot({ path: path.join(shotDir, '08-check-card.png'), fullPage: false });
await page.click('.tab button[data-v="calc"]');
await page.click('.seg button[data-sub="a"]');
await page.evaluate(() => window.scrollTo(0, 0));
await page.waitForTimeout(300);
await page.screenshot({ path: path.join(shotDir, '02-calc.png'), fullPage: false });
await page.click('.seg button[data-sub="b"]');
await page.evaluate(() => window.scrollTo(0, 0));
await page.waitForTimeout(350);
await page.screenshot({ path: path.join(shotDir, '04-calc-dca.png'), fullPage: false });
await page.evaluate(() => window.scrollTo(0, 520));
await page.waitForTimeout(250);
await page.screenshot({ path: path.join(shotDir, '05-calc-dca-detail.png'), fullPage: false });
await page.click('.tab button[data-v="home"]');
await page.evaluate(() => window.scrollTo(0, 520));
await page.waitForTimeout(250);
await page.screenshot({ path: path.join(shotDir, '06-home-table.png'), fullPage: false });
await page.evaluate(() => window.scrollTo(0, 0));
await page.click('#idxSeg button[data-idx="sp"]');
await page.waitForTimeout(420);
await page.screenshot({ path: path.join(shotDir, '07-home-sp.png'), fullPage: false });

// 市场情绪（接口实时数据：五档色带/指针/分位）
await page.evaluate(() => window.scrollTo(0, 0));
await page.locator('#sentBlock').scrollIntoViewIfNeeded();
await page.waitForTimeout(500);
await page.screenshot({ path: path.join(shotDir, '09-home-sent.png'), fullPage: false });

await browser.close();

/* ---------- 报告 ---------- */
const passCnt = results.filter(r => r.pass).length;
const failCnt = results.length - passCnt;
let md = `# 回归测试报告\n\n`;
md += `- 执行时间：${new Date().toLocaleString('zh-CN')}\n`;
md += `- 被测对象：\`index.html\`（file:// 直接打开，无服务器）\n`;
md += `- 视口：390×844 @2x（移动端），跨天用例使用虚拟时钟\n`;
md += `- 结果：**${passCnt} 通过 / ${failCnt} 失败**（共 ${results.length} 项）\n\n`;
let curG = '';
for (const r of results) {
  if (r.group !== curG) { curG = r.group; md += `\n## ${curG}\n\n| 用例 | 项 | 结果 | 详情 |\n|---|---|---|---|\n`; }
  md += `| ${r.id} | ${r.name} | ${r.pass ? '✅ 通过' : '❌ 失败'} | ${r.detail.replace(/\|/g, '/')} |\n`;
}
md += `\n## 截图留档\n\n- \`tests/shots/01-home.png\` 首页（含情绪系数区）\n- \`tests/shots/07-home-sp.png\` 标普 tab\n- \`tests/shots/09-home-sent.png\` 情绪系数定档（过热/偏冷）\n- \`tests/shots/02-calc.png\` 复利计息器\n- \`tests/shots/04-calc-dca.png\` 定投计算器\n- \`tests/shots/08-check-card.png\` 今日打卡卡片\n`;
fs.writeFileSync(path.join(ROOT, 'tests', 'report.md'), md, 'utf8');

console.log(`\n==== ${passCnt} 通过 / ${failCnt} 失败 ====`);
process.exit(failCnt ? 1 : 0);
