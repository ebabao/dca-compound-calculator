#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""产出单文件 index.html。

打卡卡片已改为「金句内容入库 + 前端模板渲染」，不再有图片 base64 注入，
金句数据常量已内置在 index.src.html 中。本脚本做基本校验后原样复制，
保持本地与 GitHub Actions 构建链一致（Actions 每小时调用本脚本重建 index.html）。
"""
import os

ROOT = os.path.dirname(os.path.abspath(__file__))  # 脚本所在目录，本地与 Actions 通用
SRC = os.path.join(ROOT, "index.src.html")
OUT = os.path.join(ROOT, "index.html")

with open(SRC, encoding="utf-8") as f:
    html = f.read()

# 校验：金句数据常量与卡片模板必须存在，防止误删导致线上空白
if "var CARDS = [" not in html:
    raise SystemExit("缺少金句数据常量 CARDS")
if "function cardTpl" not in html:
    raise SystemExit("缺少卡片模板函数 cardTpl")
if "html2canvas" not in html:
    raise SystemExit("缺少 html2canvas（卡片分享依赖）")

with open(OUT, "w", encoding="utf-8") as f:
    f.write(html)

print("index.html: %.2f MB" % (os.path.getsize(OUT) / 1024 / 1024))
print("卡片: 9 条金句内置 + 模板渲染（无图片）")
