#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
aiorme 天气历史采集器 v1.0
只依赖 Python 标准库，不需要安装任何包。

  python3 collect.py            采集一次，写入 data/YYYY-MM-DD.json
  python3 collect.py --report   分析已有数据，打印配对报告

零成本源：Open-Meteo 三模型 + 中国气象局 nmc 公开接口，均免密钥、不消耗任何 API 配额。
"""
import glob
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))
# 坐标与站点不写进仓库：由 Actions secret 注入（AIORME_LAT / AIORME_LON / AIORME_STATION）。
# 缺任何一项直接退出，不猜默认值——猜错坐标等于把观测记到别人家门口。
def _need(name):
    v = os.environ.get(name, "").strip()
    if not v:
        sys.exit("缺少环境变量 " + name + "（坐标/站点不进仓库，必须由 secret 注入）")
    return v

LAT = float(_need("AIORME_LAT"))
LON = float(_need("AIORME_LON"))
NMC_STATION = _need("AIORME_STATION")
MODELS = ["ecmwf_ifs025", "icon_seamless", "gfs_seamless"]
DATA_DIR = os.environ.get("WXDATA") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
UA = "aiorme-collect/1.0 (personal weather record)"

BUCKETS = [("0-6h", 0, 6), ("6-12h", 6, 12), ("12-24h", 12, 24),
           ("24-48h", 24, 48), ("48h+", 48, 10 ** 9)]


def log(*a):
    print(*a, flush=True)


# ---------------- 采集 ----------------

def http_json(url, timeout=25, retry=2):
    last = None
    for i in range(retry + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last = e
            if i < retry:
                time.sleep(2 + i * 3)
    raise last


def fetch_forecast():
    q = urllib.parse.urlencode({
        "latitude": LAT, "longitude": LON,
        "hourly": "temperature_2m,relative_humidity_2m,precipitation,wind_speed_10m",
        "models": ",".join(MODELS),
        "forecast_days": 3,
        "timezone": "Asia/Shanghai",
    })
    raw = http_json("https://api.open-meteo.com/v1/forecast?" + q)
    h = raw.get("hourly") or {}
    times = h.get("time") or []
    out = {}
    for m in MODELS:
        t_key = "temperature_2m_" + m
        if t_key not in h:
            log("  [warn] %s 无温度字段，跳过" % m)
            continue
        r_key = "relative_humidity_2m_" + m
        p_key = "precipitation_" + m
        w_key = "wind_speed_10m_" + m
        series = {}
        for i, ts0 in enumerate(times):
            tv = h[t_key][i]
            if tv is None:
                continue
            ts = ts0.replace("T", " ")[:16]
            series[ts] = {
                "t": round(float(tv), 1),
                "rh": h.get(r_key, [None] * len(times))[i],
                "p": h.get(p_key, [None] * len(times))[i],
                "w": h.get(w_key, [None] * len(times))[i],
            }
        out[m] = series
    return out


def fetch_obs():
    raw = http_json("https://www.nmc.cn/rest/weather?stationid=" + NMC_STATION)
    d = (raw.get("data") or {})
    series = {}
    for row in (d.get("passedchart") or []):
        ts = (row.get("time") or "")[:16]
        t = row.get("temperature")
        if not ts or t is None:
            continue
        series[ts] = {
            "t": round(float(t), 1),
            "rh": row.get("humidity"),
            "p": row.get("rain1h"),
            "w": row.get("windSpeed"),
        }
    real = d.get("real") or {}
    rw = real.get("weather") or {}
    return {
        "series": series,
        "real": {
            "publish_time": real.get("publish_time"),
            "t": rw.get("temperature"),
            "rh": rw.get("humidity"),
            "p": rw.get("rain"),
            "w": (real.get("wind") or {}).get("speed"),
            "text": rw.get("info"),
        },
    }


def collect():
    now = datetime.now(TZ)
    fetch_ts = now.strftime("%Y-%m-%d %H:%M")
    day = now.strftime("%Y-%m-%d")
    log("[采集] " + fetch_ts)

    forecast = {}
    try:
        forecast = fetch_forecast()
        log("  Open-Meteo: %d 条预报（%d 模型）"
            % (sum(len(v) for v in forecast.values()), len(forecast)))
    except Exception as e:
        log("  [FAIL] Open-Meteo: %s" % e)

    obs = {"series": {}, "real": {}}
    try:
        obs = fetch_obs()
        log("  nmc: %d 条逐小时实测 + %s" % (
            len(obs["series"]),
            "1 条当前实况" if obs["real"].get("t") is not None else "0 条当前实况"))
    except Exception as e:
        log("  [FAIL] nmc: %s" % e)

    if not forecast and not obs["series"]:
        log("  两个源都失败，本次不写文件")
        return 1

    snap = {"fetch_ts": fetch_ts, "lat": LAT, "lon": LON,
            "forecast": forecast, "obs": obs["series"], "real": obs["real"]}

    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, day + ".json")
    records = []
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                records = json.load(f)
            if not isinstance(records, list):
                records = []
        except Exception:
            records = []
    records = [r for r in records if r.get("fetch_ts") != fetch_ts]
    records.append(snap)
    records.sort(key=lambda r: r.get("fetch_ts", ""))

    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)

    log("  [OK] %s  快照 %d 个  %.1f KB"
        % (os.path.basename(path), len(records), os.path.getsize(path) / 1024.0))
    return 0


# ---------------- 分析 ----------------

def parse(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M")
    except Exception:
        return None


def load_all(days=None):
    files = sorted(glob.glob(os.path.join(DATA_DIR, "*.json")))
    if days:
        files = files[-days:]
    snaps = []
    for fp in files:
        try:
            with open(fp, "r", encoding="utf-8") as f:
                snaps.extend(json.load(f))
        except Exception as e:
            log("跳过 %s: %s" % (os.path.basename(fp), e))
    snaps.sort(key=lambda s: s.get("fetch_ts", ""))
    return snaps


def build_obs(snaps):
    obs = {}
    for s in snaps:
        for ts, v in (s.get("obs") or {}).items():
            if v.get("t") is not None:
                obs[ts] = v["t"]
    return obs


def build_pairs(snaps, obs):
    pairs = []
    for s in snaps:
        f = parse(s.get("fetch_ts") or "")
        if not f:
            continue
        for model, series in (s.get("forecast") or {}).items():
            for ts, v in series.items():
                t = parse(ts)
                if not t or ts not in obs:
                    continue
                lead = int(round((t - f).total_seconds() / 3600))
                if lead < 0:
                    continue
                pairs.append((model, lead, v["t"], obs[ts], f.strftime("%m-%d")))
    return pairs


def report():
    snaps = load_all()
    if not snaps:
        log("data/ 下没有数据，先跑 python3 collect.py")
        return 1

    n_fc = sum(len(sr) for s in snaps for sr in (s.get("forecast") or {}).values())
    obs = build_obs(snaps)
    pairs = build_pairs(snaps, obs)

    log("快照 %d 个（%s → %s）" % (len(snaps), snaps[0]["fetch_ts"], snaps[-1]["fetch_ts"]))
    log("预报 %d 条 / 实况 %d 个时刻 / 可配对 %d 对" % (n_fc, len(obs), len(pairs)))

    if not pairs:
        log("")
        log("还没有可配对的样本。")
        log("原因：预报是未来 72 小时，实况要等时间走过去才产生。")
        log("保持每天至少跑一次，明天开始就会有样本。")
        try:
            make_day_chart(snaps, obs, os.path.join(CHART_DIR, "day.svg"))
            make_trend_chart([], os.path.join(CHART_DIR, "trend.svg"))
            make_heat_chart([], os.path.join(CHART_DIR, "heat.svg"))
            write_markdown(snaps, obs, [], {}, {})
            log("图表与 REPORT.md 已生成")
        except Exception as e:
            log("[warn] 图表生成失败：%s" % e)
        return 0

    log("")
    log("—— 各源全样本（℃）——")
    log("%-18s%6s%9s%8s%8s" % ("源", "样本", "平均偏差", "MAE", "最大误差"))
    by_src = {}
    for model, lead, ft, ot, _d in pairs:
        by_src.setdefault(model, []).append(ft - ot)
    for m in sorted(by_src):
        e = by_src[m]
        log("%-18s%6d%+9.2f%8.2f%8.2f" % (
            m, len(e), sum(e) / len(e),
            sum(abs(x) for x in e) / len(e), max(abs(x) for x in e)))

    log("")
    log("—— 按提前量分桶 MAE（℃）——")
    log("%-18s%s" % ("源", "".join("%8s" % b[0] for b in BUCKETS)))
    agg = {}
    for model, lead, ft, ot, _d in pairs:
        b = next((nm for nm, lo, hi in BUCKETS if lo <= lead < hi), None)
        if b:
            agg.setdefault(model, {}).setdefault(b, []).append(abs(ft - ot))
    for m in sorted(agg):
        row = ""
        for nm, _, _ in BUCKETS:
            v = agg[m].get(nm)
            row += "%8s" % (("%.2f" % (sum(v) / len(v))) if v else "-")
        log("%-18s%s" % (m, row))
    log("  样本 <10 的格子仅示结构，无统计意义。")

    if len(pairs) >= 20:
        best = min(by_src, key=lambda m: sum(abs(x) for x in by_src[m]) / len(by_src[m]))
        log("")
        log("当前 MAE 最低：%s（%.2f℃，n=%d）" % (
            best, sum(abs(x) for x in by_src[best]) / len(by_src[best]), len(by_src[best])))

    # 图表
    try:
        make_day_chart(snaps, obs, os.path.join(CHART_DIR, "day.svg"))
        make_trend_chart(pairs, os.path.join(CHART_DIR, "trend.svg"))
        make_heat_chart(pairs, os.path.join(CHART_DIR, "heat.svg"))
        log("图表已生成：day.svg / trend.svg / heat.svg")
    except Exception as e:
        log("[warn] 图表生成失败：%s" % e)

    # Markdown
    try:
        write_markdown(snaps, obs, pairs, by_src, agg)
        log("REPORT.md 已更新")
    except Exception as e:
        log("[warn] REPORT.md 生成失败：%s" % e)
    return 0


BLOCKS = "▁▂▃▄▅▆▇█"


def _spark(vals, lo, hi):
    span = (hi - lo) or 1.0
    out = []
    for v in vals:
        k = int((v - lo) / span * 7.999)
        out.append(BLOCKS[max(0, min(7, k))])
    return "".join(out)


def make_spark(snaps, obs):
    """纯文本迷你折线，任何环境都能显示。"""
    last = snaps[-1]
    now = parse(last.get("fetch_ts") or "")
    if not now:
        return ""
    o_ts = sorted(obs.keys())[-24:]
    o_vals = [obs[t] for t in o_ts]
    fut = []
    for m in MODELS:
        sr = (last.get("forecast") or {}).get(m) or {}
        pts = []
        for t, v in sr.items():
            tt = parse(t)
            if tt and now < tt <= now + timedelta(hours=24) and v.get("t") is not None:
                pts.append((tt, v["t"]))
        pts.sort()
        fut.append((m, [v for _, v in pts]))
    fvals = [v for _, vs in fut for v in vs]
    if not o_vals and not fvals:
        return ""
    L = ["```"]
    if o_vals:
        lo, hi = min(o_vals), max(o_vals)
        L.append("过去24h %.1f–%.1f℃" % (lo, hi))
        L.append("实况  " + _spark(o_vals, lo, hi))
    if fvals:
        lo, hi = min(fvals), max(fvals)
        L.append("")
        L.append("未来24h %.1f–%.1f℃" % (lo, hi))
        name = {"ecmwf_ifs025": "欧", "icon_seamless": "德", "gfs_seamless": "美"}
        for m, vs in fut:
            if vs:
                L.append("%s %s" % (name.get(m, m[:2]), _spark(vs, lo, hi)))
    L.append("```")
    return "\n".join(L)


def write_markdown(snaps, obs, pairs, by_src, agg):
    path = os.path.join(CHART_DIR, "REPORT.md")
    now = datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
    L = []
    L.append("# 天气配对报告")
    L.append("")
    last = snaps[-1] if snaps else {}
    nfc = sum(len(v or {}) for v in (last.get("forecast") or {}).values())
    L.append("更新 %s" % (last.get("fetch_ts") or now))
    L.append("")
    L.append("快照 %d · 预报 %d · 实况 %d · 配对 %d" % (len(snaps), nfc, len(obs), len(pairs)))
    L.append("")
    L.append("## 今天：实况与三模型")
    L.append("")
    sp = make_spark(snaps, obs)
    if sp:
        L.append(sp)
        L.append("")
    L.append("")
    if pairs:
        last_day = sorted({p[4] for p in pairs})[-1]
        todays = [p for p in pairs if p[4] == last_day]
        if todays:
            m = {}
            for model, lead, ft, ot, d in todays:
                m.setdefault(model, []).append(abs(ft - ot))
            best = min(m, key=lambda k: sum(m[k]) / len(m[k]))
            nm = PALETTE.get(best, ("", best))[1]
            L.append("**%s 最准**：平均偏 %.2f℃，样本 %d 对。" % (
                nm, sum(m[best]) / len(m[best]), len(m[best])))
            L.append("")
    if pairs:
        L.append("## 明细")
        L.append("")
        L.append("| 源 | 样本 | 平均偏差 | MAE | 最大误差 |")
        L.append("|---|---|---|---|---|")
        for mm in sorted(by_src):
            e = by_src[mm]
            L.append("| %s | %d | %+.2f | %.2f | %.2f |" % (
                PALETTE.get(mm, ("", mm))[1], len(e), sum(e) / len(e),
                sum(abs(x) for x in e) / len(e), max(abs(x) for x in e)))
    else:
        L.append("## 配对进展")
        L.append("")
        L.append("0 / 10 对　预报覆盖 72 小时，实况要等时间走过去才产生。")
        L.append("")
        L.append("明天这个位置会出现第一行误差数字。")
    L.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))



C_BG = "#ffffff"
C_GRID = "#e6e8eb"
C_AXIS = "#9aa0a6"
C_TXT = "#3c4043"
C_MUTED = "#80868b"

PALETTE = {
    "ecmwf_ifs025": ("#1a73e8", "ECMWF"),
    "icon_seamless": ("#e8710a", "ICON"),
    "gfs_seamless": ("#188038", "GFS"),
}
C_OBS = "#202124"


def _esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _nice(v):
    """保留一位小数，去掉 .0"""
    if v is None:
        return "-"
    return ("%.1f" % v).rstrip("0").rstrip(".")


def line_chart(series, title="", ylab="", w=760, h=340,
               pad_l=44, pad_r=14, pad_t=48, pad_b=44,
               ymin=None, ymax=None, vline=None, note="", x_ticks=None):
    """series: [{"name","color","points":[(x,y)...],"dash":bool,"bold":bool,"x":[...]}]"""
    pts_all = [p for s in series for p in s["points"]]
    if not pts_all:
        return None
    xs = [p[0] for p in pts_all]
    ys = [p[1] for p in pts_all]
    x0, x1 = min(xs), max(xs)
    if x1 - x0 < 1e-9:
        x1 = x0 + 1
    lo = min(ys) if ymin is None else ymin
    hi = max(ys) if ymax is None else ymax
    if hi - lo < 1e-9:
        hi = lo + 1
    pad = (hi - lo) * 0.12
    lo = math.floor(lo - pad)
    hi = math.ceil(hi + pad)

    iw = w - pad_l - pad_r
    ih = h - pad_t - pad_b

    def sx(x):
        return pad_l + (x - x0) / (x1 - x0) * iw

    def sy(y):
        return pad_t + ih - (y - lo) / (hi - lo) * ih

    out = []
    out.append('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
               'viewBox="0 0 %d %d" font-family="-apple-system,BlinkMacSystemFont,'
               'Segoe UI,Helvetica,Arial,sans-serif">' % (w, h, w, h))
    out.append('<rect width="%d" height="%d" fill="%s"/>' % (w, h, C_BG))

    if title:
        out.append('<text x="%d" y="24" font-size="14" font-weight="600" fill="%s">%s</text>'
                   % (pad_l, C_TXT, _esc(title)))
    if ylab:
        out.append('<text x="%d" y="24" font-size="11" fill="%s" text-anchor="end">%s</text>'
                   % (w - pad_r, C_MUTED, _esc(ylab)))

    # 横向网格 + y 轴刻度
    steps = 4
    for i in range(steps + 1):
        yv = lo + (hi - lo) * i / steps
        yy = sy(yv)
        out.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="%s" stroke-width="1"/>'
                   % (pad_l, yy, w - pad_r, yy, C_GRID))
        out.append('<text x="%d" y="%.1f" font-size="10" fill="%s" text-anchor="end">%s</text>'
                   % (pad_l - 6, yy + 3.5, C_MUTED, _nice(yv)))
    # y 轴
    out.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-width="1"/>'
               % (pad_l, pad_t, pad_l, pad_t + ih, C_AXIS))

    # 竖直参考线（现在）
    if vline is not None and x0 <= vline <= x1:
        vx = sx(vline)
        out.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="#dadce0" '
                   'stroke-width="1" stroke-dasharray="4,4"/>' % (vx, pad_t, vx, pad_t + ih))
        out.append('<text x="%.1f" y="%d" font-size="10" fill="%s" text-anchor="middle">现在</text>'
                   % (vx, pad_t + ih + 16, C_MUTED))

    # x 轴刻度
    if x_ticks:
        for xv, lbl in x_ticks:
            if x0 <= xv <= x1:
                tx = sx(xv)
                out.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="%s" stroke-width="1"/>'
                           % (tx, pad_t + ih, tx, pad_t + ih + 4, C_AXIS))
                out.append('<text x="%.1f" y="%d" font-size="10" fill="%s" text-anchor="middle">%s</text>'
                           % (tx, pad_t + ih + 16, C_MUTED, _esc(lbl)))

    # 折线
    for s in series:
        pts = s["points"]
        if len(pts) < 2:
            continue
        d = " ".join("%s%.1f,%.1f" % ("M" if i == 0 else "L", sx(x), sy(y))
                     for i, (x, y) in enumerate(pts))
        out.append('<path d="%s" fill="none" stroke="%s" stroke-width="%s" '
                   'stroke-linejoin="round" stroke-linecap="round"%s/>'
                   % (d, s["color"], "2.6" if s.get("bold") else "1.8",
                      ' stroke-dasharray="5,3"' if s.get("dash") else ""))

    # 图例
    lx = pad_l
    ly = h - 6
    for s in series:
        out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="2.4"/>'
                   % (lx, ly - 4, lx + 16, ly - 4, s["color"]))
        out.append('<text x="%.1f" y="%.1f" font-size="10" fill="%s">%s</text>'
                   % (lx + 21, ly, C_TXT, _esc(s["name"])))
        lx += 26 + len(s["name"]) * 6.4

    if note:
        out.append('<text x="%d" y="%d" font-size="10" fill="%s" text-anchor="end">%s</text>'
                   % (w - pad_r, h - 8, C_MUTED, _esc(note)))

    out.append("</svg>")
    return "\n".join(out)


def heat_table(rows, cols, cells, title="", note=""):
    """rows: 源名列表; cols: 桶名列表; cells: {(r,c): (mae, n)}"""
    cw, ch = 118, 42
    lw = 132
    top = 64
    w = lw + cw * len(cols) + 16
    h = top + ch * len(rows) + 30
    out = []
    out.append('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
               'viewBox="0 0 %d %d" font-family="-apple-system,BlinkMacSystemFont,'
               'Segoe UI,Helvetica,Arial,sans-serif">' % (w, h, w, h))
    out.append('<rect width="%d" height="%d" fill="%s"/>' % (w, h, C_BG))
    out.append('<text x="8" y="24" font-size="14" font-weight="600" fill="%s">%s</text>'
               % (C_TXT, _esc(title)))

    for j, c in enumerate(cols):
        cx = lw + cw * j + cw / 2
        out.append('<text x="%.1f" y="%.1f" font-size="11" fill="%s" text-anchor="middle">%s</text>'
                   % (cx, top - 10, C_MUTED, _esc(c)))

    vals = [v[0] for v in cells.values() if v[0] is not None]
    vmax = max(vals) if vals else 1.0
    vmin = min(vals) if vals else 0.0

    for i, r in enumerate(rows):
        y = top + ch * i
        out.append('<text x="%d" y="%.1f" font-size="11" fill="%s">%s</text>'
                   % (8, y + ch / 2 + 4, C_TXT, _esc(r)))
        for j, c in enumerate(cols):
            x = lw + cw * j
            mae, n = cells.get((r, c), (None, 0))
            if mae is None or n == 0:
                out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="3" '
                           'fill="#f6f7f8" stroke="#eceef0"/>' % (x + 1, y + 1, cw - 3, ch - 3))
                out.append('<text x="%.1f" y="%.1f" font-size="11" fill="#c0c4c8" '
                           'text-anchor="middle">-</text>' % (x + cw / 2, y + ch / 2 + 4))
                continue
            t = 0.0 if vmax <= vmin else (mae - vmin) / (vmax - vmin)
            t = max(0.0, min(1.0, t))
            # 绿(好) -> 黄 -> 红(差)
            if t < 0.5:
                k = t / 0.5
                r1, g1, b1 = 232, 245, 233
                r2, g2, b2 = 255, 235, 200
            else:
                k = (t - 0.5) / 0.5
                r1, g1, b1 = 255, 235, 200
                r2, g2, b2 = 253, 214, 209
            rr = int(r1 + (r2 - r1) * k)
            gg = int(g1 + (g2 - g1) * k)
            bb = int(b1 + (b2 - b1) * k)
            out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="3" fill="rgb(%d,%d,%d)"/>'
                       % (x + 1, y + 1, cw - 3, ch - 3, rr, gg, bb))
            out.append('<text x="%.1f" y="%.1f" font-size="13" font-weight="600" '
                       'fill="#202124" text-anchor="middle">%.2f</text>'
                       % (x + cw / 2, y + ch / 2 + 1, mae))
            out.append('<text x="%.1f" y="%.1f" font-size="9" fill="#5f6368" '
                       'text-anchor="middle">n=%d</text>' % (x + cw / 2, y + ch / 2 + 14, n))

    if note:
        out.append('<text x="8" y="%d" font-size="10" fill="%s">%s</text>'
                   % (h - 10, C_MUTED, _esc(note)))
    out.append("</svg>")
    return "\n".join(out)


# ---------------- 图表 ----------------

CHART_DIR = DATA_DIR.rsplit("/", 1)[0] if "/" in DATA_DIR else "."


def _empty_svg(title, msg, w=760, h=180):
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
            'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Helvetica,Arial,sans-serif">'
            '<rect width="%d" height="%d" fill="%s"/>'
            '<rect x="12" y="12" width="%d" height="%d" rx="8" fill="#f8f9fa" stroke="#e8eaed"/>'
            '<text x="%d" y="%d" font-size="14" font-weight="600" fill="%s" text-anchor="middle">%s</text>'
            '<text x="%d" y="%d" font-size="12" fill="%s" text-anchor="middle">%s</text></svg>'
            ) % (w, h, w, h, w, h, C_BG, w - 24, h - 24,
                 w // 2, h // 2 - 6, C_TXT, _esc(title),
                 w // 2, h // 2 + 18, C_MUTED, _esc(msg))


def make_day_chart(snaps, obs, path):
    """过去 24h 实况 + 未来 24h 三模型"""
    last = snaps[-1]
    now = parse(last.get("fetch_ts") or "")
    if not now:
        return
    base_t = now - timedelta(hours=24)

    def h(ts):
        t = parse(ts)
        return None if not t else (t - base_t).total_seconds() / 3600.0

    series = []
    o = sorted((h(k), v) for k, v in obs.items())
    o = [(x, y) for x, y in o if x is not None and 0 <= x <= 48]
    if len(o) >= 2:
        series.append({"name": "实况", "color": C_OBS, "points": o, "bold": True})
    for m in MODELS:
        sr = (last.get("forecast") or {}).get(m) or {}
        pts = sorted((h(k), v.get("t")) for k, v in sr.items())
        pts = [(x, y) for x, y in pts if x is not None and y is not None and 0 <= x <= 48]
        if len(pts) >= 2:
            col, nm = PALETTE.get(m, ("#999", m))
            series.append({"name": nm, "color": col, "points": pts})

    if len(series) < 2:
        svg = _empty_svg("今日曲线", "数据不足，等待下一次采集")
    else:
        ticks = [(i, (base_t + timedelta(hours=i)).strftime("%H时")) for i in range(0, 49, 6)]
        svg = line_chart(series,
                         title="成都温度：过去 24 小时实况 + 未来 24 小时预报",
                         ylab="℃", vline=24, note="竖虚线＝现在", x_ticks=ticks, h=320)
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg or "")


def make_trend_chart(pairs, path):
    """按天聚合 MAE，最近 7 天"""
    if not pairs:
        svg = _empty_svg("近 7 天趋势", "还没有配对样本，明天开始长出来")
    else:
        daily = {}
        for model, lead, ft, ot, d in pairs:
            daily.setdefault(d, {}).setdefault(model, []).append(abs(ft - ot))
        dates = sorted(daily)[-7:]
        series = []
        for m in MODELS:
            col, nm = PALETTE.get(m, ("#999", m))
            pts = []
            for i, d in enumerate(dates):
                v = (daily.get(d) or {}).get(m)
                if v:
                    pts.append((i, sum(v) / len(v)))
            if len(pts) >= 2:
                series.append({"name": nm, "color": col, "points": pts})
        if series:
            ticks = [(i, d) for i, d in enumerate(dates)]
            svg = line_chart(series, title="近 7 天温度平均绝对误差（越低越好）",
                             ylab="℃", x_ticks=ticks, h=300, note="按天聚合")
        else:
            svg = _empty_svg("近 7 天趋势", "样本积累中，天数还不够连线")
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg or "")


def make_heat_chart(pairs, path):
    rows = [PALETTE.get(m, ("#999", m))[1] for m in MODELS]
    cols = [b[0] for b in BUCKETS]
    cells = {}
    for model, lead, ft, ot, _d in pairs:
        b = next((nm for nm, lo, hi in BUCKETS if lo <= lead < hi), None)
        if not b:
            continue
        nm = PALETTE.get(model, ("#999", model))[1]
        cur = cells.get((nm, b), (0.0, 0))
        errs = cur[0] * cur[1]
        cells[(nm, b)] = (errs + abs(ft - ot), cur[1] + 1)
    norm = {}
    for k, (s, n) in cells.items():
        norm[k] = (s / n if n else None, n)
    if not norm:
        svg = _empty_svg("提前量 × 源", "还没有配对样本")
    else:
        svg = heat_table(rows, cols, norm,
                         title="提前量 × 源 的平均绝对误差（℃）",
                         note="绿=准 红=偏；n=样本数")
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg)


if __name__ == "__main__":
    if "--report" in sys.argv:
        sys.exit(report())
    sys.exit(collect())
