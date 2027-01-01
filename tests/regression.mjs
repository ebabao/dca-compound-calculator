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
let chromium;
for (const mod of [process.env.PLAYWRIGHT_MODULE,
  '/root/.codebuddy/skills/skill_2109853040499675136/node_modules/playwright']) {
  if (!mod) continue;
  try { ({ chromium } = require(mod)); break; } catch (e) {}
}
if (!chromium) {
  try { ({ chromium } = require('playwright')); } catch (e) {
    const g = require('child_process').execSync('npm root -g', { encoding: 'utf8' }).trim();
    ({ chromium } = require(path.join(g, 'playwright')));
  }
}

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
  if (u.startsWith('data:') || u.startsWith('file:') || u.startsWith('blob:')) return;
  if (/^https?:\/\/(localhost|127\.0\.0\.1):8766\//.test(u)) return;
  requests.push(u);
});

await page.goto(PAGE, { waitUntil: 'load' });
await page.waitForTimeout(400);

/* ============ T01 四板块切换 ============ */
setGroup('基础');
{
  const tabs = page.locator('.tab button');
  const cnt = await tabs.count();
  let pass = cnt === 5;
  for (const v of ['home', 'calc', 'check', 'strategy', 'me']) {
    await page.click(`.tab button[data-v="${v}"]`);
    const vis = await page.locator(`#v-${v}`).isVisible();
    const others = [];
    for (const o of ['home', 'calc', 'check', 'strategy', 'me']) if (o !== v) others.push(await page.locator(`#v-${o}`).isVisible());
    if (!vis || others.some(Boolean)) pass = false;
  }
  await page.click('.tab button[data-v="home"]');
  ok('T01', '五板块 Tab 切换（含策略与我的栏目）', pass, `tab 数=${cnt}`);
}

/* ============ T02 首页默认数据 ============ */
{
  // 额度区：单日可投额度卡（两指数只读）+ 限购明细列表行 + 合计可投行
  const cards = await page.locator('#quotaBlock .qbox').count();
  const capRows = await page.locator('#quotaBlock .qbox').first().locator('.qrow').count();
  const capN = (await page.locator('#quotaBlock .qbox').first().locator('.qrow .v').nth(0).innerText()).trim();
  const capS = (await page.locator('#quotaBlock .qbox').first().locator('.qrow .v').nth(1).innerText()).trim();
  const rows = await page.locator('#quotaBlock .qbox').nth(1).locator('.qrow').count();
  const sumTxt = (await page.locator('#quotaBlock .qsum .v').innerText()).trim();
  const oldTbl = await page.locator('#quotaBlock table, #idxTrack').count();
  const pass = cards === 2 && capRows === 2 && rows === 9 &&
    capN === '845' && capS === '120' && /^965/.test(sumTxt) && oldTbl === 0;
  ok('T02', '首页默认数据：只读额度卡 + 限购明细列表行 + 合计可投', pass,
    `卡片=${cards} 额度行=${capRows} 明细行=${rows} 纳指可投=${capN} 标普可投=${capS} 合计="${sumTxt}" 旧表格=${oldTbl}`);
}

/* ============ T03 首页报头移位 / 提示条移除 / 计算器报头移除 ============ */
{
  const tipCnt = await page.locator('#hTip').count();
  const top = page.locator('#v-home > header.top');
  const title = (await top.locator('.brand-name').innerText()).trim();
  const shareTxt = (await top.locator('#homeShare').innerText()).trim();
  const brandIco = await top.locator('svg.brand-ico').evaluate(el => {
    const stroke = getComputedStyle(el.querySelector('.bi-line')).stroke;
    return { ok: el.getBoundingClientRect().width >= 24, inline: true, gold: /200,\s*164,\s*92/.test(stroke) };
  });
  // DOM 顺序：顶栏 < 统一Tab < 温度计 < 额度 < 智能定投
  const order = await page.evaluate(() => {
    const ids = ['#v-home > header.top', '#idxSeg', '#heatBlock', '#quotaBlock', '#dashBlock'];
    const els = ids.map(s => document.querySelector(s));
    if (els.some(e => !e)) return false;
    for (let i = 0; i < els.length - 1; i++) {
      if (!(els[i].compareDocumentPosition(els[i+1]) & Node.DOCUMENT_POSITION_FOLLOWING)) return false;
    }
    return true;
  });
  // 统一 Tab：仅一个分段控件（温度计/智能定投不再各自带 Tab）
  const segCnt = await page.locator('#v-home .seg').count();
  const oldTabs = await page.locator('.heat-tabs, .dash-tabs, .idx-tabs').count();
  const titleSize = parseFloat(await top.locator('.brand-name').evaluate(el => getComputedStyle(el).fontSize));
  // 计算器报头已移除，子 Tab 仍存在
  const calcMast = await page.locator('#v-calc .mast').count();
  const calcSeg = await page.locator('#calcSeg').isVisible().catch(() => false);
  const navFx = await (async () => {
    const before = await page.evaluate(() => getComputedStyle(document.getElementById('tabInd')).transform);
    await page.click('.tab button[data-v="calc"]');
    await page.waitForTimeout(320);
    const after = await page.evaluate(() => {
      const on = document.querySelector('.tab button.on');
      const off = document.querySelector('.tab button:not(.on)');
      return {
        transform: getComputedStyle(document.getElementById('tabInd')).transform,
        onColor: getComputedStyle(on).color,
        offColor: getComputedStyle(off).color,
        stroke: parseFloat(getComputedStyle(on.querySelector('svg')).strokeWidth),
        anim: getComputedStyle(document.querySelector('.view.on')).animationName,
        view: document.querySelector('.view.on').id
      };
    });
    await page.click('.tab button[data-v="home"]');
    await page.waitForTimeout(320);
    return {
      moved: before !== after.transform,
      colorDiff: after.onColor !== after.offColor,
      strokeOk: after.stroke >= 2,
      animOk: after.anim === 'viewIn',
      switched: after.view === 'v-calc'
    };
  })();
  const pass = tipCnt === 0 && /来复利/.test(title) && /导出图片/.test(shareTxt) &&
    brandIco.ok && brandIco.inline && brandIco.gold && navFx.moved && navFx.colorDiff && navFx.strokeOk && navFx.animOk && navFx.switched &&
    order && segCnt === 1 && oldTabs === 0 && titleSize < 30 && calcMast === 0;
  ok('T03', '首页顶栏来复利图标+底部切换感知+统一指数Tab+旧独立Tab移除', pass,
    `提示条=${tipCnt} 顺序=${order} 标题="${title}"(${titleSize}px) 图标=${brandIco.ok && brandIco.inline} 底部态=${navFx.moved && navFx.colorDiff && navFx.animOk && navFx.switched} 分享="${shareTxt}" 分段控件=${segCnt} 旧独立Tab=${oldTabs} 计算器报头=${calcMast} 子Tab=${calcSeg}`);
}

/* ============ T04 日期 ============ */
{
  const cnt = await page.locator('#hDate, #hDate2, #kDate').count();
  ok('T04', '顶栏日期节点已移除（用户要求去掉今日打卡顶部日期）', cnt === 0, `日期节点=${cnt}`);
}

/* ============ T04b 统一指数 Tab：同时驱动温度计 / 额度 / 智能定投 ============ */
{
  const capN = (await page.locator('#quotaBlock .qbox').nth(1).locator('.qh .t').innerText()).trim();
  await page.click('#idxSeg button[data-idx="sp"]');
  await page.waitForTimeout(300);
  const capS = (await page.locator('#quotaBlock .qbox').nth(1).locator('.qh .t').innerText()).trim();
  const selSp = await page.locator('#idxSeg button[data-idx="sp"]').getAttribute('aria-selected');
  const rowsSp = await page.locator('#quotaBlock .qbox').nth(1).locator('.qrow').count();
  // 切回纳指：温度计/额度/智能定投同步
  await page.click('#idxSeg button[data-idx="nasdaq"]');
  await page.waitForTimeout(300);
  const selNa = await page.locator('#idxSeg button[data-idx="nasdaq"]').getAttribute('aria-selected');
  const capBack = (await page.locator('#quotaBlock .qbox').nth(1).locator('.qh .t').innerText()).trim();
  const rowsNa = await page.locator('#quotaBlock .qbox').nth(1).locator('.qrow').count();
  // 列表行不含「近一年」列；旧表格/指标行已移除
  const oldTbl = await page.locator('#quotaBlock table, .metrics').count();
  const pass = /纳指100/.test(capN) && /标普500/.test(capS) && selSp === 'true' &&
    rowsSp === 2 && selNa === 'true' && /纳指100/.test(capBack) && rowsNa === 9 && oldTbl === 0;
  ok('T04b', '统一指数Tab：点击切换同时驱动额度/温度计/智能定投', pass,
    `明细标题 ${capN}(${rowsNa}行)→${capS}(${rowsSp}行)→${capBack} 选中=${selSp}/${selNa} 旧表格=${oldTbl}`);
}

/* ============ 温度计（渲染/档位文字/独立Tab/精简/降级） ============ */
setGroup('温度计');
{
  // 温度改为复用智能定投综合评分（同源 dashboard.json）；file:// 下注入 fixture 后渲染
  const HEAT_FIX = {
    ok: true, ts: '2026-12-18T00:00:00Z', source: 'test',
    data: {
      nasdaq: {composite:90, date:'2026-12-16'},   // 90÷10=9 → 恐慌重仓区
      sp: {composite:55, date:'2026-12-16'}         // 55÷10=5.5→6 → 积极加仓区
    }
  };
  await page.evaluate((o) => { window.dashLive = o; window.setIdx(0); }, HEAT_FIX);
  await page.waitForTimeout(120);
  const naTemp = (await page.locator('#heatBlock .g-temp').textContent()).trim();
  const bands = await page.locator('#heatBlock .g-band').allTextContents();
  const onBand = (await page.locator('#heatBlock .g-band.on').textContent()).trim();
  const scales = await page.locator('#heatBlock .g-scale').allTextContents();
  const advice = (await page.locator('#heatBlock .heat-advice').textContent()).trim();
  const title = (await page.locator('#heatBlock .heat-hd .t').textContent()).trim();
  const wantBands = '过热止盈区|谨慎减仓区|中性均衡区|积极加仓区|恐慌重仓区';
  const passRender = naTemp === '9' &&
    bands.join('|') === wantBands && onBand === '恐慌重仓区' &&
    scales.join('|') === '0|10' && /市场温度/.test(title) && !/温度计/.test(title);
  ok('T-H1', '温度计渲染：综合评分÷10取整/五档标签/当前档高亮/0-10刻度/标题', passRender,
    `温度=${naTemp} 档位标签=${bands.join('/')} 当前档=${onBand} 刻度=${scales.join('/')} 标题="${title}"`);

  // 日期：卡片右上角显示数据日期，不编造
  const dueText = (await page.locator('#heatBlock .heat-date').textContent() || '').trim();
  const passUpd = dueText === '2026-12-16' && !/NaN|undefined|Invalid/.test(dueText);
  ok('T-H1b', '温度计日期：显示数据日期、不编造', passUpd, `日期="${dueText}"`);

  // 解读：统一句式「温度 N 分 · X，……」+ 定投纪律文案，无旧解读残留
  const passRead = /解读：温度 9 分 · 恐慌重仓区/.test(advice) && /加倍买入|低多/.test(advice) &&
    !/异动|反转|温度值|过热区间/.test(advice) && await page.locator('#heatBlock .heat-read, #heatBlock .heat-rules').count() === 0;
  ok('T-H2', '档位解读：统一句式+定投档位名+定投纪律文案、无旧解读残留', passRead, `解读="${advice}"`);

  // 精简：无历史曲线/统计/最近异动
  const chartN = await page.locator('#heatBlock .heat-chart, #heatBlock .heat-stat, #heatBlock .heat-ev, #heatBlock .heat-legend').count();
  ok('T-H3', '精简板块：无历史曲线/统计/最近异动/图例', chartN === 0, `残留板块数=${chartN}`);

  // 统一 Tab：切标普后温度计同步为 55÷10→6 分 / 积极加仓区
  await page.click('#idxSeg button[data-idx="sp"]');
  await page.waitForTimeout(180);
  const spTemp = (await page.locator('#heatBlock .g-temp').textContent()).trim();
  const spBand = (await page.locator('#heatBlock .g-band.on').textContent()).trim();
  const spAdvice = (await page.locator('#heatBlock .heat-advice').textContent()).trim();
  const idxOn = await page.locator('#idxSeg button.on').getAttribute('data-idx');
  const oldTabs = await page.locator('#heatBlock [data-heat]').count();
  ok('T-H4', '统一Tab：温度计随指数切换（综合评分同源）、旧独立Tab已移除',
    spTemp === '6' && spBand === '积极加仓区' && idxOn === 'sp' && oldTabs === 0 &&
    /积极加仓区/.test(spAdvice) && !/恐慌重仓/.test(spAdvice),
    `标普温度=${spTemp} 当前档=${spBand} 解读="${spAdvice}" 选中=${idxOn} 旧独立Tab=${oldTabs}`);
  await page.click('#idxSeg button[data-idx="nasdaq"]');
  await page.waitForTimeout(180);

  // 降级：清空数据显示待配置，不编造（温度与仪表盘同源，dashLive 为空即降级）
  await page.evaluate(() => { window.dashLive = null; window.dashState = 'empty'; window.renderHeat(); });
  await page.waitForTimeout(80);
  const todo = await page.locator('#heatBlock .heat-todo').count();
  const todoTxt = todo ? await page.locator('#heatBlock .heat-todo').innerText() : '';
  ok('T-H5', '温度计降级：无数据显示待配置、不编造', todo === 1 && /待连接|待配置/.test(todoTxt), todoTxt);
  // 恢复
  await page.evaluate((o) => { window.dashLive = o; window.dashState = 'ok'; window.renderHeat(); }, HEAT_FIX);
}

/* ============ 五维情绪仪表盘 T-D 系列 ============ */
setGroup('五维仪表盘');
/* 夹具直接取真实 data/dashboard.json（五因子结构），保证与线上同构 */
const DASH_FIX = JSON.parse(fs.readFileSync(path.join(ROOT, 'data/dashboard.json'), 'utf8'));
// 测试基准固化为「五因子齐全」：线上数据可能因 breadth 采集失败而 f5=null，
// 这属于正常的缺失降级（由 T-D3 单独覆盖），不应让齐全态渲染用例误报。
// 这里仅为 fixture 补齐 f5，保证 T-D1/T-D2 测的是齐全渲染路径。
(function ensureFullFactors(){
  for (const idx of ['nasdaq','sp']){
    const d = DASH_FIX.data && DASH_FIX.data[idx];
    if (!d) continue;
    if (!d.f5){
      const tpl = JSON.parse(JSON.stringify(d.f4 || d.f3 || d.f2 || d.f1));
      tpl.key = 'f5'; tpl.label = 'MB 市场宽度'; tpl.tag = '市场广度'; tpl.weight = 15;
      tpl.value = 60; tpl.display = '60%'; tpl.note = ''; tpl.active = 1;
      d.f5 = tpl;
    }
    if (d.meta && d.meta.breadth == null) d.meta.breadth = 60;
  }
})();
async function dashPage(payload){
  const c = await browser.newContext({viewport:{width:390,height:844}, deviceScaleFactor:2, hasTouch:true, isMobile:true, locale:'zh-CN'});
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
/* T-D7 报头按对比图精简（仅标题+日期）+ 综合评分区完整（公式/免责/置信度/均线） */
{
  const {c, p} = await dashPage(DASH_FIX);
  const hd = (await p.locator('#dashBlock .dash-hd .t').innerText()).trim();
  const hdDate = (await p.locator('#dashBlock .dash-hd .sent-date').innerText()).trim();
  const oldHero = await p.locator('#dashBlock .dash-hero, #dashBlock .dash-panel, #dashBlock .dash-tabs, #dashBlock .sec-h .n').count();
  const formula = await p.locator('#dashBlock .dash-formula').innerText();
  const note = await p.locator('#dashBlock .dash-note').first().innerText();
  const conf = await p.locator('#dashBlock .fn-conf').innerText();
  const ma = await p.locator('#dashBlock .fn-ma').allInnerTexts();
  const pass = /智能定投/.test(hd) && /^\d{4}-\d{2}-\d{2}$/.test(hdDate) && oldHero === 0 &&
    /综合评分/.test(formula) && /35%/.test(formula) && /不构成任何投资建议/.test(note) &&
    /信号置信度/.test(conf) && ma.length>=2 && /200D SMA/.test(ma[0]);
  ok('T-D7', '报头精简为标题+日期 + 综合评分区（公式/免责/置信度/均线）完整', pass,
    `标题="${hd}" 日期="${hdDate}" 旧报头节点=${oldHero} 置信度="${conf.replace(/\n/g,' ')}"`);
  await c.close();
}
/* T-D8 统一指数 Tab：切换后智能定投数据同步、不串 */
{
  const {c, p} = await dashPage(DASH_FIX);
  const nComp = String(DASH_FIX.data.nasdaq.composite);
  const sComp = String(DASH_FIX.data.sp.composite);
  await p.evaluate(() => window.setIdx(0));
  await p.waitForTimeout(80);
  const before = await p.locator('#dashBlock .fn-big').innerText();
  await p.click('#idxSeg button[data-idx="sp"]');
  await p.waitForTimeout(120);
  const after = await p.locator('#dashBlock .fn-big').innerText();
  const spSel = await p.locator('#idxSeg button[data-idx="sp"]').getAttribute('aria-selected');
  const oldTabs = await p.locator('#dashBlock [data-dash], #dashBlock .dash-tabs').count();
  const pass = before.indexOf(nComp)>=0 && after.indexOf(sComp)>=0 && spSel==='true' && oldTabs===0;
  ok('T-D8', '统一指数Tab：智能定投数据同步不串、旧独立Tab已移除', pass,
    `切换 ${before.trim()}→${after.trim()} 选中=${spSel} 旧独立Tab=${oldTabs}`);
  await c.close();
}
/* T-D9 数据缺失/接口失败 → 待连接，不编造、无 console 报错 */
{
  const c = await browser.newContext({viewport:{width:390,height:844}, locale:'zh-CN'});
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
    const btns = [...document.querySelectorAll('#idxSeg button')];
    const overflow = [...document.querySelectorAll('#dashBlock .df-band,#dashBlock .fn-band,#dashBlock .dash-mult .num,#dashBlock .dash-hd .t')]
      .filter(x => x.scrollWidth > x.clientWidth + 2).length;
    return {docW:document.documentElement.scrollWidth, winW:window.innerWidth,
      tabH:Math.min(...btns.map(b=>b.getBoundingClientRect().height)), overflow};
  });
  const pass = m.docW<=m.winW+1 && m.tabH>=44 && m.overflow===0;
  ok('T-D10', '移动端无横向滚动、统一Tab热区≥44px、分档表无溢出', pass, JSON.stringify(m));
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

/* T-D12 定投纪律闭环：低多→正常→高少→止盈四段常驻、当前档随 comp 高亮、止盈段含分批兑现 */
{
  const {c, p} = await dashPage(DASH_FIX);
  const segs = p.locator('#dashBlock .dash-rule .rseg');
  const cnt = await segs.count();
  const names = await p.locator('#dashBlock .dash-rule .rseg .rn').allInnerTexts();
  const onIdxReal = await segs.evaluateAll(els => els.findIndex(e => e.classList.contains('on')));
  // 真实 comp=67.56 → 应高亮"低多"(idx0)
  const compReal = DASH_FIX.data.nasdaq.composite;
  const expReal = compReal >= 65 ? 0 : compReal >= 35 ? 1 : compReal >= 20 ? 2 : 3;
  // 注入过热 comp=15 → 应高亮"止盈"(idx3)，且止盈段文案含"分批止盈"
  const hot = JSON.parse(JSON.stringify(DASH_FIX));
  hot.data.nasdaq.composite = 15; hot.data.nasdaq.multiplier = 0.3;
  await p.evaluate(o => { window.dashLive = o; window.renderDashboard(); }, hot);
  const onIdxHot = await segs.evaluateAll(els => els.findIndex(e => e.classList.contains('on')));
  const stopText = await segs.nth(3).innerText();
  const pass = cnt===4 && names.join('/')==='低多/正常/高少/止盈' &&
    onIdxReal===expReal && onIdxHot===3 && /分批止盈/.test(stopText);
  ok('T-D12', '定投纪律闭环四段常驻 + 当前档随comp高亮 + 止盈段含分批兑现', pass,
    `段=${cnt} 名称=${names.join('/')} 真实高亮=${onIdxReal}(期望${expReal}) 过热高亮=${onIdxHot} 止盈文案=${/分批止盈/.test(stopText)}`);
  await c.close();
}

/* ============ T05 额度编辑（收进配置弹层）与持久化 ============ */
setGroup('首页配置');
{
  await page.click('#quotaBlock [data-open-cfg]');
  await page.waitForSelector('#sheet.on');
  const capInput = page.locator('#sBody input[data-cap="nasdaq"]');
  await capInput.fill('320');
  await page.waitForTimeout(150);
  // 首页只读额度卡即时同步（不关闭 sheet 也应同步）
  const homeSynced = (await page.locator('#quotaBlock .qbox').first().locator('.qrow .v').nth(0).innerText()).trim() === '320';
  const readonly = await page.locator('#quotaBlock input').count();
  await page.click('#sDone');
  await page.reload({ waitUntil: 'load' });
  await page.waitForTimeout(300);
  const persisted = (await page.locator('#quotaBlock .qbox').first().locator('.qrow .v').nth(0).innerText()).trim() === '320';
  ok('T05', '额度在配置弹层编辑 → 首页只读卡同步 → 刷新持久化', homeSynced && persisted && readonly === 0,
    `首页同步=${homeSynced} 刷新后=320:${persisted} 首页输入框=${readonly}`);
}

/* ============ T05b 配置弹层编辑标普额度即保存 ============ */
{
  await page.click('#quotaBlock [data-open-cfg]');
  await page.waitForSelector('#sheet.on');
  await page.locator('#sBody input[data-cap="sp"]').fill('999');
  await page.waitForTimeout(150);
  await page.click('#sDone');
  await page.reload({ waitUntil: 'load' });
  await page.waitForTimeout(300);
  const v = (await page.locator('#quotaBlock .qbox').first().locator('.qrow .v').nth(1).innerText()).trim();
  const pass = v === '999';
  ok('T05b', '配置弹层编辑标普额度即保存', pass, `刷新后=999:${pass}`);
  // 还原为默认，避免影响后续测试
  await page.click('#quotaBlock [data-open-cfg]'); await page.waitForSelector('#sheet.on');
  await page.click('#sReset'); await page.waitForTimeout(80);
  await page.click('#sReset'); await page.waitForTimeout(120);
  await page.click('#sDone'); await page.waitForTimeout(80);
}

/* ============ T06 重置默认 ============ */
{
  await page.click('#quotaBlock [data-open-cfg]');
  await page.waitForSelector('#sheet.on');
  await page.click('#sReset');
  await page.waitForTimeout(100);
  const armed = await page.locator('#sReset').innerText();
  await page.click('#sReset');
  await page.waitForTimeout(150);
  const capN = (await page.locator('#quotaBlock .qbox').first().locator('.qrow .v').nth(0).innerText()).trim();
  await page.click('#sDone');
  await page.reload({ waitUntil: 'load' });
  await page.waitForTimeout(300);
  const capN2 = (await page.locator('#quotaBlock .qbox').first().locator('.qrow .v').nth(0).innerText()).trim();
  const capS2 = (await page.locator('#quotaBlock .qbox').first().locator('.qrow .v').nth(1).innerText()).trim();
  const pass = /确认重置/.test(armed) && capN === '845' && capN2 === '845' && capS2 === '120';
  ok('T06', '重置为默认数据（二次确认，含额度配置）', pass,
    `提示="${armed.trim()}" 纳指=${capN2} 标普=${capS2}`);
}

/* ============ T07 缺失字段 ============ */
{
  await page.click('#quotaBlock [data-open-cfg]');
  await page.waitForSelector('#sheet.on');
  await page.locator('#sBody .row[data-g="nasdaq"][data-i="0"] input[data-k="fee"]').fill('');
  await page.waitForTimeout(150);
  await page.click('#sDone');
  await page.waitForTimeout(120);
  const firstRow = await page.locator('#quotaBlock .qbox').nth(1).locator('.qrow').first().innerText();
  // 费率缺失：列表行不显示费率胶囊，不自动补数
  const hasPill = await page.locator('#quotaBlock .qbox').nth(1).locator('.qrow').first().locator('.pill').count();
  const noAutoFill = !/0\.65%/.test(firstRow);
  // 还原
  await page.click('#quotaBlock [data-open-cfg]');
  await page.waitForSelector('#sheet.on');
  await page.locator('#sBody .row[data-g="nasdaq"][data-i="0"] input[data-k="fee"]').fill('0.65%');
  await page.click('#sDone');
  ok('T07', '缺失字段不显示、不自动补数', hasPill === 0 && noAutoFill, `费率胶囊=${hasPill} 行="${firstRow.replace(/\n/g,' ')}"`);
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

  // T08d：QQQ 高亮行不得被全局 .top 顶栏规则污染成 flex（列宽塌陷/文字错位）
  const geo = await page.evaluate(() => {
    const rows = [...document.querySelectorAll('#a-tbody tr')];
    const w = tr => [...tr.querySelectorAll('td')].map(td => Math.round(td.getBoundingClientRect().width));
    const h = tr => Math.round(tr.getBoundingClientRect().height);
    const hiRow = rows.find(r => r.classList.contains('hi'));
    const normal = rows.find(r => !r.classList.contains('hi'));
    return {
      hiClass: hiRow ? 'hi' : 'none',
      hiDisplay: hiRow ? getComputedStyle(hiRow).display : '',
      hiW: hiRow ? w(hiRow) : [],
      normalW: normal ? w(normal) : [],
      hiH: hiRow ? h(hiRow) : 0,
      normalH: normal ? h(normal) : 0
    };
  });
  const sameWidths = geo.hiW.length === 4 && geo.normalW.length === 4 &&
    geo.hiW.every((v, i) => Math.abs(v - geo.normalW[i]) <= 1);
  const layoutOk = geo.hiClass === 'hi' && geo.hiDisplay !== 'flex' &&
    sameWidths && Math.abs(geo.hiH - geo.normalH) <= 2;
  ok('T08d', 'QQQ高亮行不被顶栏.top规则污染：列宽对齐、无flex塌陷', layoutOk,
    `class=${geo.hiClass} display=${geo.hiDisplay} 列宽=${geo.hiW.join('/')} 正常=${geo.normalW.join('/')} 行高=${geo.hiH}/${geo.normalH}`);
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

  // 顶栏日期节点已去掉；卡片冗余日期行也已移除
  const passDate = (await page.locator('#kDate, #kCardDate, #kToday').count()) === 0;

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
  ok('T15', '单系列 9 张轮播 + 顶栏无日期 + 每日一张（按钮/键盘/触摸/拖拽/无自动）', pass,
    `卡片=${total} 主题tab=${themeCnt} 无日期=${passDate} 每日一张=${dailyOk} 序号=${idx1}→${idx2}→${idx3}→${idx4}→${idx5}→${idx6} 自动=${before === after}`);
}

/* ============ T16 卡片模板渲染 + 分享图片（html2canvas 生成 PNG） ============ */
{
  // 卡片为 DOM 模板渲染：金句高亮 em、署名、期号、无 img
  const tpl = await page.evaluate(() => {
    const card = document.querySelector('#track .qcard');
    if (!card) return { err: 'no card' };
    return {
      hasImg: !!card.querySelector('img'),
      quoteEm: card.querySelectorAll('.qc-quote em').length,
      sign: card.querySelector('.qc-sign') && card.querySelector('.qc-sign').textContent,
      brand: card.querySelector('.qc-brand') && card.querySelector('.qc-brand').textContent,
      kicker: card.querySelector('.qc-kicker') && card.querySelector('.qc-kicker').textContent,
      quote: card.querySelector('.qc-quote') && card.querySelector('.qc-quote').textContent
    };
  });
  // 点击分享：html2canvas 异步截取当前卡片 DOM → PNG 预览
  await page.evaluate(() => { window.__shareResult = ''; });
  await page.click('#kShare');
  await page.waitForFunction(() => /fallback|native|error/.test(window.__shareResult || ''), { timeout: 30000 }).catch(() => {});
  const share = await page.evaluate(() => {
    const img = document.getElementById('mImg');
    const src = img.src || '';
    const dataPng = img.getAttribute('data-png') || '';
    return {
      result: window.__shareResult || '',
      modalOn: document.getElementById('modal').classList.contains('on'),
      isBlob: src.startsWith('blob:'),
      isPng: dataPng.startsWith('data:image/png'),
      len: dataPng.length,
      dl: document.getElementById('mDl').getAttribute('download'),
      hasSave: !!document.getElementById('mSave'),
      hasShare: !!document.getElementById('mShare'),
      dlHref: (document.getElementById('mDl').getAttribute('href') || '').startsWith('blob:')
    };
  });
  const srcText = await page.locator('#v-check .src').innerText();
  const pass = !tpl.err && !tpl.hasImg && tpl.quoteEm >= 1 && /远足/.test(tpl.sign || '') &&
    /远足复利组合实盘/.test(tpl.brand || '') && /定投|复利|价值/.test(tpl.kicker || '') &&
    /对抗人性|考人性|停止扣款/.test(tpl.quote || '') &&
    share.result === 'fallback' && share.modalOn && share.isBlob && share.isPng && share.len > 20000 &&
    share.hasSave && share.hasShare && share.dlHref &&
    /^card-\d+\.png$/.test(share.dl || '') && !/卡片署名|远足复利组合实盘/.test(srcText) && /不构成投资建议/.test(srcText);
  ok('T16', '卡片模板渲染（金句高亮/署名/期号）+ 分享生成 PNG 预览（blob可保存/转发）', pass,
    `无图片=${!tpl.hasImg} 高亮em=${tpl.quoteEm} blob=${share.isBlob} PNG=${share.isPng} 保存=${share.hasSave} 分享=${share.hasShare} 预览=${share.modalOn} 降级=${share.result} 底部署名已移除=${!/卡片署名/.test(srcText)}`);
  await page.click('#mClose');
}

/* ============ T17 卡片数据缺失降级占位 ============ */
{
  const res = await page.evaluate(() => {
    const backup = CARDS.slice();
    CARDS.length = 0;
    renderCards();
    const ph = document.querySelector('#track .ph');
    const text = ph ? ph.innerText : '';
    CARDS.push.apply(CARDS, backup);
    renderCards();
    return { text, restored: document.querySelectorAll('#track .qcard').length };
  });
  const pass = /卡片内容缺失/.test(res.text) && res.restored === 9;
  ok('T17', '卡片数据缺失时显示占位、恢复后正常渲染', pass, `${res.text.replace(/\s+/g, ' ')} 恢复=${res.restored}张`);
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
  const btn0 = await page2.locator('#kBtn').innerText();
  await page2.click('#kBtn');
  await page2.waitForTimeout(150);
  const btn1 = await page2.locator('#kBtn').innerText();
  await page2.clock.fastForward(26 * 3600 * 1000);
  await page2.waitForTimeout(300);
  const btn2 = await page2.locator('#kBtn').innerText();
  const disabled2 = await page2.locator('#kBtn').isDisabled();
  const streak2 = await page2.locator('#kStreak').innerText();
  const noDate = await page2.locator('#kDate').count();
  const pass = /今日打卡/.test(btn0) && btn1 === '已打卡' &&
    btn2 === '今日打卡' && !disabled2 && streak2 === '1' && noDate === 0 && errs2.length === 0;
  ok('T14', '跨天自动刷新打卡状态（顶栏日期已去掉）', pass,
    `按钮=${btn0}→${btn1}→${btn2} 连续=${streak2} 日期节点=${noDate}`);
  await page2.close();
}

/* ============ T-S 聚合策略商城 ============ */
setGroup('策略栏目');
const STRAT_FIX = JSON.parse(fs.readFileSync(path.join(ROOT, 'data/strategies.json'), 'utf8'));
{
  await page.evaluate((o) => { window.STRAT_DATA = o; window.stratState = 'ok'; window.renderStrategy(); }, STRAT_FIX);
  await page.click('.tab button[data-v="strategy"]');
  await page.waitForTimeout(150);

  const cards = page.locator('#stPane-list .st-card');
  const cardCnt = await cards.count();
  const names = await cards.locator('.st-card-name').allTextContents();
  const vals = await cards.locator('.st-metric .v').allTextContents();
  const countTxt = (await page.locator('#stCount').textContent()).trim();
  const hbar = (await page.locator('#stHbar').textContent()).trim();
  const expectCnt = STRAT_FIX.strategies.length;
  const namesMatch = STRAT_FIX.strategies.every(s => names.some(n => n.includes(s.name)));
  const passList = cardCnt === expectCnt && namesMatch &&
    vals.some(v => /%/.test(v)) && countTxt.includes('共 ' + expectCnt + ' 个策略') && /不构成投资建议/.test(hbar);
  ok('T-S1', '策略列表：卡片/名称/指标/计数/免责与发布产物一致', passList,
    `卡片=${cardCnt} 名称=${names.join('|')} 计数="${countTxt}"`);

  // 点击卡片打开详情抽屉：SVG 曲线 + 当前持仓 + 策略逻辑
  await cards.first().click();
  await page.waitForTimeout(120);
  const sheetOn = await page.locator('#stSheet').evaluate(el => el.classList.contains('on'));
  const svgCnt = await page.locator('#stSBody .st-d-chart svg').count();
  const detailTxt = await page.locator('#stSBody').innerText();
  const gridCnt = await page.locator('#stSBody .sd-grid6 .sd-g').count();
  const rangeBtnCnt = await page.locator('#stRanges button').count();
  const passDetail = sheetOn && svgCnt === 1 && gridCnt === 6 && rangeBtnCnt === 5 &&
    /当前持仓/.test(detailTxt) && /策略说明/.test(detailTxt) && /近期表现/.test(detailTxt) &&
    /历史业绩/.test(detailTxt) && /不构成任何投资建议/.test(detailTxt);
  ok('T-S2', '详情抽屉：六宫格 + 收益/回撤双曲线SVG + 近期/历史业绩 + 策略说明 + 持仓 + 免责', passDetail,
    `抽屉=${sheetOn} 曲线SVG=${svgCnt} 六宫格=${gridCnt} 区间按钮=${rangeBtnCnt}`);
  await page.click('#stSClose');

  // T-S6 详情交互：曲线区间切换 + 策略说明/选股范围 Tab
  await page.click('#stPane-list .st-card >> nth=0');
  await page.waitForTimeout(80);
  const ret3y = (await page.locator('#stRangeRet').innerText()).trim();
  await page.click('#stRanges button[data-sr="m6"]');
  await page.waitForTimeout(40);
  const onM6 = await page.locator('#stRanges button[data-sr="m6"]').evaluate(el => el.classList.contains('on'));
  const retM6 = (await page.locator('#stRangeRet').innerText()).trim();
  await page.click('.sd-utabs button[data-sut="pool"]');
  const poolVis = await page.locator('#stPoolPane').isVisible();
  const specHid = !(await page.locator('#stSpecPane').isVisible());
  await page.click('.sd-utabs button[data-sut="spec"]');
  const specBack = await page.locator('#stSpecPane').isVisible();
  ok('T-S6', '详情交互：区间切换重算区间收益/回撤 + 策略说明/选股范围 Tab', onM6 && /%/.test(retM6) && poolVis && specHid && specBack,
    `近3年=${ret3y} 近6月=${retM6} 选股Tab=${poolVis}`);
  await page.click('#stSClose');

  // 子 Tab 切换（已去掉「最新调仓」）
  const tabs = ['perf', 'holding'];
  let passTabs = true;
  for (const t of tabs) {
    await page.click(`#stTabs button[data-stab="${t}"]`);
    const on = await page.locator(`#stPane-${t}`).isVisible();
    if (!on) passTabs = false;
  }
  const noRebalanceTab = await page.locator('#stTabs button[data-stab="rebalance"]').count();
  const perfRows = await page.locator('#stPane-perf .st-tbl tbody tr').count();
  const perfHeads = await page.locator('#stPane-perf .st-tbl thead th').allInnerTexts();
  const perfColsOk = ['近6月', '近1年', '近3年'].every(h => perfHeads.includes(h));
  ok('T-S3', '子 Tab 切换：业绩/持仓（无最新调仓）+ 业绩表含近6月/近3年',
    passTabs && noRebalanceTab === 0 && perfRows === expectCnt && perfColsOk,
    `业绩表行=${perfRows} 预期=${expectCnt} 列=${perfHeads.join(',')}`);

  // 移动端无横向滚动 + 热区
  const m = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    tabs: Array.from(document.querySelectorAll('.tab button')).map(b => b.getBoundingClientRect().height)
  }));
  ok('T-S4', '策略栏目移动端无横向滚动 / 底部 4 栏热区 ≥44px',
    m.scroll <= 0 && m.tabs.every(h => h >= 44), JSON.stringify(m));

  // 降级：无数据显示待连接
  await page.evaluate(() => { window.STRAT_DATA = null; window.stratState = 'error'; window.renderStrategy(); });
  const todo = await page.locator('#stPane-list .st-todo').innerText();
  ok('T-S5', '策略数据缺失降级：待连接、不编造', /待连接|获取失败/.test(todo), todo.replace(/\s+/g, ' '));

  // 恢复
  await page.evaluate((o) => { window.STRAT_DATA = o; window.stratState = 'ok'; window.renderStrategy(); }, STRAT_FIX);
  await page.click('.tab button[data-v="home"]');
}

/* ============ T18 零外部依赖 ============ */
/* ============ 首页整页导出图片 T-E 系列 ============ */
setGroup('首页导出图片');
/* T-E1 分享按钮与内联库存在 */
{
  const btn = await page.locator('#homeShare').count();
  const lib = await page.evaluate(() => typeof html2canvas === 'function');
  ok('T-E1', '首页分享图片按钮存在且 html2canvas 已内联', btn === 1 && lib, `按钮=${btn} 库=${lib}`);
}
/* T-E2 点击导出生成 PNG 并打开预览（file:// 场景） */
{
  const c = await browser.newContext({viewport:{width:390,height:844}, deviceScaleFactor:2, hasTouch:true, isMobile:true, locale:'zh-CN'});
  const p = await c.newPage();
  const errs = [];
  p.on('pageerror', e => errs.push(String(e)));
  await p.goto(PAGE, {waitUntil:'load'});
  await p.waitForTimeout(400);
  await p.click('#homeShare');
  await p.waitForFunction(() => window.__homeExportResult != null, {timeout:60000}).catch(()=>{});
  const r = await p.evaluate(() => ({
    result: window.__homeExportResult,
    err: window.__homeExportError || '',
    modalOn: document.getElementById('modal').classList.contains('on'),
    imgPrefix: (document.getElementById('mImg').src || '').slice(0, 6),
    pngPrefix: (document.getElementById('mImg').getAttribute('data-png') || '').slice(0, 15),
    dlName: document.getElementById('mDl').getAttribute('download'),
    btnTxt: document.getElementById('homeShare').textContent,
    hasSave: !!document.getElementById('mSave')
  }));
  const pass = r.result === 'ok' && r.modalOn && r.imgPrefix.startsWith('blob:') &&
    r.pngPrefix.startsWith('data:image/png') && r.hasSave &&
    /^home-\d{4}-\d{2}-\d{2}\.png$/.test(r.dlName || '') && r.btnTxt === '导出图片' && errs.length === 0;
  ok('T-E2', '点击导出整页 PNG 并打开预览（blob可保存，file:// 场景）', pass, JSON.stringify(r) + ' errs=' + errs.length);
  await c.close();
}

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

  const tapSelectors = ['.tab button', '#kBtn', '#kShare', '#kNext', '.seg button', '#quotaBlock [data-open-cfg]', '#idxSeg button', '#homeShare'];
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

  const fontSelectors = ['.qbox .qh', '.qbox .qh .t', '.qrow .l .nt', '.qrow .r .v', '.qbox .pill', '.qsum .l', '.qsum .v small',
    '.field label', '.field .unit', '.err', '.res .cell .k', '.res .cell .u', '.chart .lg span',
    '.chart .cap', '.detail th', '.detail td', '.ck .n .k', '.btn-o', '.btn-t', '.src',
    '.top .brand-name', '.top .x', '.prog', '.df-prog', '.sec-h .n', '.sec-h .act', '#kIdx'];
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
// 策略列表与新详情留档
await page.click('.tab button[data-v="strategy"]');
await page.click('#stTabs button[data-stab="list"]');
await page.waitForTimeout(300);
await page.evaluate(() => window.scrollTo(0, 0));
await page.screenshot({ path: path.join(shotDir, '11-strategy-list.png'), fullPage: false });
await page.click('#stPane-list .st-card >> nth=0');
await page.waitForTimeout(200);
await page.screenshot({ path: path.join(shotDir, '12-strategy-detail.png'), fullPage: false });
await page.click('#stSClose');
await page.click('.tab button[data-v="home"]');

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
md += `\n## 截图留档\n\n- \`tests/shots/01-home.png\` 首页（含额度/温度计/五维仪表盘）\n- \`tests/shots/heat-new5-nasdaq.png\` 温度计 9 分·恐慌重仓区（5档/10分制）\n- \`tests/shots/heat-new5-sp.png\` 温度计 6 分·积极加仓区（5档/10分制）\n- \`tests/shots/07-home-sp.png\` 标普 tab\n- \`tests/shots/02-calc.png\` 复利计息器\n- \`tests/shots/04-calc-dca.png\` 定投计算器\n- \`tests/shots/08-check-card.png\` 今日打卡卡片\n- \`tests/shots/11-strategy-list.png\` 聚合策略商城列表（2策略/墨金暗色）\n- \`tests/shots/12-strategy-detail.png\` 策略详情（六宫格/收益与回撤双曲线/近期与历史业绩/策略说明）\n`;
fs.writeFileSync(path.join(ROOT, 'tests', 'report.md'), md, 'utf8');

console.log(`\n==== ${passCnt} 通过 / ${failCnt} 失败 ====`);
process.exit(failCnt ? 1 : 0);
