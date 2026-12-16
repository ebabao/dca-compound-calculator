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
  const sums = await page.locator('#idxTrack .sum').allInnerTexts();
  const m1 = sums[0].match(/(\d[\d,]*)\s*元.*?(\d[\d,]*)\s*元.*?(\d[\d,]*)\s*元/);
  const m2 = sums[1] ? sums[1].match(/(\d[\d,]*)\s*元.*?(\d[\d,]*)\s*元.*?(\d[\d,]*)\s*元/) : null;
  const v1 = m1 ? m1.slice(1, 4).map(s => parseInt(s.replace(/,/g, ''), 10)) : null;
  const v2 = m2 ? m2.slice(1, 4).map(s => parseInt(s.replace(/,/g, ''), 10)) : null;
  const pass = (await blocks.count()) === 2 && rows === 11 &&
    v1 && v1[0] === 845 && v1[1] === 630 && v1[2] === 215 &&
    v2 && v2[0] === 120 && v2[1] === 0 && v2[2] === 120;
  ok('T02', '首页默认数据与汇总', pass, `区块=${await blocks.count()} 行=${rows} 纳指=${v1} 标普=${v2}`);
}

/* ============ T03 提示条与汇总一致 ============ */
{
  const tip = await page.locator('#hTip').innerText();
  const pass = /845/.test(tip) && /630/.test(tip) && /215/.test(tip) && /120/.test(tip) && /额度稀缺/.test(tip);
  ok('T03', '提示条文案与汇总一致', pass, tip.slice(0, 40) + '…');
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
  const sumBefore = await page.locator('#idxTrack .sum').first().innerText();
  await page.click('#openCfg'); await page.waitForSelector('#sheet.on');
  await page.locator('#sBody input[data-sent="nasdaq"]').fill('10');
  await page.waitForTimeout(100);
  await page.click('#sDone');
  const sumAfter = await page.locator('#idxTrack .sum').first().innerText();
  ok('T-S4', '改情绪不影响额度汇总', sumBefore===sumAfter, `汇总一致=${sumBefore===sumAfter}`);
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

/* ============ T05 额度编辑与持久化 ============ */
setGroup('首页配置');
{
  await page.click('#openCfg');
  await page.waitForSelector('#sheet.on');
  const firstTotal = page.locator('#sBody .row[data-g="nasdaq"][data-i="0"] input[data-k="total"]');
  await firstTotal.fill('320');
  await page.waitForTimeout(120);
  const sumAfter = await page.locator('#idxTrack .sum').first().innerText();
  const tipAfter = await page.locator('#hTip').innerText();
  const recalc = /945/.test(sumAfter) && /945/.test(tipAfter);
  await page.click('#sDone');
  await page.reload({ waitUntil: 'load' });
  await page.waitForTimeout(300);
  const sumReload = await page.locator('#idxTrack .sum').first().innerText();
  const persisted = /945/.test(sumReload);
  ok('T05', '额度编辑 → 汇总重算 → 刷新持久化', recalc && persisted, `编辑后=${recalc} 刷新后=${persisted}`);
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
  const sum = await page.locator('#idxTrack .sum').first().innerText();
  await page.click('#sDone');
  await page.reload({ waitUntil: 'load' });
  await page.waitForTimeout(300);
  const sum2 = await page.locator('#idxTrack .sum').first().innerText();
  const pass = /确认重置/.test(armed) && /845/.test(sum) && /845/.test(sum2);
  ok('T06', '重置为默认数据（二次确认）', pass, `提示="${armed.trim()}" 汇总=${/845/.test(sum2)}`);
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

/* ============ T08 复利计算 ============ */
setGroup('计算器');
await page.click('.tab button[data-v="calc"]');
{
  await page.fill('#a-p', '100000');
  await page.fill('#a-r', '8');
  await page.selectOption('#a-n', '12');
  await page.fill('#a-t', '10');
  await page.waitForTimeout(150);
  const exp = refCompound(100000, 8, 12, 10);
  const expEff = refEff(8, 12);
  const gotA = parseMoney(await page.locator('#a-o1').innerText());
  const gotI = parseMoney(await page.locator('#a-o2').innerText());
  const gotE = parsePct(await page.locator('#a-o3').innerText());
  const pass = near(gotA, exp, 1) && near(gotI, exp - 100000, 1) && near(gotE, expEff, 1e-4);
  ok('T08', '复利计息器结果与独立公式一致', pass, `A=${gotA} 期望=${exp.toFixed(2)} 年化=${gotE} 期望=${expEff.toFixed(4)}`);

  // 按年计息
  await page.selectOption('#a-n', '1');
  await page.waitForTimeout(120);
  const gotA1 = parseMoney(await page.locator('#a-o1').innerText());
  const exp1 = refCompound(100000, 8, 1, 10);
  ok('T08b', '复利按年计息', near(gotA1, exp1, 1), `A=${gotA1} 期望=${exp1.toFixed(2)}`);
  await page.selectOption('#a-n', '12');
}

/* ============ T09 复利边界 ============ */
{
  const cases = [
    { name: '空值', set: { 'a-p': '' }, expect: /不能为空/ },
    { name: '非数字', set: { 'a-p': 'abc' }, expect: /有效数字/ },
    { name: '负数', set: { 'a-r': '-5' }, expect: /不能为负数/ },
    { name: '年限 0', set: { 'a-t': '0' }, expect: /大于 0/ },
  ];
  let pass = true; const detail = [];
  for (const c of cases) {
    await page.fill('#a-p', '100000'); await page.fill('#a-r', '8'); await page.fill('#a-t', '10');
    for (const [k, v] of Object.entries(c.set)) await page.fill('#' + k, v);
    await page.waitForTimeout(120);
    const err = await page.locator('#a-err').innerText();
    const o1 = await page.locator('#a-o1').innerText();
    const good = c.expect.test(err) && /—/.test(o1) && !/NaN|Infinity/.test(o1 + err);
    if (!good) pass = false;
    detail.push(`${c.name}:${good ? 'ok' : 'BAD(' + err + '|' + o1 + ')'}`);
  }
  // 收益率为 0
  await page.fill('#a-p', '100000'); await page.fill('#a-r', '0'); await page.fill('#a-t', '10');
  await page.waitForTimeout(120);
  const zero = parseMoney(await page.locator('#a-o1').innerText());
  const zeroOk = near(zero, 100000, 0.01);
  // 溢出
  await page.fill('#a-p', '1e15'); await page.fill('#a-r', '1000'); await page.fill('#a-t', '200');
  await page.waitForTimeout(120);
  const big = await page.locator('#a-o1').innerText();
  const bigErr = await page.locator('#a-err').innerText();
  const bigOk = !/NaN|Infinity/.test(big) && (/超出计算范围/.test(bigErr) || /—/.test(big));
  ok('T09', '复利边界（空/非数字/负数/0年/r=0/溢出）', pass && zeroOk && bigOk,
    `${detail.join(' ')} r=0:${zeroOk} 溢出:${bigOk}`);
}

/* ============ T10 定投四组合 ============ */
{
  await page.click('.seg button[data-sub="b"]');
  await page.waitForTimeout(150);
  const combos = [
    { per: '12', timing: 'end', g: '0' },
    { per: '12', timing: 'begin', g: '0' },
    { per: '12', timing: 'end', g: '1' },
    { per: '52', timing: 'end', g: '0' },
  ];
  let pass = true; const detail = [];
  for (const c of combos) {
    await page.fill('#b-m', '1000'); await page.fill('#b-y', '10');
    await page.fill('#b-r', '8'); await page.fill('#b-g', c.g);
    await page.selectOption('#b-f', c.per); await page.selectOption('#b-w', c.timing);
    await page.waitForTimeout(140);
    const exp = refDca(1000, parseInt(c.per, 10), 10, 8, parseFloat(c.g), c.timing);
    const gotFv = parseMoney(await page.locator('#b-o1').innerText());
    const gotInv = parseMoney(await page.locator('#b-o2').innerText());
    const gotGain = parseMoney(await page.locator('#b-o3').innerText());
    const good = near(gotFv, exp.fv, 1) && near(gotInv, exp.inv, 1) && near(gotGain, exp.fv - exp.inv, 1);
    if (!good) pass = false;
    detail.push(`${c.per}/${c.timing}/g${c.g}:${good ? 'ok' : `BAD got=${gotFv} exp=${exp.fv.toFixed(2)}`}`);
  }
  ok('T10', '定投计算（月末/月初/递增/周投）', pass, detail.join(' '));
}

/* ============ T11 定投边界 ============ */
{
  let pass = true; const detail = [];
  // r=0, g=0 → FV = PMT*N
  await page.fill('#b-m', '1000'); await page.fill('#b-y', '10');
  await page.fill('#b-r', '0'); await page.fill('#b-g', '0');
  await page.selectOption('#b-f', '12'); await page.selectOption('#b-w', 'end');
  await page.waitForTimeout(140);
  const fv0 = parseMoney(await page.locator('#b-o1').innerText());
  const inv0 = parseMoney(await page.locator('#b-o2').innerText());
  const ret0 = await page.locator('#b-o4').innerText();
  const c1 = near(fv0, 120000, 0.01) && near(inv0, 120000, 0.01) && /0\.00%/.test(ret0);
  if (!c1) pass = false; detail.push(`r=0:${c1 ? 'ok' : `BAD fv=${fv0} inv=${inv0} ret=${ret0}`}`);

  // 投入为 0 → 总收益率显示 —
  await page.fill('#b-m', '0');
  await page.waitForTimeout(140);
  const retZero = await page.locator('#b-o4').innerText();
  const fvZero = await page.locator('#b-o1').innerText();
  const c2 = /—/.test(retZero) && !/NaN|Infinity/.test(fvZero);
  if (!c2) pass = false; detail.push(`投入0:${c2 ? 'ok' : 'BAD ret=' + retZero}`);

  // 年限 0
  await page.fill('#b-m', '1000'); await page.fill('#b-y', '0');
  await page.waitForTimeout(140);
  const errY = await page.locator('#b-err').innerText();
  const c3 = /大于 0/.test(errY);
  if (!c3) pass = false; detail.push(`年限0:${c3 ? 'ok' : 'BAD'}`);

  // 负数
  await page.fill('#b-y', '10'); await page.fill('#b-r', '-3');
  await page.waitForTimeout(140);
  const errN = await page.locator('#b-err').innerText();
  const c4 = /不能为负数/.test(errN);
  if (!c4) pass = false; detail.push(`负数:${c4 ? 'ok' : 'BAD'}`);
  await page.fill('#b-r', '8');

  ok('T11', '定投边界（r=0/投入0/年限0/负数）', pass, detail.join(' '));
}

/* ============ T12 子 Tab 隔离 ============ */
{
  await page.click('.seg button[data-sub="a"]');
  await page.fill('#a-p', '55555');
  await page.click('.seg button[data-sub="b"]');
  await page.waitForTimeout(100);
  const bVisible = await page.locator('#sub-b').isVisible();
  const aHidden = !(await page.locator('#sub-a').isVisible());
  await page.fill('#b-m', '2222');
  await page.click('.seg button[data-sub="a"]');
  await page.waitForTimeout(100);
  const aVal = await page.inputValue('#a-p');
  const bVal = await page.inputValue('#b-m');
  const pass = bVisible && aHidden && aVal === '55555' && bVal === '2222';
  ok('T12', '子 Tab 数据隔离', pass, `A=${aVal} B=${bVal}`);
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
    '.sum .l', '.field label', '.field .unit', '.err', '.res .cell .k', '.res .cell .u', '.chart .lg span',
    '.chart .cap', '.detail th', '.detail td', '.ck .n .k', '.btn-o', '.btn-t', '.src', '.tab button .n',
    '.card-head .date', '.card-head .today', '.tip', '.sec-h .n', '.sec-h .act', '#kIdx',
    '.s-card .s-sub', '.s-card .s-cur .k', '.s-card .s-judge .k', '.s-card .s-judge .m',
    '.s-card .s-cur .chg', '.s-band .s-labels span', '.s-pct-sub', '.s-src', '.s-status'];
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
await page.click('#a-demo');
await page.waitForTimeout(300);
await page.screenshot({ path: path.join(shotDir, '02-calc.png'), fullPage: false });
await page.click('.seg button[data-sub="b"]');
await page.click('#b-demo');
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
