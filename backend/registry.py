#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略商城可扩展注册表：指标字典、默认指标布局、说明字段模板、真相源校验。

扩展原则：
  - 新增指标只需在 METRICS 注册一项（key/label/unit/digits/desc/group/color），
    前端详情页按 metricMeta + layout 动态渲染，无需改页面结构代码；
  - 页面指标分组布局由真相源 truth["ui"]["layout"] 决定（后台可配），未配置时用 DEFAULT_LAYOUT；
  - 策略说明 spec 为开放式「键 -> 值」字典，键可任意扩展，前端按键值列表原样展示。
"""

# color: sign(正涨负跌) / neg(数值本身越低越安全，如回撤，按源值着色) / neutral
METRICS = {
    "annual": {"label": "年化收益", "unit": "%", "digits": 2, "group": "core", "color": "sign",
               "desc": "每年平均增值幅度，数字越高越赚"},
    "total": {"label": "累计收益", "unit": "%", "digits": 2, "group": "core", "color": "sign",
              "desc": "策略自起始净值以来的累计涨跌幅度"},
    "maxDD": {"label": "最大回撤", "unit": "%", "digits": 2, "group": "core", "color": "neg",
              "desc": "最大亏损幅度，越小越安全"},
    "vol": {"label": "波动率", "unit": "%", "digits": 2, "group": "core", "color": "sign",
            "desc": "组合活跃程度，越高代表波动越大"},
    "sharpe": {"label": "夏普比率", "unit": "", "digits": 2, "group": "core", "color": "sign",
               "desc": "每承担1份风险，赚了多少收益"},
    "calmar": {"label": "卡玛比率", "unit": "", "digits": 2, "group": "core", "color": "sign",
               "desc": "年化收益与最大回撤的比值"},
    "r6m": {"label": "近6月", "unit": "%", "digits": 2, "group": "recent", "color": "sign",
            "desc": "近6个自然月区间收益"},
    "r1y": {"label": "近1年", "unit": "%", "digits": 2, "group": "recent", "color": "sign",
            "desc": "近1个自然年区间收益"},
    "r3y": {"label": "近3年", "unit": "%", "digits": 2, "group": "recent", "color": "sign",
            "desc": "近3个自然年区间收益"},
    "ytd": {"label": "今年以来", "unit": "%", "digits": 2, "group": "recent", "color": "sign",
            "desc": "本自然年以来的区间收益"},
}

# 历史业绩默认引用已有指标键，展示标签由 label_override 指定（不新增重复键，保持 metrics 单一事实）
DEFAULT_LAYOUT = {
    "core": ["annual", "total", "maxDD", "vol", "sharpe", "calmar"],
    "recent": ["r6m", "r1y", "r3y", "ytd"],
    "history": [
        {"key": "total", "label": "总收益"},
        {"key": "annual", "label": "年化收益"},
        {"key": "calmar", "label": "收益回撤比"},
        {"key": "maxDD", "label": "最大回撤"},
    ],
}

# 策略说明推荐键（用于后台一键补齐模板；值为 None 时前端显示「—」，不编造）
SPEC_PRESET_KEYS = ["所用策略", "选股逻辑", "适合环境", "参考观察周期", "参考测算资金", "回撤承受范围"]

# 策略可选基础字段白名单之外的扩展字段：spec/ui 校验规则
def validate_truth(truth):
    """轻量 schema 校验，非法抛出 ValueError（由 API 转为 422）。"""
    if not isinstance(truth, dict):
        raise ValueError("真相源必须是对象")
    if not isinstance(truth.get("strategies"), list):
        raise ValueError("strategies 必须是列表")
    ids = set()
    for i, s in enumerate(truth["strategies"]):
        if not isinstance(s, dict):
            raise ValueError("第 %d 个策略不是对象" % (i + 1))
        for k in ("id", "name", "group"):
            if not s.get(k):
                raise ValueError("策略 %d 缺少 %s" % (i + 1, k))
        if s["id"] in ids:
            raise ValueError("策略 id 重复: %s" % s["id"])
        ids.add(s["id"])
        spec = s.get("spec")
        if spec is not None:
            if not isinstance(spec, dict):
                raise ValueError("策略 %s 的 spec 必须是键值对象" % s["id"])
            for k, v in spec.items():
                if v is not None and not isinstance(v, (str, int, float)):
                    raise ValueError("策略 %s spec.%s 的值必须是字符串或数字" % (s["id"], k))
    ui = truth.get("ui")
    if ui is not None:
        if not isinstance(ui, dict):
            raise ValueError("ui 配置必须是对象")
        layout = ui.get("layout")
        if layout is not None:
            if not isinstance(layout, dict):
                raise ValueError("ui.layout 必须是对象")
            for g in ("core", "recent"):
                if g in layout and not isinstance(layout[g], list):
                    raise ValueError("ui.layout.%s 必须是指标键数组" % g)
            if "history" in layout and not isinstance(layout["history"], list):
                raise ValueError("ui.layout.history 必须是列表")


def build_ui(truth):
    """生成前端展示配置：指标字典 + 布局（真相源 ui.layout 覆盖默认）。"""
    ui = (truth or {}).get("ui") or {}
    layout = ui.get("layout") or DEFAULT_LAYOUT
    # 只暴露有效指标元数据，未知 key 前端安全跳过
    meta = {k: dict(v) for k, v in METRICS.items()}
    clean_layout = {
        "core": [k for k in (layout.get("core") or []) if k in METRICS],
        "recent": [k for k in (layout.get("recent") or []) if k in METRICS],
        "history": [],
    }
    for item in (layout.get("history") or []):
        if isinstance(item, str) and item in METRICS:
            clean_layout["history"].append({"key": item, "label": METRICS[item]["label"]})
        elif isinstance(item, dict) and item.get("key") in METRICS:
            clean_layout["history"].append({
                "key": item["key"],
                "label": item.get("label") or METRICS[item["key"]]["label"],
            })
    return {"metricMeta": meta, "layout": clean_layout}
