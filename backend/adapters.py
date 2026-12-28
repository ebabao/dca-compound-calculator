#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据源适配器注册表 + 真实净值序列派生指标。

扩展方式（无需改路由/主流程代码）：
  1. 在 ADAPTERS 注册新解析器（声明所需 roles 与 parse 函数）；
  2. 或在后台「数据源」配置里选择内置适配器 + 自定义 endpoints / endpoint_map /
     metric_map（字段路径映射），即可接入同结构的新源站。
  3. 未知源站未指定 adapter 时：优先按 endpoint_map 角色推断，再按内置默认。

指标口径（不编造）：
  - 源站明确提供的指标优先采用源站值；
  - 源站未提供但可由真实日频净值序列精确计算的指标（区间收益 r6m/r1y/r3y/ytd、
    累计收益 total、年化收益 annual、最大回撤 maxDD、年化波动率 vol、夏普 sharpe、
    卡玛 calmar）按统一口径从序列计算：
      · 区间收益：以 cutoff 日之前（含当日）最后一个交易日净值为基准；
        若序列起点晚于 cutoff（历史不足）返回 None（前端显示「—」）；
      · 年化收益：几何年化 ((末值/初值)^(365.25/自然日跨度) - 1) × 100（跨度 < 30 天返回 None）；
      · 最大回撤：净值相对历史峰值的最大跌幅（负值 %）；
      · 年化波动率：日收益率样本标准差 × √252 × 100（样本 < 30 返回 None）；
      · 夏普比率：日收益率均值/样本标准差 × √252（无风险利率按 0 计，样本 < 30 或标准差为 0 返回 None）；
      · 卡玛比率：年化收益 / |最大回撤|（无回撤或任一缺失返回 None）。
  - 通用净值型支持 series_path 指定净值序列字段；未指定时自动识别常见序列（nav/main/
    fifth/premium/blend/aggressive/strategy 等），以适配多引擎 nav.json。
"""

import math
from datetime import datetime

MAX_POINTS = 1800  # 单条曲线最大点数：近3年日频全保留 + 早期抽稀，兼顾精度与体积


def num(v):
    if v is None or v == "" or v == "—":
        return None
    try:
        f = float(v)
        return round(f, 4) if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _parse_date(s):
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def _shift_months(d, months):
    m = d.month - 1 - months
    y = d.year + m // 12
    m = m % 12 + 1
    day = min(d.day, [31, 29 if y % 4 == 0 and (y % 100 != 0 or y % 400 == 0) else 28,
                      31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1])
    from datetime import date
    return date(y, m, day)


def clean_series(dates, values):
    """清洗为对齐的 (有效日期升序去重后的 dates, nav 列表)，过滤非法净值。"""
    out = []
    for d, v in zip(dates or [], values or []):
        dd = _parse_date(d)
        try:
            fv = None if (v is None or v == "" or v == "—") else float(v)
            if fv is not None and not math.isfinite(fv):
                fv = None
            if fv is not None:
                fv = round(fv, 6)  # 净值序列保留 6 位精度，避免收益/回撤计算舍入噪声
        except (TypeError, ValueError):
            fv = None
        if dd is not None and fv is not None and fv > 0:
            out.append((dd, str(d)[:10], fv))
    out.sort(key=lambda x: x[0])
    # 同日只保留最后一条
    dedup = {}
    for dt, ds, fv in out:
        dedup[ds] = (dt, ds, fv)
    rows = [dedup[k] for k in sorted(dedup.keys())]
    return [r[1] for r in rows], [r[2] for r in rows]


def derive_from_series(dates, values, basis=None):
    """从真实日频净值序列派生指标。返回 {total, r6m, r1y, r3y, ytd, vol, startDate, endDate, days}。

    basis:
      - None / "calendar": 年化按实际自然日 365.25，波动率与夏普按 sqrt(252)（默认，通用口径）
      - "trade250": 与 gv_nav 源站看板口径一致——年化按 250 交易日 (last/first)^(250/n)-1，
        波动率与夏普按 sqrt(250)，卡玛=年化/|最大回撤|。均为真实净值派生，不编造。
    """
    ds, ns = clean_series(dates, values)
    if len(ns) < 2:
        return {}
    first, last = ns[0], ns[-1]
    end_dt = _parse_date(ds[-1])
    start_dt = _parse_date(ds[0])
    trade_basis = basis == "trade250"
    ann_factor = 250.0 if trade_basis else 252.0

    def ret_since(cutoff):
        base = None
        for i, s in enumerate(ds):
            if _parse_date(s) <= cutoff:
                base = ns[i]
            else:
                break
        if base is None or base <= 0:
            return None  # 历史不足，不编造
        return round((last / base - 1.0) * 100.0, 4)

    ytd_cut = datetime(end_dt.year - 1, 12, 31).date()
    # 年化收益（几何年化；trade250 按交易日数，其余按实际自然日；样本 < 30 不推算）
    days = (end_dt - start_dt).days if start_dt and end_dt else None
    annual = None
    if trade_basis:
        if len(ns) >= 30 and first > 0 and last > 0:
            annual = round(((last / first) ** (250.0 / len(ns)) - 1.0) * 100.0, 4)
    elif days and days >= 30 and first > 0 and last > 0:
        annual = round(((last / first) ** (365.25 / days) - 1.0) * 100.0, 4)

    # 最大回撤（相对历史峰值的最大跌幅，负值 %）
    peak = ns[0]
    mdd = 0.0
    for v in ns:
        if v > peak:
            peak = v
        dd = (v / peak - 1.0) * 100.0
        if dd < mdd:
            mdd = dd
    max_dd = round(mdd, 4)

    # 年化波动率 / 夏普（日收益样本标准差 * sqrt(年化因子)，样本 < 30 返回 None）
    vol = None
    sharpe = None
    if len(ns) >= 30:
        rets = [(ns[i] / ns[i - 1] - 1.0) for i in range(1, len(ns)) if ns[i - 1] > 0]
        if len(rets) >= 30:
            mean = sum(rets) / len(rets)
            var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
            sd = math.sqrt(var)
            vol = round(sd * math.sqrt(ann_factor) * 100.0, 4)
            if sd > 0:
                sharpe = round((mean / sd) * math.sqrt(ann_factor), 4)

    # 卡玛比率（年化收益 / |最大回撤|，无回撤不推算）
    calmar = round(annual / abs(max_dd), 4) if (annual is not None and max_dd < 0) else None

    return {
        "total": round((last / first - 1.0) * 100.0, 4),
        "annual": annual,
        "maxDD": max_dd,
        "r6m": ret_since(_shift_months(end_dt, 6)),
        "r1y": ret_since(_shift_months(end_dt, 12)),
        "r3y": ret_since(_shift_months(end_dt, 36)),
        "ytd": ret_since(ytd_cut),
        "vol": vol,
        "sharpe": sharpe,
        "calmar": calmar,
        "startDate": ds[0],
        "endDate": ds[-1],
        "days": days,
    }


def build_curve(dates, values):
    """生成 [{date, v}]（v 为相对区间起点的累计收益%）。近3年全量日频，早期抽稀。"""
    ds, ns = clean_series(dates, values)
    if len(ns) < 2:
        return []
    end_dt = _parse_date(ds[-1])
    c3 = _shift_months(end_dt, 36)
    c5 = _shift_months(end_dt, 60)
    base = ns[0]
    picked_idx = []
    for i, s in enumerate(ds):
        d = _parse_date(s)
        if d >= c3:
            picked_idx.append(i)
        elif d >= c5:
            if i % 2 == 0:
                picked_idx.append(i)
        elif i % 10 == 0:
            picked_idx.append(i)
    for i in (0, len(ns) - 1):
        if i not in picked_idx:
            picked_idx.append(i)
    picked_idx = sorted(set(picked_idx))
    if len(picked_idx) > MAX_POINTS:  # 极端长线仍超限时二次等距抽稀
        stride = math.ceil(len(picked_idx) / MAX_POINTS)
        picked_idx = sorted(set(picked_idx[::stride] + [0, len(ns) - 1]))
    return [{"date": ds[i], "v": round((ns[i] / base - 1.0) * 100.0, 4)} for i in picked_idx]


def _get_path(obj, path):
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _map_metrics(mapping, root):
    """按 {metric_key: 'path' 或 {path, scale, default}} 提取指标。"""
    out = {}
    for k, spec in (mapping or {}).items():
        scale = 1.0
        if isinstance(spec, dict):
            scale = float(spec.get("scale", 1.0))
            spec = spec.get("path")
        raw = _get_path(root, spec)
        v = num(raw)
        if v is None:
            out[k] = None
        else:
            out[k] = round(v * scale, 4)
    return out


REBALANCE_MONTHS = 6  # 所有策略的「最近调仓」统一按最近半年（自然月）


def recent_rebalances(rebalance, as_of, months=REBALANCE_MONTHS, limit=24):
    """统一按最近半年筛选真实调仓记录，按日期降序（最新在前）；无 as_of 时以最新记录日为基准。"""
    rows = [r for r in (rebalance or []) if r.get("date") and _parse_date(r.get("date"))]
    ref = _parse_date(as_of) if as_of else None
    if not ref and rows:
        ref = max(_parse_date(r["date"]) for r in rows)
    if ref:
        cutoff = _shift_months(ref, months)
        rows = [r for r in rows if _parse_date(r["date"]) >= cutoff]
    rows.sort(key=lambda r: r["date"], reverse=True)
    return rows[:limit]


def _finish(metrics, holding, rebalance, dates, values, cached, cdate, label, as_of=None, basis=None):
    drv = derive_from_series(dates, values, basis)
    merged = dict(drv)
    merged.pop("startDate", None)
    merged.pop("endDate", None)
    merged.pop("days", None)
    for k, v in (metrics or {}).items():
        if v is not None:
            merged[k] = v  # 源站明确提供的值优先
        elif k not in merged:
            merged[k] = None
    return {
        "metrics": merged,
        "holding": holding or [],
        "rebalance": recent_rebalances(rebalance, as_of),
        "curve": build_curve(dates, values),
        "asOf": as_of,
        "source": label,
        "cached": bool(cached),
        "cachedDate": cdate if cached else None,
    }


# ---------- 内置解析器 ----------

def parse_nav_metrics(docs, src, cached, cdate, label):
    """源站 nav.json 自带 metrics（百分数口径），roles: nav / signal / meta。"""
    nav = docs.get("nav") or {}
    signal = docs.get("signal") or {}
    meta = docs.get("meta") or {}
    mt = nav.get("metrics") or {}
    default_map = {
        "annual": "metrics.cagr", "maxDD": "metrics.max_drawdown",
        "sharpe": "metrics.sharp", "calmar": "metrics.calmar",
        "total": "metrics.total_return", "ytd": "metrics.ret_ytd",
        "r1y": "metrics.ret_1y", "vol": "metrics.vol_ann",
    }
    mapping = src.get("metric_map") or default_map
    m = _map_metrics(mapping, nav)
    m["r3y"] = None  # 交由派生补齐
    cur = signal.get("current") or signal.get("holdings") or []
    holding = [{"name": x.get("name"),
                "weight": ("%.2f%%" % x["weight"]) if x.get("weight") is not None else None,
                "cumPnl": None} for x in cur]
    # 调仓流水优先用 signal.rebalances（真实历史），回退 decision_date + changed
    if signal.get("rebalances"):
        rb = []
        for r in signal["rebalances"]:
            parts = [r.get("kind"), r.get("names"), r.get("reason")]
            if not any(parts) and r.get("holdings"):
                parts.append("、".join(str(x) for x in r["holdings"]))
            rb.append({"date": r.get("date"),
                       "summary": " · ".join(str(x) for x in parts if x)})
    else:
        rb = [{"date": signal.get("decision_date"), "summary": str(c)}
              for c in (signal.get("changed") or [])]
    as_of = meta.get("as_of") or signal.get("as_of") or nav.get("as_of")
    res = _finish(m, holding, rb, nav.get("dates"), nav.get("nav"), cached, cdate, label, as_of)
    return res


def parse_nav_segments(docs, src, cached, cdate, label):
    """源站 nav.json 含 segments（小数口径）与 strategy 净值，roles: nav / signal / holdings / meta。"""
    nav = docs.get("nav") or {}
    holdings_raw = docs.get("holdings") or {}
    meta = docs.get("meta") or {}
    seg_idx = int(src.get("segment_index", 0))
    segs = nav.get("segments") or []
    seg = segs[seg_idx] if len(segs) > seg_idx else {}

    def pct(v):
        return round(v * 100, 4) if v is not None else None

    m = {"annual": pct(num(seg.get("cagr"))), "maxDD": pct(num(seg.get("mdd"))),
         "sharpe": num(seg.get("sharpe")), "calmar": num(seg.get("calmar")),
         "total": None, "ytd": None, "r1y": None, "r3y": None, "vol": None}
    if src.get("metric_map"):  # 自定义字段映射优先
        m.update(_map_metrics(src["metric_map"], nav))
    positions = holdings_raw.get("positions") or []
    holding = [{"name": p.get("asset"),
                "weight": ("%.0f%%" % (p["weight"] * 100)) if p.get("weight") is not None else None,
                "cumPnl": None} for p in positions]
    sh = num(holdings_raw.get("shelter_weight"))
    if sh:
        holding.append({"name": "国债/避险", "weight": "%.0f%%" % (sh * 100), "cumPnl": None})
    rb = [{"date": r.get("eff_date") or r.get("date"),
           "summary": r.get("target_desc") or r.get("actual") or ""}
          for r in (holdings_raw.get("rebalances") or [])]
    as_of = meta.get("as_of") or holdings_raw.get("as_of") or nav.get("as_of")
    res = _finish(m, holding, rb, nav.get("dates"), nav.get("strategy"), cached, cdate, label, as_of)
    return res


def _pick_series(nav_doc, dates, src):
    """确定净值序列：显式 series_path 优先；未指定时按常见序列名/等长数值数组自动识别。"""
    sp = src.get("series_path")
    if sp:
        vals = _get_path(nav_doc, sp)
        if not isinstance(vals, list) or not vals:
            raise RuntimeError("数据源未找到净值序列 series_path=%s" % sp)
        return vals
    for cand in ("nav", "main", "fifth", "premium", "blend", "aggressive", "strategy", "equity"):
        vals = _get_path(nav_doc, cand)
        if isinstance(vals, list) and len(vals) == len(dates):
            return vals
    for k, vals in nav_doc.items():
        if k == src.get("dates_path", "dates"):
            continue
        if isinstance(vals, list) and len(vals) == len(dates) and vals and isinstance(vals[0], (int, float)):
            return vals
    return []


def parse_generic_nav(docs, src, cached, cdate, label):
    """通用净值适配器：nav 序列路径由 src.series_path 指定（默认 dates，序列自动识别），
    指标由 metric_map 提取 + 真实净值序列派生，持仓/调仓可选路径配置。"""
    nav_doc = docs.get("nav") or {}
    dates_path = src.get("dates_path", "dates")
    dates = _get_path(nav_doc, dates_path) or []
    values = _pick_series(nav_doc, dates, src)
    m = _map_metrics(src.get("metric_map") or {
        "annual": {"path": "metrics.cagr"}, "maxDD": "metrics.max_drawdown",
        "sharpe": "metrics.sharp", "calmar": "metrics.calmar",
        "total": "metrics.total_return", "vol": "metrics.vol_ann",
    }, nav_doc)
    holding = []
    for p in (_get_path(docs.get("holdings") or {}, "positions") or [])[:30]:
        holding.append({"name": p.get("name") or p.get("asset") or p.get("symbol"),
                        "weight": p.get("weight"), "cumPnl": None})
    meta = docs.get("meta") or {}
    curve = build_curve(dates, values)
    as_of = meta.get("as_of") or nav_doc.get("as_of") or (curve[-1]["date"] if curve else None)
    res = _finish(m, holding, [], dates, values, cached, cdate, label, as_of,
                  basis=src.get("metric_basis"))
    return res


def parse_gv_rotation(docs, src, cached, cdate, label):
    """成长价值轮动（gv_nav）多引擎解析器：复用通用净值派生 + 从 signal.json 解析真实仓位与最近切换。

    标的口径来自源站 meta.json.price_convention：
      价值腿 = 红利低波ETF(512890)；成长腿 = 创业板ETF(159915) 50% + 科创50ETF(588000) 50%。
    源站仅给出最近一次切换日期 last_change，不编造历史调仓明细。
    """
    res = parse_generic_nav(docs, src, cached, cdate, label)
    signal = docs.get("signal") or {}
    meta = docs.get("meta") or {}
    eng_key = src.get("series_path") or "blend"
    eng = (signal.get("engines") or {}).get(eng_key) or {}
    gw = num(eng.get("growth_weight"))
    vw = num(eng.get("value_weight"))
    holding = []
    if vw is not None and vw > 0:
        holding.append({"name": "红利低波ETF(512890)",
                        "weight": "%.2f%%" % (vw * 100), "cumPnl": None})
    if gw is not None and gw > 0:
        holding.append({"name": "创业板ETF(159915)",
                        "weight": "%.2f%%" % (gw * 50), "cumPnl": None})
        holding.append({"name": "科创50ETF(588000)",
                        "weight": "%.2f%%" % (gw * 50), "cumPnl": None})
    as_of = meta.get("as_of") or signal.get("as_of") or res.get("asOf")
    res["asOf"] = as_of
    # 调仓流水：flow.json 中该引擎的真实切换记录 + signal.last_change 补首条，统一按最近半年筛选
    flow = docs.get("flow") or {}
    rebalance = [{"date": r["date"],
                  "summary": " · ".join(x for x in (r.get("action"), r.get("target")) if x)}
                 for r in (flow.get("rows") or [])
                 if r.get("engine") == eng_key and _parse_date(r.get("date"))]
    lc = eng.get("last_change")
    if lc and _parse_date(lc) and all(x["date"] != lc for x in rebalance):
        summary = " · ".join(x for x in (eng.get("action"), eng.get("target")) if x)
        rebalance.append({"date": lc, "summary": summary})
    res["holding"] = holding
    res["rebalance"] = recent_rebalances(rebalance, as_of or flow.get("as_of"))
    return res


ADAPTERS = {
    "nav_metrics": {
        "label": "净值+指标型（nav.json 带 metrics，百分数口径）",
        "roles": ["nav", "signal", "meta"],
        "default_endpoints": ["nav.json", "signal.json", "meta.json"],
        "parse": parse_nav_metrics,
    },
    "nav_segments": {
        "label": "分段净值型（nav.json 含 segments/strategy，小数口径）",
        "roles": ["nav", "signal", "holdings", "meta"],
        "default_endpoints": ["nav.json", "signal.json", "holdings.json", "meta.json"],
        "parse": parse_nav_segments,
    },
    "generic_nav": {
        "label": "通用净值型（可配 series_path/dates_path/metric_map，支持多序列自动识别与真实净值派生指标）",
        "roles": ["nav"],
        "default_endpoints": ["nav.json"],
        "parse": parse_generic_nav,
    },
    "gv_rotation": {
        "label": "成长价值轮动多引擎型（nav 多序列 + signal 真实仓位 + flow 最近半年调仓流水，指标由真实净值派生）",
        "roles": ["nav", "signal", "flow", "meta"],
        "default_endpoints": ["nav.json", "signal.json", "flow.json", "meta.json"],
        "parse": parse_gv_rotation,
    },
}


def resolve_adapter_id(src):
    if src.get("adapter"):
        return src["adapter"]
    if src["id"] == "srn":
        return "nav_metrics"
    if src["id"] == "srnav":
        return "nav_segments"
    # 未指定：若端点含 segments 数据源特征不明时回退通用净值型
    return "generic_nav"


def endpoints_for(src, adapter):
    """endpoint_map（角色->文件）优先，其次按 roles 顺序映射 endpoints 列表。"""
    roles = adapter["roles"]
    emap = src.get("endpoint_map")
    if isinstance(emap, dict) and emap:
        return {r: emap[r] for r in roles if emap.get(r)}
    eps = src.get("endpoints") or adapter["default_endpoints"]
    out = {}
    for i, r in enumerate(roles):
        if i < len(eps) and eps[i]:
            out[r] = eps[i]
    return out


def build_from_docs(src, docs, cached, cdate):
    aid = resolve_adapter_id(src)
    adapter = ADAPTERS.get(aid)
    if not adapter:
        raise RuntimeError("未知适配器: %s" % aid)
    label = src.get("source") or src.get("base_url")
    return adapter["parse"](docs, src, cached, cdate, label)


def cacheable_docs(src, docs):
    """缓存原始响应（裁剪大数组以外的冗余字段不做假设：直接全量存原始 JSON 更通用）。"""
    return docs


def docs_from_legacy_cache(sid, entry):
    """兼容旧版缓存结构（按角色还原 docs），保证 7 天内的历史真实缓存仍可用。"""
    if isinstance(entry, dict) and isinstance(entry.get("docs"), dict):
        return entry["docs"]
    if not isinstance(entry, dict):
        return None
    if "nav" in entry:
        docs = {"nav": entry.get("nav") or {}, "signal": entry.get("signal") or {},
                "meta": entry.get("meta") or {}}
        if "holdings" in entry:
            docs["holdings"] = entry.get("holdings") or {}
        return docs
    return None
