#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识卡片生成器：单一系列 9 张金句卡，一张一句、大字突出重点，墨金编辑风。
   日期不烧进图片，由小程序在卡片上方动态叠加当天日期，保证每天自动更新。"""
import os

OUT = os.path.dirname(os.path.abspath(__file__))

CSS = """
:root{
  --ink-950:#0C0D0B;
  --line:rgba(236,232,220,.10); --line-2:rgba(236,232,220,.24);
  --paper:#ECE8DC; --paper-2:#A9A597; --paper-3:#6E6B60;
  --gold:#C8A45C;
}
*{margin:0;padding:0;box-sizing:border-box}
html,body{background:#050605}
body{font-family:"Noto Sans CJK SC","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased;display:flex;justify-content:center;padding:40px 0}
.serif{font-family:"Noto Serif CJK SC","Source Han Serif SC","Songti SC",STSong,SimSun,serif}
.card{width:1080px;height:1160px;background:var(--ink-950);color:var(--paper);
  border:1px solid var(--line-2);display:flex;flex-direction:column}
.inner{flex:1;display:flex;flex-direction:column;padding:82px 88px 70px}
.mast{display:flex;justify-content:space-between;align-items:baseline;padding-bottom:26px;border-bottom:1px solid var(--line-2)}
.mast .brand{font-size:26px;letter-spacing:.2em;color:var(--paper-3);font-weight:500}
.mast .no{font-size:26px;letter-spacing:.14em;color:var(--gold);font-weight:600}

.body{flex:1;display:flex;flex-direction:column;justify-content:center}
.kicker{font-size:34px;letter-spacing:.22em;color:var(--gold);font-weight:600;margin-bottom:56px}
.quote{font-size:104px;line-height:1.34;font-weight:700;letter-spacing:.01em;color:var(--paper)}
.quote em{font-style:normal;color:var(--gold)}
.mark{font-size:150px;line-height:.6;color:var(--gold);font-family:Georgia,serif;opacity:.9;margin-bottom:22px}

.note{position:relative;margin-top:64px;padding:8px 0 8px 34px;font-size:42px;line-height:1.6;color:var(--paper-2)}
.note::before{content:"";position:absolute;left:0;top:14px;bottom:14px;width:4px;background:var(--gold)}
.note b{color:var(--paper);font-weight:700}

.foot{display:flex;justify-content:space-between;align-items:flex-end;padding-top:30px;border-top:1px solid var(--line-2)}
.foot .brand{font-size:36px;font-weight:700;color:var(--paper);letter-spacing:.02em}
.foot .brand span{color:var(--gold)}
.foot .meta{font-size:25px;line-height:1.6;color:var(--paper-3);text-align:right}
"""

CN = ["壹", "贰", "叁", "肆", "伍", "陆", "柒", "捌", "玖"]

# 单一系列：一张卡片只讲一句核心金句，内容极简、重点突出。
CARDS = [
    dict(no="01", kicker="定投 · 纪律",
         quote="定投的本质，<br>是用<em>纪律</em><br>对抗人性。",
         note="不必择时，只需战胜<em>想逃跑的自己</em>。"),
    dict(no="02", kicker="定投 · 止盈",
         quote="买入靠规则，<br>卖出<em>考人性</em>。",
         note="卖出信号应来自<em>规则</em>，而不是情绪。"),
    dict(no="03", kicker="定投 · 微笑曲线",
         quote="下跌不是失败，<br>停止扣款<em>才是</em>。",
         note="同样的钱，在低位买到<em>更多份额</em>。"),
    dict(no="04", kicker="复利 · 时间",
         quote="复利前期骗人，<br><em>后期惊人</em>。",
         note="多数人输在雪球变大<em>之前就离场</em>。"),
    dict(no="05", kicker="复利 · 72法则",
         quote="用 <em>72</em> 除以年化，<br>约等于翻倍年数。",
         note="时间，是复利最关键的<em>变量</em>。"),
    dict(no="06", kicker="复利 · 守本",
         quote="第一条准则：<br><em>永远不要亏钱</em>。",
         note="一次大幅回撤，吞噬多年<em>积累</em>。"),
    dict(no="07", kicker="价值 · 称重机",
         quote="市场短期投票机，<br>长期是<em>称重机</em>。",
         note="认知，才是最终的<em>复利</em>。"),
    dict(no="08", kicker="价值 · 安全边际",
         quote="买得便宜，<br>才能<em>睡得安稳</em>。",
         note="安全边际是投资成功的<em>基石</em>。"),
    dict(no="09", kicker="价值 · 能力圈",
         quote="能力圈不重要，<br>重要的是<em>边界</em>。",
         note="只下注<em>看得懂</em>的生意。"),
]

TPL = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>每日金句 · {no}</title>
<style>{css}</style>
</head>
<body>
  <div class="card">
    <div class="inner">
      <div class="mast">
        <span class="brand">远足复利组合实盘</span>
        <span class="no">第 {cn} 期</span>
      </div>
      <div class="body">
        <div class="kicker">{kicker}</div>
        <div class="mark serif">&ldquo;</div>
        <div class="quote serif">{quote}</div>
        <div class="note">{note}</div>
      </div>
      <div class="foot">
        <div class="brand serif">远足<span>复利组合实盘</span></div>
        <div class="meta">每日一句 · 欢迎转发分享<br>投资有风险 · 观点仅供参考</div>
      </div>
    </div>
  </div>
</body>
</html>
"""

for i, c in enumerate(CARDS):
    html = TPL.format(css=CSS, no=c["no"], cn=CN[i], kicker=c["kicker"],
                      quote=c["quote"], note=c["note"])
    p = os.path.join(OUT, "card-%d.html" % (i + 1))
    with open(p, "w", encoding="utf-8") as f:
        f.write(html)
    print("written:", "card-%d.html" % (i + 1))
print("total:", len(CARDS))
