#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把卡片图片转 base64 注入 index.src.html，产出单文件 index.html。"""
import base64, glob, json, os

ROOT = os.path.dirname(os.path.abspath(__file__))  # 脚本所在目录，本地与 Actions 通用
SRC = os.path.join(ROOT, "index.src.html")
OUT = os.path.join(ROOT, "index.html")
CARDS_DIR = os.path.join(ROOT, "assets", "cards")

# 单一系列 9 张金句卡，按文件序号排列
META = {
    "card-1": "用纪律对抗人性",
    "card-2": "买入靠规则，卖出考人性",
    "card-3": "下跌不是失败，停止扣款才是",
    "card-4": "复利前期骗人，后期惊人",
    "card-5": "72 法则与翻倍年数",
    "card-6": "永远不要亏钱",
    "card-7": "市场短期投票机，长期称重机",
    "card-8": "安全边际与睡得安稳",
    "card-9": "能力圈与它的边界",
}

cards = []
for path in sorted(glob.glob(os.path.join(CARDS_DIR, "card-*.jpg"))):
    key = os.path.splitext(os.path.basename(path))[0]
    if key not in META:
        continue
    title = META[key]
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    cards.append({
        "title": title,
        "file": key + ".jpg",
        "src": "data:image/jpeg;base64," + b64,
    })

with open(SRC, encoding="utf-8") as f:
    html = f.read()

marker = "/*__CARDS__*/[]"
if marker not in html:
    raise SystemExit("未找到卡片占位符")

html = html.replace(marker, json.dumps(cards, ensure_ascii=False))

with open(OUT, "w", encoding="utf-8") as f:
    f.write(html)

print("cards:", len(cards))
print("index.html: %.2f MB" % (os.path.getsize(OUT) / 1024 / 1024))
